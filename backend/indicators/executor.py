"""自定义指标执行引擎

在服务端安全执行用户编写的Python指标代码，提供沙箱环境、
超时控制、NaN清理和结果验证等能力。
"""

import ast
import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# 默认执行超时（秒）
DEFAULT_EXEC_TIMEOUT = 10.0

# 最大允许K线数据条数
MAX_KLINE_LIMIT = 2000

_RUNNER_PATH = Path(__file__).with_name("indicator_sandbox_runner.py")
# RLIMIT_CPU 按进程生命周期累计，而一个子进程最多复用 20 个任务；这里给
# 导入与多次计算留足总量。单任务死循环由父进程 wall-clock timeout 强杀。
_SANDBOX_CPU_SECONDS = 120
# RLIMIT_AS 计虚拟地址而非 RSS：Debian 12 + pandas 3/numpy 2 仅导入后
# VmSize 就约 509MiB（RSS ~64MiB），512MiB 会让首个看护线程都创建失败。
# 1GiB 给计算/线程留余量；真正的物理内存防线仍需部署层 cgroup/容器限额。
_SANDBOX_MEMORY_MB = 1024
_SANDBOX_MAX_TASKS = 20
# 回传给父进程的 output 体积上限，防止异常大的 plots 撑爆内存/响应
_MAX_OUTPUT_JSON_BYTES = 8 * 1024 * 1024

# 所有执行器共享一条后台 loop：告警线程每条规则都会 asyncio.run，若把子进程
# 绑定到调用方 loop，就会每条规则杀掉并重启一次 numpy/pandas（约 5s/次）。
_SANDBOX_LOOP: asyncio.AbstractEventLoop | None = None
_SANDBOX_LOOP_LOCK = threading.Lock()


def _sandbox_launch_command() -> list[str]:
    """返回 runner 启动命令；Linux 必须经 bwrap 建立 FS/PID/Network 边界。

    macOS 的 Seatbelt 在 runner 内、依赖导入后启用；Linux 没有等价的标准库
    接口，因此在 exec 前由 bwrap 建 namespace。未安装时直接失败，而不是退回
    “仅 AST + 审计钩子”的弱隔离（原生 FFI 可绕过 Python 审计钩子）。
    """
    runner = str(_RUNNER_PATH)
    frozen = bool(getattr(sys, "frozen", False))
    if sys.platform == "darwin":
        return [sys.executable, "--indicator-sandbox"] if frozen else [sys.executable, runner]
    if sys.platform.startswith("linux"):
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise IndicatorExecutionError(
                "Linux 指标沙箱不可用：未找到 bubblewrap（bwrap）。裸机/桌面请先安装 bubblewrap；"
                "Docker 容器内还需要 userns + mount 权限（默认 seccomp/AppArmor 不允许），"
                "详见 docs/deployment/docker.md「已知限制」",
                error_type="security",
            )
        # 只给解释器/依赖/runner 本身只读可见性；项目根目录、HOME、/etc 均不
        # bind，unshare-all 同时隔离网络、PID、IPC、UTS 与 user namespace。
        args = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--ro-bind", "/usr", "/usr"]
        # Debian/Ubuntu 的 /lib、/lib64、/bin、/sbin 常是指向 /usr 的符号链接；
        # 新 root 必须重建这些链接，否则 ELF loader/解释器路径不存在。
        for path in ("/lib", "/lib64", "/bin", "/sbin"):
            if os.path.islink(path):
                link_target = os.readlink(path)
                # Debian/Ubuntu: /lib -> usr/lib。bwrap 的新 root 不会自动带
                # 这些顶层链接，必须原样重建，否则 ELF loader/解释器找不到。
                args += ["--symlink", link_target.lstrip("/"), path]
            elif os.path.isdir(path):
                args += ["--ro-bind", path, path]
        # /tmp 使用私有 tmpfs：原生 FFI 即使绕过 Python 审计钩子也只能写这个
        # 隔离副本，碰不到宿主 /tmp。不要 tmpfs /home 或 /root：uv Python 和
        # 仓库本身常位于 /home 下，覆盖后会遮住后面要绑定的解释器/runner；
        # 未绑定的宿主 HOME/root 在新 root 中本来就不可见。
        args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        if not sys.prefix.startswith("/usr"):
            args += ["--ro-bind", sys.prefix, sys.prefix]
        # 某些发行版把 Python/依赖放在 /opt 或 /usr/local，按实际前缀补充；
        # 不直接 bind 整个 /opt，避免把同机业务密钥/数据带进沙箱。
        # venv 的 pyvenv.cfg 指向 base_prefix，两者都要可见；只绑具体安装目录，
        # 不绑整个 /opt 或 HOME，避免把同机密钥/数据带进沙箱。
        extra_python_roots = {sys.base_prefix, str(Path(sys.executable).resolve().parent)}
        for root_str in extra_python_roots:
            if root_str.startswith("/usr") or root_str == sys.prefix or not os.path.isdir(root_str):
                continue
            args += ["--ro-bind", root_str, root_str]
        if frozen:
            # 冻结 sidecar 的 _internal 与可执行文件目录必须只读可见。
            exe_dir = str(Path(sys.executable).resolve().parent)
            args += ["--ro-bind", exe_dir, exe_dir]
            sandbox_command = [sys.executable, "--indicator-sandbox"]
        else:
            args += ["--ro-bind", runner, runner]
            sandbox_command = [sys.executable, runner]
        args += ["--chdir", "/", *sandbox_command]
        return args
    raise IndicatorExecutionError(
        f"当前平台 {sys.platform} 没有可用的指标内核沙箱，已拒绝执行自定义指标",
        error_type="security",
    )


