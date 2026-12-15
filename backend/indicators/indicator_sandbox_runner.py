#!/usr/bin/env python3
"""指标代码沙箱子进程入口。

按文件路径启动（python indicators/indicator_sandbox_runner.py），不得 import
indicators 包内模块，避免拉起 FastAPI/SQLAlchemy 重依赖。

安全边界：
- 父进程只通过 JSON 传入代码与 K 线记录，子进程 stdout 也只回 JSON；
  不使用 pickle，避免被攻破的子进程借反序列化反向攻击父进程。
- 子进程设置 CPU/内存/FD 限额；wall-clock 超时由父进程 kill。
- 进程内 exec 之外层仍保留 AST 门禁与受限 builtins（纵深防御）。

协议：stdin 一行 JSON；stdout 一行 JSON（噪声只允许进 stderr）。
"""

from __future__ import annotations

import ast
import contextlib
import json
import math
import os
import sys
import threading
import time

# 与父进程 validate_indicator_ast 同口径的禁止项（子进程不信任父进程）
_BLOCKED_BUILTINS = {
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

_SAFE_BUILTIN_NAMES = {
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "filter",
    "float",
    "format",
    "frozenset",
    "hash",
    "int",
    "isinstance",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "pow",
    "print",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
    "Exception",
    "ValueError",
    "TypeError",
    "KeyError",
    "IndexError",
    "AttributeError",
    "RuntimeError",
    "StopIteration",
}


def _apply_limits(limits: dict) -> None:
    try:
        import resource

        cpu = max(5, int(limits.get("cpu_seconds", 10)))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        if sys.platform.startswith("linux"):
            # macOS 实测（Python 3.15/arm64）RLIMIT_AS 即使当前值显示 infinity，
            # 下调也报 "current limit exceeds maximum limit"；不能把它当作可用
            # 防线。Linux 的 RLIMIT_AS 是硬限制，保留；物理 RSS 仍建议由 cgroup 限制。
            memory = max(512, int(limits.get("memory_mb", 1024))) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        # 指标代码不需要网络/文件；32 个 FD 让解释器与标准流可用但无法建 socket
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    except ImportError:
        # Windows 等无 resource 的平台已在父进程启动命令处拒绝；走到这里说明
        # 平台判断被绕过，保持可用但不伪装已设置 rlimit。
        return
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"沙箱资源限额初始化失败: {exc}") from exc


# 审计钩子是跨平台兜底：AST 只能拦显式的 open/__import__，但 pd/np 会暴露
# os、ctypes 等模块属性，例如 pd.io.common.os.system(...) 不需要任何 dunder。
_DENIED_AUDIT_EVENTS = frozenset(
    {
        "open",
        "os.open",
        "os.remove",
        "os.rename",
        "os.mkdir",
        "os.rmdir",
        "os.system",
        "os.popen",
        "os.fork",
        "os.forkpty",
        "os.kill",
        "os.killpg",
        "os.posix_spawn",
        "os.exec",
        "os.spawn",
        "subprocess.Popen",
        "ctypes.dlopen",
        "ctypes.dlsym",
    }
)
_DENIED_AUDIT_PREFIXES = ("socket.", "os.exec", "os.spawn")


def _install_audit_hook() -> None:
    runtime_dirs = [sys.prefix, sys.base_prefix, "/usr", "/System", "/Library", "/dev", "/opt/homebrew"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        runtime_dirs.append(meipass)
    allowed_read_dirs = tuple(os.path.abspath(path) for path in runtime_dirs if path and os.path.isdir(path))

    def _is_runtime_read(path_obj, mode: str = "r") -> bool:
        # 只放行依赖/解释器的只读打开；项目目录、HOME、/etc 与一切写模式拒绝。
        if not isinstance(path_obj, (str, bytes, os.PathLike)):
            return False
        if any(flag in mode for flag in ("w", "a", "x", "+")):
            return False
        try:
            path = os.fsdecode(path_obj)
            if not os.path.isabs(path):
                return False
            normalized = os.path.normpath(path)
        except (TypeError, ValueError):
            return False
        return any(normalized == root or normalized.startswith(root + os.sep) for root in allowed_read_dirs)

    def _reject(event: str, args: tuple) -> None:
        if event == "open" and args and _is_runtime_read(args[0], args[1] if len(args) > 1 else "r"):
            return
        if event in _DENIED_AUDIT_EVENTS or event.startswith(_DENIED_AUDIT_PREFIXES):
            raise PermissionError(f"指标沙箱禁止该操作: {event}")

    sys.addaudithook(_reject)


def _apply_macos_seatbelt() -> None:
    """在 numpy/pandas 导入后收紧为只读运行时，阻止读业务数据与起子进程。

    只用 audit hook 不足以覆盖所有原生路径；Seatbelt 是内核级强制边界。
    文件读取白名单只包含解释器/第三方依赖/系统库，不包含项目目录与 HOME。
    """
    if sys.platform != "darwin":
        return
    try:
        import ctypes

        lib = ctypes.CDLL(None)
        lib.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
        lib.sandbox_init.restype = ctypes.c_int
        allowed_read_dirs = {
            sys.prefix,
            sys.base_prefix,
            "/usr",
            "/System",
            "/Library",
            "/dev",
            "/opt/homebrew",
        }
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            allowed_read_dirs.add(meipass)
        allow_rules = " ".join(
            f'(subpath "{path}")' for path in sorted(allowed_read_dirs) if path and os.path.exists(path)
        )
        profile = f"""
(version 1)
(allow default)
(deny network*)
(deny file-write*)
(deny process-exec)
(deny process-fork)
(deny signal)
(deny file-read*)
(allow file-read* {allow_rules})
""".encode()
        error = ctypes.c_char_p()
        if lib.sandbox_init(profile, 0, ctypes.byref(error)) != 0:
            detail = error.value.decode(errors="ignore") if error.value else "unknown"
            raise OSError(f"sandbox_init: {detail}")
    except Exception as exc:
        # 无法加载系统沙箱时必须让任务失败，不能静默以弱隔离继续执行不可信代码。
        raise RuntimeError(f"macOS 沙箱初始化失败: {exc}") from exc


def _validate_ast(code: str) -> None:
    tree = ast.parse(code, mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise ValueError(f"禁止访问双下划线属性（第 {getattr(node, 'lineno', '?')} 行）")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ValueError(f"禁止使用双下划线名称（第 {getattr(node, 'lineno', '?')} 行）")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _BLOCKED_BUILTINS:
                raise ValueError(f"禁止调用内建函数: {node.func.id}")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise ValueError("禁止导入模块，请直接使用已提供的 pd/np/math")


def _preload_runtime() -> None:
    """在接收首个任务前导入 numpy/pandas，避免冷启动占用用户代码超时预算。

    必须在 RLIMIT_CPU/AS 生效后导入，因此不放到模块顶部。
    """
    import numpy as np
    import pandas as pd

    _ = (np.__name__, pd.__name__)


def _json_safe(value):
    """把 output 里的 numpy/pandas 容器转成 JSON 原生结构；NaN/Inf → None。"""
    import numpy as np
    import pandas as pd

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.floating):
        number = float(value)
        return None if (math.isnan(number) or math.isinf(number)) else number
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, (np.ndarray, pd.Series, pd.Index)):
        return _json_safe(value.tolist())
    if isinstance(value, pd.DataFrame):
        return _json_safe(value.to_dict(orient="list"))
    # 其他对象不允许序列化，避免借自定义 __iter__/__dict__ 带入未知结构
    return str(value)