def _get_sandbox_loop() -> asyncio.AbstractEventLoop:
    global _SANDBOX_LOOP
    with _SANDBOX_LOOP_LOCK:
        if _SANDBOX_LOOP is not None and _SANDBOX_LOOP.is_running():
            return _SANDBOX_LOOP

        loop = asyncio.new_event_loop()
        started = threading.Event()

        def _run_loop() -> None:
            asyncio.set_event_loop(loop)
            loop.call_soon(started.set)
            loop.run_forever()

        thread = threading.Thread(target=_run_loop, name="indicator-sandbox", daemon=True)
        thread.start()
        started.wait(timeout=5)
        _SANDBOX_LOOP = loop
        return loop


# 指标代码不需要的反射/文件/执行类内建。保留 getattr/object/type 会让
# object.__subclasses__() 逃逸链直达 os/subprocess，必须在执行前剔除。
_BLOCKED_BUILTINS = frozenset(
    {
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "type",
        "object",
        "property",
        "eval",
        "exec",
        "compile",
        "open",
        "globals",
        "locals",
        "vars",
        "input",
        "__import__",
        "breakpoint",
        "exit",
        "quit",
    }
)


def validate_indicator_ast(code: str) -> None:
    """执行前的 AST 安全门禁：拒绝 dunder 访问与危险调用。

    进程内 exec 不是真正的隔离，这层用于掐断已知的继承链/反射逃逸路径；
    不可信代码的强隔离由 indicator_sandbox_runner.py 的独立子进程 + 资源限额承担。
    """
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise IndicatorExecutionError(
            f"语法错误(第{exc.lineno}行): {exc.msg}",
            error_type="syntax",
            detail=exc.text or "",
        ) from exc
    for node in ast.walk(tree):
        # 任何 __xxx__ 属性/名称都是逃逸链的入口（__subclasses__/__globals__/
        # __builtins__/__mro__/__class__ 等），指标业务代码没有合法用途。
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise IndicatorExecutionError(
                "禁止访问双下划线属性",
                error_type="security",
                detail=f"第 {getattr(node, 'lineno', '?')} 行",
            )
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise IndicatorExecutionError(
                "禁止使用双下划线名称",
                error_type="security",
                detail=f"第 {getattr(node, 'lineno', '?')} 行",
            )
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else None
            if name in _BLOCKED_BUILTINS:
                raise IndicatorExecutionError(
                    f"禁止调用内建函数: {name}",
                    error_type="security",
                    detail=f"第 {getattr(node, 'lineno', '?')} 行",
                )
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise IndicatorExecutionError(
                "禁止导入模块，请直接使用已提供的 pd/np/math",
                error_type="security",
                detail=f"第 {getattr(node, 'lineno', '?')} 行",
            )


class IndicatorExecutionError(Exception):
    """指标执行错误基类"""

    def __init__(self, message: str, error_type: str = "runtime", detail: str = ""):
        self.message = message
        self.error_type = error_type  # syntax / runtime / timeout / security
        self.detail = detail
        super().__init__(message)


def _generate_mock_df(num_bars: int = 200) -> pd.DataFrame:
    """生成模拟K线数据用于代码验证

    Args:
        num_bars: K线条数，默认200条

    Returns:
        模拟DataFrame，包含time/open/high/low/close/volume列
    """
    np.random.seed(42)

    base_price = 50000.0
    returns = np.random.randn(num_bars) * 0.015
    prices = base_price * np.cumprod(1 + returns)

    opens = prices * (1 + np.random.rand(num_bars) * 0.004 - 0.002)
    highs = np.maximum(opens, prices) * (1 + np.abs(np.random.randn(num_bars)) * 0.008)
    lows = np.minimum(opens, prices) * (1 - np.abs(np.random.randn(num_bars)) * 0.008)
    closes = prices
    volumes = np.random.randint(1000, 50000, size=num_bars).astype(float)

    timestamps = pd.date_range("2024-01-01", periods=num_bars, freq="h")

    return pd.DataFrame(
        {
            "time": timestamps.astype(int) // 10**9,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        }
    )


def _build_kline_dataframe(kline_data: list[dict[str, Any]]) -> pd.DataFrame:
    """将前端传入的K线数据转换为DataFrame

    Args:
        kline_data: K线数据列表 [{timestamp, open, high, low, close, volume}, ...]

    Returns:
        pandas DataFrame
    """
    if not kline_data:
        return _generate_mock_df()

    df = pd.DataFrame(kline_data)

    timestamp_col = None
    for col in ["timestamp", "time"]:
        if col in df.columns:
            timestamp_col = col
            break

    if timestamp_col and timestamp_col != "time":
        df["time"] = df[timestamp_col]

    for required_col in ["open", "high", "low", "close", "volume"]:
        if required_col not in df.columns:
            df[required_col] = 0.0

    numeric_cols = ["open", "high", "low", "close", "volume"]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if "time" in df.columns:
        ts = df["time"]
        if ts.dtype == "object" or not (ts > 1e12).any():
            with contextlib.suppress(Exception):
                df["time"] = pd.to_datetime(ts).astype(int) // 10**9

    return df


def clean_nan(obj):
    """
    递归清理NaN/Inf值，确保JSON序列化安全
    """
    if obj is None:
        return None
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: clean_nan(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_nan(item) for item in obj]
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return clean_nan(obj.tolist())
    if isinstance(obj, pd.Series):
        return clean_nan(obj.tolist())
    return obj


def _validate_output(output: Any) -> tuple[bool, str]:
    """验证output变量格式是否符合规范

    Returns:
        (is_valid, error_message)
    """
    if output is None:
        return False, "output变量为None"
    if not isinstance(output, dict):
        return False, f"output必须是dict类型，当前为{type(output).__name__}"

    if "plots" not in output:
        return False, "output中缺少'plots'字段"
    if not isinstance(output["plots"], list):
        return False, "'plots'必须是list类型"

    for i, plot in enumerate(output["plots"]):
        if not isinstance(plot, dict):
            return False, f"plots[{i}]必须是dict类型"
        if "data" not in plot:
            return False, f"plots[{i}]中缺少'data'字段"
        if not isinstance(plot["data"], list):
            return False, f"plots[{i}].data必须是list类型"

    signals = output.get("signals")
    if signals is not None:
        if not isinstance(signals, list):
            return False, "'signals'必须是list类型或不存在"
        for i, signal in enumerate(signals):
            if not isinstance(signal, dict):
                return False, f"signals[{i}]必须是dict类型"
            if signal.get("type") not in ("buy", "sell"):
                return False, f"signals[{i}].type必须是'buy'或'sell'"
            if "data" not in signal:
                return False, f"signals[{i}]中缺少'data'字段"

    return True, ""


class IndicatorExecutor:
    """自定义指标执行引擎

    负责在安全的沙箱环境中执行用户Python指标代码，
    提供超时控制、NaN清理等功能。
    """

    def __init__(self, timeout: float = DEFAULT_EXEC_TIMEOUT):
        self.timeout = timeout
        # 常驻沙箱：首次启动需导入 numpy/pandas（约 4-5s），复用避免每次指标
        # 执行/告警都付冷启动成本。进程处理 _SANDBOX_MAX_TASKS 次后主动回收。
        self._proc: asyncio.subprocess.Process | None = None
        self._proc_lock: asyncio.Lock | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail = ""
        self._tasks_since_spawn = 0

    async def close(self) -> None:
        """销毁常驻沙箱；临时执行器（如预览）用完必须调用。"""
        loop = _get_sandbox_loop()
        if asyncio.get_running_loop() is loop:
            await self._discard_proc(kill=True)
            return
        future = asyncio.run_coroutine_threadsafe(self._discard_proc(kill=True), loop)
        await asyncio.wrap_future(future)

    async def verify_code(self, code: str) -> dict[str, Any]:
        """验证指标代码语法和输出格式

        使用mock数据执行用户代码，检查是否能正确产出output

        Args:
            code: 用户Python代码

        Returns:
            验证结果 { valid, message, plots_count, signals_count }
        """
        # 语法检查
        try:
            compile(code, "<indicator>", "exec")
        except SyntaxError as e:
            line_num = e.lineno or 0
            offset = e.offset or 0
            lines = code.split("\n")
            error_line = lines[line_num - 1] if 0 < line_num <= len(lines) else ""
            pointer = " " * (offset - 1) + "^" if offset > 0 else ""
            return {
                "valid": False,
                "message": f"第{line_num}行语法错误: {e.msg}\n{error_line}\n{pointer}",
                "plots_count": 0,
                "signals_count": 0,
            }

        # 用mock数据执行
        mock_df = _generate_mock_df(80)
        result = await self.execute(
            code=code,
            kline_data=[],
            params={},
            use_mock=True,
            mock_df=mock_df,
        )

        if result["success"]:
            return {
                "valid": True,
                "message": "代码验证通过",
                "plots_count": result.get("plots_count", 0),
                "signals_count": result.get("signals_count", 0),
            }
        else:
            return {
                "valid": False,
                "message": result.get("error", "未知错误"),
                "plots_count": 0,
                "signals_count": 0,
            }

    async def execute(
        self,
        code: str,
        kline_data: list[dict[str, Any]],
        params: dict[str, Any] | None = None,
        *,
        use_mock: bool = False,
        mock_df: pd.DataFrame = None,
    ) -> dict[str, Any]:
        """执行用户Python指标代码

        Args:
            code: 用户Python代码
            kline_data: K线数据列表
            params: 用户配置的参数字典
            use_mock: 是否使用mock数据
            mock_df: 预生成的mock DataFrame

        Returns:
            执行结果字典:
            {
                "success": bool,
                "name": str,
                "plots": [...],
                "signals": [...],
                "plots_count": int,
                "signals_count": int,
                "error": str (失败时有值),
                "calculatedVars": {}
            }
        """
        start_time = time.time()

        # 构建DataFrame
        if use_mock and mock_df is not None:
            df = mock_df.copy()
            logger.info(f"使用预定义mock数据: {len(df)}条")
        elif kline_data:
            limited_data = kline_data[:MAX_KLINE_LIMIT]
            df = _build_kline_dataframe(limited_data)
            logger.info(f"使用真实K线数据: 原始{len(kline_data)}条, 限制后{len(df)}条")
        else:
            df = _generate_mock_df(100)
            logger.warning(f"kline_data为空, 使用随机mock数据: {len(df)}条")

        # 执行前先在父进程做一次 AST 校验：语法/明显逃逸直接失败，省去启动子进程
        try:
            validate_indicator_ast(code)
        except IndicatorExecutionError as exc:
            return self._failure_result(f"{exc.message}（{exc.detail}）")

        try:
            sandbox_result = await self._run_in_subprocess(code, df, params or {})
        except TimeoutError:
            elapsed = time.time() - start_time
            logger.warning(f"指标执行超时: {elapsed:.2f}s > {self.timeout}s")
            return self._failure_result(f"指标执行超时({self.timeout:.0f}s)，请简化计算逻辑或减少数据量")
        except IndicatorExecutionError as exc:
            logger.warning(f"指标沙箱拒绝执行: {exc.message}")
            return self._failure_result(str(exc))
        except Exception as e:
            logger.error(f"指标执行异常: {e}\n{traceback.format_exc()}")
            error_msg = str(e)
            tb_lines = traceback.format_exception(type(e), e, e.__traceback__)
            user_tb = [line for line in tb_lines if "<string>" in line or "<indicator>" in line]
            if user_tb:
                error_msg += "\n" + "".join(user_tb[-3:])
            return self._failure_result(f"运行时错误: {error_msg}")

        elapsed = time.time() - start_time
        logger.debug(f"指标执行完成: {elapsed:.3f}s, 数据量={len(df)}")

        # output 已在子进程转成 JSON 原生结构，父进程复用同一套校验/清洗/提取逻辑
        output = sandbox_result.get("output")
        is_valid, validation_error = _validate_output(output)
        if not is_valid:
            return self._failure_result(f"输出格式无效: {validation_error}")

        indicator_name = sandbox_result.get("name") or "自定义指标"
        return self._build_success_result(indicator_name, output)

    @staticmethod
    def _failure_result(error: str) -> dict[str, Any]:
        return {
            "success": False,
            "error": error,
            "name": "",
            "plots": [],
            "signals": [],
            "plots_count": 0,
            "signals_count": 0,
            "calculatedVars": {},
        }

    async def _run_in_subprocess(self, code: str, df: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
        """把实际 IO 调度到共享后台 loop，调用方可以来自任意 asyncio.run。"""
        loop = _get_sandbox_loop()
        if asyncio.get_running_loop() is loop:
            return await self._run_in_sandbox_loop(code, df, params)
        future = asyncio.run_coroutine_threadsafe(self._run_in_sandbox_loop(code, df, params), loop)
        return await asyncio.wrap_future(future)

    async def _run_in_sandbox_loop(self, code: str, df: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
        """通过常驻沙箱进程执行一次任务，超时/协议错误立即销毁进程。"""
        # DataFrame → records：时间列先转秒，其余由 to_json 处理 numpy/NaN
        serializable_df = df.copy()
        for column in serializable_df.columns:
            if pd.api.types.is_datetime64_any_dtype(serializable_df[column]):
                serializable_df[column] = serializable_df[column].astype("int64") // 10**9
        rows = json.loads(serializable_df.to_json(orient="records", date_format="epoch"))

        payload = {"code": code, "rows": rows, "params": params}

        # 所有 proc/StreamReader 都固定绑定到共享 loop，锁也只在该 loop 使用。
        # ponytail: 每个执行器同一时刻只跑一个任务，且最多复用 20 次；本地少量
        # 图表/提醒足够。多用户高并发时升级为按负载启动的沙箱进程池，协议不变。
        if self._proc_lock is None:
            self._proc_lock = asyncio.Lock()

        async with self._proc_lock:
            proc = await self._ensure_proc()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=self.timeout)
            except TimeoutError:
                await self._discard_proc(kill=True)
                raise
            except asyncio.CancelledError:
                # 调用方取消时不能留下半条未读响应污染下一次 JSON 行协议。
                await self._discard_proc(kill=True)
                raise
            except Exception:
                await self._discard_proc(kill=True)
                raise

            if not line:
                stderr = await self._discard_proc(kill=False)
                raise IndicatorExecutionError(f"沙箱进程提前退出: {stderr.strip()[-500:]}", error_type="runtime")

            if len(line) > _MAX_OUTPUT_JSON_BYTES:
                await self._discard_proc(kill=True)
                raise IndicatorExecutionError("指标输出过大，已丢弃", error_type="runtime")

            self._tasks_since_spawn += 1
            if self._tasks_since_spawn >= _SANDBOX_MAX_TASKS:
                await self._discard_proc(kill=False)

            # 解析也必须在锁内完成：协议错误时销毁的仍是刚读坏响应的进程，
            # 不能等释放锁后误杀下一个任务重新拉起的新进程。
            try:
                result = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                await self._discard_proc(kill=True)
                raise IndicatorExecutionError("沙箱输出协议错误", error_type="runtime") from exc

        if result.get("status") != "success":
            error_type = result.get("error_type", "runtime")
            message = result.get("message", "未知错误")
            raise IndicatorExecutionError(f"{error_type}: {message}", error_type=error_type)
        return result

    async def _ensure_proc(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc

        # 不继承后端环境：JWT/数据库/交易所密钥不能通过 os.environ 暴露给指标代码。
        # PATH/HOME 等仅保留解释器与动态库加载所需的最小集合。
        safe_env = {
            key: os.environ[key]
            for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "WINDIR")
            if key in os.environ
        }
        safe_env["PYTHONIOENCODING"] = "utf-8"
        command = _sandbox_launch_command()
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # StreamReader 默认 limit=64KiB，而 plot JSON 很容易超过它；行协议
            # 必须显式放大，否则 readline 会抛 LimitOverrunError。
            limit=_MAX_OUTPUT_JSON_BYTES + 1024 * 1024,
            # macOS 需要项目目录作为进程工作目录；Linux bwrap 已 chdir 到 /，
            # 这里若再传宿主 cwd 会在 exec 前因目录不存在而失败。
            cwd=None if sys.platform.startswith("linux") else str(_RUNNER_PATH.parent.parent),
            env=safe_env,
        )
        # 先登记句柄，就绪等待失败时 _discard_proc 才能杀掉启动中的进程。
        self._proc = proc
        self._stderr_tail = ""
        self._stderr_task = asyncio.create_task(self._pump_stderr(proc))
        assert proc.stdin is not None
        # 首行只下发资源限额；runner 读首行后进入任务循环
        init = {"limits": {"cpu_seconds": _SANDBOX_CPU_SECONDS, "memory_mb": _SANDBOX_MEMORY_MB}}
        proc.stdin.write((json.dumps(init) + "\n").encode("utf-8"))
        await proc.stdin.drain()
        # 冷启动（numpy/pandas 导入）不计入用户代码 timeout；给独立的启动预算。
        try:
            ready_line = await asyncio.wait_for(proc.stdout.readline(), timeout=30)
        except TimeoutError:
            await self._discard_proc(kill=True)
            raise IndicatorExecutionError("指标沙箱启动超时", error_type="runtime") from None
        if not ready_line:
            stderr = await self._discard_proc(kill=False)
            raise IndicatorExecutionError(
                f"指标沙箱启动失败: {stderr.strip()[-500:]}"
                "（若 stderr 含 'No permissions to create a new namespace' 且当前在 Docker 内，"
                "说明容器缺少 userns/mount 权限，见 docs/deployment/docker.md「已知限制」）",
                error_type="runtime",
            )
        try:
            ready = json.loads(ready_line.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            await self._discard_proc(kill=True)
            raise IndicatorExecutionError("指标沙箱就绪协议错误", error_type="runtime") from exc
        if ready.get("status") != "ready":
            await self._discard_proc(kill=False)
            message = ready.get("message") or "未知错误"
            raise IndicatorExecutionError(f"指标沙箱初始化失败: {message}", error_type="runtime")

        self._tasks_since_spawn = 0
        return proc

    async def _pump_stderr(self, proc: asyncio.subprocess.Process) -> None:
        """持续消费 stderr，只保留末尾诊断文本，防止 print 填满管道。"""
        if proc.stderr is None:
            return
        try:
            while chunk := await proc.stderr.read(64 * 1024):
                text = chunk.decode("utf-8", errors="ignore")
                self._stderr_tail = (self._stderr_tail + text)[-4096:]
        except asyncio.CancelledError:
            raise
        except Exception:
            # 进程退出/流关闭时读取结束；启动失败仍可使用已保留的尾部。
            return

    async def _discard_proc(self, *, kill: bool) -> str:
        proc, self._proc = self._proc, None
        stderr_task, self._stderr_task = self._stderr_task, None
        self._tasks_since_spawn = 0
        if proc is not None and proc.returncode is None:
            if kill:
                proc.kill()
            else:
                proc.terminate()
        if proc is not None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        if stderr_task is not None:
            # 先等残留输出读完；取消兜底避免异常流让关闭操作无限等待。
            try:
                await asyncio.wait_for(stderr_task, timeout=1)
            except TimeoutError:
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
        return self._stderr_tail

    @staticmethod
    def _build_success_result(indicator_name: str, output: dict[str, Any]) -> dict[str, Any]:
        """把沙箱回传的 output 清洗并提取为前端契约（NaN/Inf → None）。"""
        cleaned_output = clean_nan(output)

        plots = []
        for plot in cleaned_output.get("plots", []):
            plots.append(
                {
                    "name": plot.get("name", ""),
                    "data": plot.get("data", []),
                    "color": plot.get("color", "#1890ff"),
                    "overlay": plot.get("overlay", True),
                    "type": plot.get("type", "line"),
                }
            )

        signals = []
        for sig in cleaned_output.get("signals", []):
            signals.append(
                {
                    "type": sig.get("type", "buy"),
                    "text": sig.get("text", ""),
                    "data": sig.get("data", []),
                    "color": sig.get("color", "#1890ff"),
                }
            )

        return {
            "success": True,
            "name": indicator_name,
            "plots": plots,
            "signals": signals,
            "plots_count": len(plots),
            "signals_count": len(signals),
            "error": None,
            "calculatedVars": clean_nan(cleaned_output.get("calculatedVars", {})),
        }


def parse_indicator_params(code: str) -> list[dict[str, Any]]:
    """从指标代码中解析参数声明

    支持 _get_param("key", default) 和显式赋值两种模式

    Args:
        code: 指标源码

    Returns:
        参数列表 [{key, default, type, description}]
    """
    params = []
    seen_keys = set()

    pattern = r'_get_param\(\s*["\'](\w+)["\']\s*,\s*([^)]*)\s*\)'
    for match in re.finditer(pattern, code):
        key = match.group(1)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        raw_default = match.group(2).strip()
        param_info = {"key": key, "default": raw_default}

        try:
            if raw_default.isdigit():
                param_info["type"] = "int"
                param_info["default_value"] = int(raw_default)
            else:
                float(raw_default)
                param_info["type"] = "float"
                param_info["default_value"] = float(raw_default)
        except ValueError:
            if raw_default.lower() in ("true", "false"):
                param_info["type"] = "bool"
                param_info["default_value"] = raw_default.lower() == "true"
            else:
                param_info["type"] = "string"
                param_info["default_value"] = raw_default

        params.append(param_info)

    assignment_pattern = r'^(\w[\w]*)\s*=\s*(\d+\.?\d*|["\'][^"\']*["\'])'
    for match in re.finditer(assignment_pattern, code, re.MULTILINE):
        var_name = match.group(1)
        if (
            var_name in seen_keys
            or var_name.startswith("_")
            or var_name
            in (
                "df",
                "pd",
                "np",
                "output",
                "my_indicator_name",
                "my_indicator_description",
            )
        ):
            continue

        raw_val = match.group(2).strip()
        try:
            if raw_val.isdigit():
                val_type = "int"
                val = int(raw_val)
            else:
                float(raw_val)
                val_type = "float"
                val = float(raw_val)
        except ValueError:
            continue

        params.append(
            {
                "key": var_name,
                "default": raw_val,
                "type": val_type,
                "default_value": val,
            }
        )
        seen_keys.add(var_name)

    return params