_RUNTIME_LOCKED = False
_PARENT_PID = os.getppid()


def _watch_parent() -> None:
    """父进程被 SIGKILL 后 stdin 不一定立刻唤醒阻塞中的计算；定期检查 PPID。

    检测到被收养（PPID 变化）即退出，避免后端崩溃/强杀后留下死循环沙箱。
    """
    while True:
        time.sleep(2)
        if os.getppid() != _PARENT_PID:
            os._exit(1)


def _execute_one(payload: dict) -> dict:
    """执行单个任务；每次使用独立 exec_env，任务间不共享局部变量。"""
    global _RUNTIME_LOCKED

    import builtins

    import numpy as np
    import pandas as pd

    code = payload["code"]
    _validate_ast(code)

    rows = payload.get("rows") or []
    df = pd.DataFrame(rows)
    params = payload.get("params") or {}

    if not _RUNTIME_LOCKED:
        # 首次任务前依赖已导入、数据已反序列化；之后进程内所有任务都不可再
        # 打开业务文件/起进程。Seatbelt 不可逆，因此放在所有运行时导入之后。
        # 先完成 ctypes/dlopen 等沙箱初始化，再安装禁止 dlopen 的审计钩子。
        _apply_macos_seatbelt()
        _install_audit_hook()
        _RUNTIME_LOCKED = True

    def _get_param(key, default=None):
        if key in params:
            value = params[key]
            if isinstance(value, str):
                if value.isdigit():
                    return int(value)
                try:
                    return float(value)
                except ValueError:
                    return value
            return value
        return default

    safe_builtins = {name: getattr(builtins, name) for name in _SAFE_BUILTIN_NAMES}
    exec_env = {
        "__builtins__": safe_builtins,
        "df": df,
        "pd": pd,
        "np": np,
        "math": math,
        "params": params,
        "_get_param": _get_param,
        "output": None,
    }
    # 用户代码的 print 只能进 stderr，否则会破坏 stdout 的单行 JSON 协议
    with contextlib.redirect_stdout(sys.stderr):
        exec(compile(code, "<indicator>", "exec"), exec_env)

    return {
        "status": "success",
        "name": str(exec_env.get("my_indicator_name") or "自定义指标"),
        "output": _json_safe(exec_env.get("output")),
    }


def main() -> int:
    """常驻循环：stdin 每行一个 JSON 任务，stdout 每行一个 JSON 结果。

    父进程在固定处理次数或协议错误后终止本进程，避免长期运行的内存/全局污染。
    """
    limits = {}
    try:
        first_line = sys.stdin.buffer.readline()
        if not first_line:
            return 0
        first = json.loads(first_line.decode("utf-8"))
        limits = first.get("limits") or {}
        _apply_limits(limits)
        _preload_runtime()
        threading.Thread(target=_watch_parent, name="sandbox-parent-watch", daemon=True).start()
        # 就绪单行 JSON：父进程等到它之后才发送首个任务并启动执行超时。
        sys.stdout.write(json.dumps({"status": "ready"}) + "\n")
        sys.stdout.flush()
    except Exception as exc:
        sys.stdout.write(
            json.dumps({"status": "error", "error_type": "RuntimeError", "message": str(exc)[:500]}) + "\n"
        )
        sys.stdout.flush()
        return 0

    for line in sys.stdin.buffer:
        try:
            payload = json.loads(line.decode("utf-8"))
            result = _execute_one(payload)
        except SyntaxError as exc:
            result = {
                "status": "error",
                "error_type": "syntax",
                "message": f"语法错误(第{exc.lineno}行): {exc.msg}",
            }
        except Exception as exc:
            result = {
                "status": "error",
                "error_type": type(exc).__name__,
                "message": str(exc)[:1200],
            }

        sys.stdout.write(json.dumps(result, ensure_ascii=False, default=str))
        sys.stdout.write("\n")
        sys.stdout.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
