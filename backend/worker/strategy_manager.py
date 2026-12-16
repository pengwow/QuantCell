"""
StrategyManager — 统一策略执行引擎

基于 axon_quant 的策略生命周期管理引擎，统一管理所有策略的完整生命周期。

职责:
    - 策略生命周期管理（创建、启动、停止、删除、注册）
    - axon_quant exchange adapter 的构建与运行
    - 回测执行
    - 启动时从数据库恢复策略状态
    - 三层策略管理：全局单例 + 内存注册表 + 数据库持久化
"""

import asyncio
import json
import os
import threading
import time
import traceback
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from axon_quant import worker as axon_worker

from exchange.okx.rest import OKX_DEMO_WS_URL
from instrument_ids import to_raw_symbol, to_venue_symbol
from market.crypto.service import fetch_latest_price
from markets.capabilities import ensure_worker_trading_mode
from markets.catalog import MarketSelectionError
from observability import metrics as obs_metrics
from observability import runtime_health
from strategy.decision_recording import default_replay_dir, worker_replay_path, wrap_rl_predict
from utils.db_session import get_db_session
from utils.logger import LogType, get_logger
from utils.paths import get_persistent_dir

from . import crud, execution_lock, resume_auto_recovery
from .events import EVENTS_SCHEMA_VERSION
from .exceptions import (
    WorkerAlreadyRunningException,
    WorkerNotFoundException,
    WorkerOperationException,
)
from .live_trade_sync import LIVE_TRADE_SYNC_INTERVAL_S, LiveTradeSync, find_orphan_fill_client_ids
from .log_utils import append_worker_error_log, start_worker_log_sink, stop_worker_log_sink
from .models import WorkerStatusHistory
from .paper_trade_sync import PaperTradeSync
from .pump_client import PaperKline, as_kline, fetch_paper_klines
from .risk_config import RiskPnlFeeder, apply_risk_config
from .worker_ownership import WorkerOwnership
from .worker_state import worker_state_manager

logger = get_logger(__name__, LogType.APPLICATION)

# 停止链等待 driver 驱动线程退出的上限（秒）。提为常量便于测试内缩短插 null
_DRIVER_STOP_JOIN_TIMEOUT_S = 5.0

# paper 行情泵支持的 K 线周期 → 周期秒数（与 exchange/base.py 的 interval 映射同口径；
# 键同时作为 binance REST 的 interval 参数，周期外直接在装配期拒绝）
_PAPER_INTERVAL_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

# P1-03：paper 泵异常轮之后的漏 bar 回看补拉窗口（根数），见 _paper_thread_main
PAPER_CATCHUP_LIMIT = 50

# paper 行情泵的 HTTP 端点与 no-proxy 直连 opener 已迁至 pump_client（P2-09 typed client），
# 本模块只经 fetch_paper_klines 调用，行格式由 PaperKline 定义

# live tick 线程节拍与 snapshot 轮询推送窗口（Driver 无逐笔查询口，轮询是唯一观测口）
_LIVE_TICK_INTERVAL_S = 1.0
_LIVE_SNAPSHOT_INTERVAL_S = 15.0
# 运行期周期对账窗口（P1-02）：与 resume 对账互补的兜底保障，频次不用高
_LIVE_RECONCILE_INTERVAL_S = 6 * 3600
# 资金费对账回看窗口（P1-03）：覆盖一个对账周期 + 一个资金费结算间隔（Binance 8h）的余量，
# 宁宽勿窄——窄窗口会把"上次窗口已结算、本次窗口恰好空档"误判成 venue_absent
_FUNDING_WINDOW_S = 30 * 3600

# ---
# 实盘驱动线程健壮性（P0-2026-11-29：worker 因网络故障意外停止的根治补强）
#
# 现场根因：Rust connect_wss 无握手超时 + 行情 WS 假活，网络闪断时一次 connect
# 失败即线程终态停机。Rust 侧已补握手超时与 fail-fast；Python 侧从「一次失败即死」
# 改为「监督自愈」：connect 秒级快速重试 → 上层慢退避重跑整轮 → 连败熔断落 error。
#
# 两层退避覆盖两个故障时间尺度：connect 层扛秒级抖动（5/10s），监督层扛分钟级
# 断网（30s 起 ×2 到 480s 封顶）。总恢复窗约 connect 15s + 监督 5 轮 ≈ 15 分钟，
# 覆盖常见的路由切换/交易所短维护；再长的故障属持久故障，熔断交人工处置。
_LIVE_CONNECT_ATTEMPTS = 3
_LIVE_CONNECT_BACKOFF_S = 5.0
_LIVE_SELFHEAL_STREAK_LIMIT = 5
_LIVE_SELFHEAL_BACKOFF_S = 30.0
_LIVE_SELFHEAL_BACKOFF_CAP_S = 480.0
# 自动恢复归档成功后重启整轮前的观察窗：给交易所侧撤单/归案留缓冲，
# 避免刚归档完立刻重连撞上同一笔挂单
_LIVE_SELFHEAL_RESTART_DELAY_S = 5.0
# 监护线程节拍：死线程扫描 + 资源采样共用
_WORKER_MONITOR_INTERVAL_S = 10.0


class _TerminalDriverError(Exception):
    """驱动线程终态故障标记：失败路径已落 worker error 并清理运行态，
    监督循环收到此异常必须直接退出，不得再自愈重试（重试会与已落终态矛盾）。"""


class _StalePaperStartError(RuntimeError):
    """启动结果已被换代或停止请求作废，不得清理新 run 或覆盖最终状态。"""


def get_book_data_dir() -> Path:
    """簿录制/回放的受控根目录；桌面端随持久化数据目录迁移。"""
    backend_dir = Path(__file__).resolve().parents[1]
    return get_persistent_dir("books", backend_dir / "data" / "books")


def _resolve_positive_tick_interval_s(params: dict[str, Any], key: str, default_ms: int = 50) -> float:
    tick_interval_ms = int(params.get(key, default_ms))
    if tick_interval_ms <= 0:
        raise ValueError(f"{key} 必须是正整数")
    return tick_interval_ms / 1000.0


def _resolve_replay_tick_interval_s(params: dict[str, Any]) -> float | None:
    """回放模式的 tick 间隔；未配置簿回放时保持原有 bar 等待节奏。"""
    if not params.get("book_replay_path"):
        return None
    return _resolve_positive_tick_interval_s(params, "book_replay_tick_interval_ms")


def _paper_gateway_enabled(params: dict[str, Any]) -> bool:
    return bool(params.get("book_gateway_enabled", False))


def _price_plan_market_type(instrument_class: str) -> str:
    """Price-plan/ticker API 仍用 spot/futures 口径；只在边界转换。"""
    return "futures" if str(instrument_class or "").strip().lower() == "swap" else "spot"


def _resolve_book_replay_path(raw_path: Any) -> Path:
    """把 worker 参数中的相对路径限制在 book 数据根目录内。"""
    text = str(raw_path or "").strip()
    if not text:
        raise ValueError("book_replay_path 不能为空")
    candidate = Path(text)
    if candidate.is_absolute():
        raise ValueError("book_replay_path 只允许 book 数据目录内的相对路径")
    root = get_book_data_dir().resolve()
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("book_replay_path 越界：必须位于 book 数据目录内")
    if not resolved.is_file():
        raise ValueError(f"book_replay_path 文件不存在: {text}")
    return resolved


def _resolve_live_credentials(worker_id: int, exchange: str, params: dict[str, Any]) -> tuple[str, str]:
    """解析 live/testnet 装配所需凭证，返回 (api_key, api_secret)。

    保留两元组签名给既有调用方；OKX 需要 passphrase 时用
    :func:`_resolve_live_credential_bundle`。
    """
    api_key, api_secret, _ = _resolve_live_credential_bundle(worker_id, exchange, params)
    return api_key, api_secret


def _resolve_live_credential_bundle(
    worker_id: int, exchange: str, params: dict[str, Any]
) -> tuple[str, str, str | None]:
    """解析 (api_key, api_secret, passphrase)；passphrase 仅 OKX 账号有值。

    系统里有两套互不相通的凭证体系：
    1. 「凭证管理」CredentialsService —— CLI `quantcell account add` 创建，
       机器指纹加密存储（credentials.db）。显式路径：策略参数 credentials_account。
    2. 「系统配置」SystemConfig 表 —— 前端设置页保存的
       `exchange.{exchange}.testnet_api_key / testnet_api_secret`
       （与「测试连接」按钮、行情采集同源）。

    显式账户优先；缺 credentials_account 时回退读系统配置的测试网 Key，
    让只在 GUI 里配过 Key 的用户也能启动 testnet worker。两者皆无才报错，
    报错信息同时指引两个配置来源。
    """
    # credentials 模块带机器指纹加密与独立 SQLite，属可选组件；worker 会被
    # 回测 / CLI / 迁移脚本等多种入口导入，函数内导入避免把该依赖强加给所有调用方
    from credentials.exceptions import AccountNotFoundError
    from credentials.service import CredentialsService

    account_name = str(params.get("credentials_account") or "").strip()
    if account_name:
        try:
            return CredentialsService().get_credential_bundle(account_name)
        except AccountNotFoundError as e:
            # 显式指定的账户不存在：报错里带出两个可用配置来源，方便用户纠偏
            raise ValueError(
                f"worker {worker_id} 凭证管理中不存在账户 {account_name!r}；"
                "可在策略参数中改配已存在的 credentials_account，"
                f"或使用系统配置中 {exchange} 的测试网 API Key"
            ) from e

    # 回退路径：读系统配置里该交易所的测试网 Key（与 market_data_factory 同口径）。
    # settings.models 顶层导入会拉起 DB 元数据并与 worker 存在环形导入风险，保持函数内导入；
    # 无 DB / 未配置等任何异常都视为「系统配置无可用凭证」，走末尾报错分支
    config_map: dict[str, Any] = {}
    try:
        from settings.models import SystemConfigBusiness

        prefix = f"exchange.{exchange}."
        config_map = {
            key[len(prefix) :]: value for key, value in SystemConfigBusiness.get_all().items() if key.startswith(prefix)
        }
    except Exception:  # ponytail: 配置读取失败统一按未配置处理，报错走统一出口
        config_map = {}

    api_key = str(config_map.get("testnet_api_key") or "").strip()
    api_secret = str(config_map.get("testnet_api_secret") or "").strip()
    if api_key and api_secret:
        passphrase = str(config_map.get("testnet_passphrase") or config_map.get("passphrase") or "").strip()
        return api_key, api_secret, passphrase or None

    raise ValueError(
        f"worker {worker_id} 实盘未找到可用凭证："
        "① 在策略参数中配置 credentials_account（凭证管理中的账户名，"
        "CLI: quantcell account add），"
        f"或 ② 在系统配置页面保存 {exchange} 的测试网 API Key/Secret"
        "（exchange.{exchange}.testnet_api_key / testnet_api_secret）"
    )


def _resolve_exchange_proxy(exchange: str) -> str | None:
    """读取系统配置的交易所代理，拼成 axon ExchangeConfig.proxy 所需的 URL。

    与 _resolve_live_credentials 同口径读 exchange.{exchange}.* 配置
    （带认证的代理用 proxy_username/proxy_password 拼 scheme://user:pass@host）。
    未启用/未配置/读取失败一律返回 None——None 时 axon 侧仍会回退
    https_proxy 环境变量，两条路都留。

    2026-11-29：testnet LiveDriver 此前从不传 proxy，币安 WS 域名
    （stream.binancefuture.com）直连被网络阻断，握手 15s 超时反复重试，
    worker 起不来。交易所设置里配了代理的用户期望它对该档位同样生效。
    """
    try:
        from settings.models import SystemConfigBusiness

        # 与 _resolve_live_credentials 相同：避免 settings.models 在模块导入期
        # 拉起 DB 元数据造成环形导入，运行期才导入
        config_map = SystemConfigBusiness.get_all()
    except Exception:  # ponytail: 无 DB 等异常统一按未配置代理处理
        return None

    prefix = f"exchange.{exchange}."
    enabled = str(config_map.get(f"{prefix}proxy_enabled", config_map.get("proxy_enabled", "0"))).strip().lower()
    url = str(config_map.get(f"{prefix}proxy_url", config_map.get("proxy_url", "")) or "").strip()
    if not url or enabled not in ("1", "true", "yes"):
        return None

    username = str(config_map.get(f"{prefix}proxy_username", config_map.get("proxy_username", "")) or "").strip()
    password = str(config_map.get(f"{prefix}proxy_password", config_map.get("proxy_password", "")) or "").strip()
    if username and "@" not in url:
        # url 里没带认证信息时才拼；密码按 RFC 3986 转义，代理域名区分 http/https 段
        from urllib.parse import quote

        scheme, _, rest = url.partition("://")
        url = f"{scheme}://{quote(username, safe='')}:{quote(password, safe='')}@{rest}"
    return url


def _testnet_exchange_config(exchange: str, api_key: str, api_secret: str, passphrase: str | None):
    """按 venue 构造 testnet/Demo ExchangeConfig（Binance USDT-M / OKX Demo）。

    OKX Demo 与主网共用 REST 域，私有请求靠 ``testnet=True`` 触发
    ``x-simulated-trading`` 头；WS 域不同（wspap.okx.com brokerId=9999）。
    """
    from axon_quant.exchange import ExchangeConfig, ExchangeId

    venue = str(exchange or "").strip().lower()
    if venue == "okx":
        if not passphrase:
            msg = "OKX Demo 需要 API passphrase（凭证管理 --passphrase 或系统配置 exchange.okx.passphrase）"
            raise ValueError(msg)
        # 引擎侧 PyLiveDriver 目前仍固定 BinanceSession（axon_quant 0.29 pyo3 绑定），
        # OKX Demo 真实联调需引擎按 exchange_id 选 OkxSession；这里只负责应用层装配。
        logger.warning("OKX Demo 已按 venue 装配 ExchangeConfig；引擎 PyLiveDriver 需支持 OkxSession 才能真实联调")
        return ExchangeConfig(
            exchange_id=ExchangeId.Okx,
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            rest_base_url="https://www.okx.com",
            ws_url=OKX_DEMO_WS_URL,
            testnet=True,
            proxy=_resolve_exchange_proxy(venue),
        )
    # Binance USDT-M 合约 testnet（binance_testnet_config 是现货 URL，不能用）
    return ExchangeConfig(
        exchange_id=ExchangeId.Binance,
        api_key=api_key,
        api_secret=api_secret,
        rest_base_url="https://testnet.binancefuture.com",
        ws_url="wss://stream.binancefuture.com/ws",
        testnet=True,
        proxy=_resolve_exchange_proxy(venue),
    )


class StrategyManager:
    """
    统一策略执行引擎（单例）

    作为整个系统的核心，管理所有策略的完整生命周期。
    使用 axon_quant 的 exchange adapter 执行策略。

    架构层次:
        1. 全局单例层: 由 state.py 统一持有单例引用
        2. 内存存储层: StrategyRegistry 字典（worker_id → StrategyRuntime）
        3. 数据库持久化层: crud.py 操作 SQLite
    """

    def __init__(self, max_workers: int | None = None):
        # ponytail: max_workers 参数保留（外部有位置传参），线程池本体已删除
        # ——驱动线程一律 per-worker 按需创建，全局池从未被 submit 过
        del max_workers
        self._lock = asyncio.Lock()
        self._initialized = False

        # RL 策略已装配但尚未被数据泵驱动的内核（worker_id → worker.Kernel）
        self._rl_kernels: dict[int, Any] = {}
        # driver 运行态缓存（worker_id → {driver, stop_event, thread, journal_path?}）：
        # 规则/LLM paper、RL paper、RL live 三类运行共用，停机统一走 stop_strategy；
        # live 额外带 journal_path，paper 无持久化
        self._kernel_runs: dict[int, dict[str, Any]] = {}
        # 每个 worker 一把生命周期锁：start 的状态转换/装配/错误收口与 stop 的
        # pop/shutdown/finalize 全程互斥。threading.Lock 可跨 asyncio.run 工作线程。
        # start 使用非阻塞获取拒绝并发；stop 可等待，但等待过程可取消且不占线程。
        self._start_locks: dict[int, threading.Lock] = {}
        # 跨进程所有权：句柄存活期间其他后端不能启动/收口同一 Worker。
        self._ownership: dict[int, WorkerOwnership] = {}
        self._starting_workers: set[int] = set()
        self._stopping_workers: set[int] = set()
        self._locks_guard = threading.Lock()
        # 监护线程启动标志（initialize 幂等之外的二道闸：泳道测试会重复调 initialize）
        self._monitor_started = False

    async def initialize(self) -> None:
        """初始化系统，从数据库恢复策略状态"""
        async with self._lock:
            if self._initialized:
                return
            self._initialized = True

        logger.info("[StrategyManager] 正在初始化...")

        # Rust 引擎 WARN+ 日志桥接到 Python logging：live 链路 Rust 侧风险告警
        # （订单被拒、断线重连等）在 Python 日志面可见。幂等安装，失败仅降级
        # （Rust 告警不可见），不阻断初始化——桥自身静默失败返回 bool，不抛异常
        if axon_worker.install_rust_logging():
            logger.info("[StrategyManager] Rust 日志桥已安装（WARN+ 转发至 axon_quant.rust logger）")
        else:
            logger.warning(
                "[StrategyManager] Rust 日志桥安装未生效（可能已被其他 subscriber 抢占），Rust 侧告警将不可见"
            )

        await worker_state_manager.initialize()

        await self._load_workers_from_db()

        # P0 健壮性：监护线程（死驱动线程兜底清理 + 进程资源采样），随单例常驻
        self._start_worker_monitor()

        logger.info("[StrategyManager] 初始化完成")

    def start_monitoring(self) -> None:
        """启动与数据库恢复无关的运行时监护，供 FastAPI lifespan 显式调用。"""
        self._start_worker_monitor()

    def _start_worker_monitor(self) -> None:
        """启动进程内 worker 监护线程（幂等，daemon 不阻塞退出）。

        职责：
        1. 死线程兜底扫描：驱动线程意外死亡且未走任何正常收口路径时，
           「条目在 + 线程死 + 状态 running」是唯一可判据的僵尸态，补落 error
           并清运行态，防止页面永远显示 running 而实际已停机；
        2. 进程资源采样（内存 RSS / CPU%）：metrics 开关开启才采，写 Prometheus
           gauge 供告警规则使用。
        """
        if self._monitor_started:
            return
        self._monitor_started = True
        threading.Thread(target=self._worker_monitor_loop, daemon=True, name="worker-monitor").start()

    def _worker_monitor_loop(self) -> None:
        # 监护循环永不退出（daemon 进程退出回收）；单轮内的任何异常只记日志，
        # 监护线程自身死亡是比被监护对象故障更严重的事故，不允许发生
        while True:
            time.sleep(_WORKER_MONITOR_INTERVAL_S)
            try:
                self._sweep_dead_driver_threads()
            except Exception as e:
                logger.error(f"[StrategyManager] 监护扫描失败: {e}")
            try:
                if obs_metrics.metrics_enabled():
                    self._sample_process_resources()
            except Exception as e:
                logger.debug(f"[StrategyManager] 资源采样失败: {e}")

    def _sweep_dead_driver_threads(self) -> None:
        """清理「条目存在 + 线程已死 + 未请求停止 + 状态仍 running」的僵尸运行态。

        正常路径（监督循环熔断 / stop_strategy / auto-recover 失败）都会显式
        pop + 落状态；本扫描是防御性兜底，专门接住未来新增代码路径漏扔的意外
        死亡。不满足四条件一律跳过（线程活着=运行中；stop_event 已设=停止
        流程进行中，stop_strategy 的 join 会收口；状态非 running=已有人落账）。
        """
        from .state import strategy_registry

        for worker_id, run in list(self._kernel_runs.items()):
            thread = run.get("thread")
            if thread is None or thread.is_alive():
                continue
            stop_event = run.get("stop_event")
            if stop_event is not None and stop_event.is_set():
                continue
            runtime = strategy_registry.get(worker_id)
            if runtime is None or runtime.status != "running":
                continue
            # 与 stop/start 共用生命周期锁；获取失败说明正在换代，直接跳过本轮。
            # 锁内必须重新按 run 身份检查，防止扫描期间旧 run 已被 stop 清掉、
            # B 的新 run 已登记后，旧扫描把 B 写成 error 并删除。
            if not self._rule_paper_start_lock(worker_id).acquire(blocking=False):
                continue
            try:
                if self._kernel_runs.get(worker_id) is not run:
                    continue
                if run["thread"].is_alive() or (stop_event is not None and stop_event.is_set()):
                    continue
                runtime = strategy_registry.get(worker_id)
                if runtime is None or runtime.status != "running":
                    continue
                logger.error(
                    f"[StrategyManager] 监护扫描发现驱动线程已死但状态仍 running，兜底落 error: worker_id={worker_id}"
                )
                try:
                    obs_metrics.inc_pump_exception(worker_id, "run")
                except Exception:
                    pass
                self._mark_rl_live_error(worker_id, "驱动线程意外退出且未自愈（监护线程兜底清理）")
                if self._kernel_runs.get(worker_id) is run:
                    self._kernel_runs.pop(worker_id, None)
                self._release_ownership(worker_id)
            finally:
                self._rule_paper_start_lock(worker_id).release()

    @staticmethod
    def _sample_process_resources() -> None:
        """进程资源采样写入指标（监护线程调用，metrics_enabled 已在调用方把关）。"""
        import psutil

        proc = psutil.Process()
        # cpu_percent(None) 非阻塞：返回自上次调用以来的均值；首次调用返回 0，无碍
        obs_metrics.observe_process_resources(
            memory_bytes=proc.memory_info().rss,
            cpu_percent=proc.cpu_percent(None),
        )

    def _validate_worker_config(self, worker, db=None) -> None:
        """验证 worker 配置是否合法，不合法抛出 ValueError"""
        if not worker.strategy_id:
            msg = f"worker {worker.id} 未关联策略 (strategy_id 为空)"
            raise ValueError(msg)

        if worker.config:
            try:
                config = json.loads(worker.config) if isinstance(worker.config, str) else worker.config
                if not isinstance(config, dict):
                    msg = f"worker.config 类型异常: {type(config).__name__}，期望 dict"
                    raise ValueError(msg)
            except (json.JSONDecodeError, TypeError) as e:
                msg = f"worker.config JSON 解析失败: {e}"
                raise ValueError(msg)

        strategy = getattr(worker, "strategy", None)
        if strategy is None and db is not None:
            from strategy.models import Strategy

            strategy = db.query(Strategy).filter(Strategy.id == worker.strategy_id).first()
        if strategy and strategy.parameters:
            try:
                params = (
                    json.loads(strategy.parameters) if isinstance(strategy.parameters, str) else strategy.parameters
                )
                if isinstance(params, list):
                    msg = f"策略 {strategy.id} 的 parameters 是 list 类型，期望 dict。请将参数改为 dict 格式后重启"
                    raise ValueError(msg)
                if not isinstance(params, dict):
                    msg = f"策略 {strategy.id} 的 parameters 类型异常: {type(params).__name__}"
                    raise ValueError(msg)
            except (json.JSONDecodeError, TypeError) as e:
                msg = f"策略 parameters JSON 解析失败: {e}"
                raise ValueError(msg)

    async def _load_workers_from_db(self) -> None:
        """从数据库加载 worker 配置到内存注册表"""
        from .state import StrategyRuntime, strategy_registry

        with get_db_session() as db:
            workers, total = crud.get_workers(db, skip=0, limit=1000)
            logger.info(f"[StrategyManager] 从数据库加载了 {total} 个策略配置")

            config_errors = []

            for worker in workers:
                runtime = StrategyRuntime(
                    worker_id=worker.id,
                    strategy_id=worker.strategy_id,
                    name=worker.name or f"worker-{worker.id}",
                    status=worker.status or "stopped",
                )
                strategy_registry.register(runtime)

                if worker.status == "running":
                    try:
                        self._validate_worker_config(worker, db)
                    except ValueError as e:
                        error_msg = f"配置验证失败: {e}"
                        logger.error(
                            f"[StrategyManager] 策略配置异常，跳过启动: "
                            f"worker_id={worker.id}, name={worker.name}, error={e}"
                        )
                        strategy_registry.update_status(worker.id, "error", error_message=error_msg)
                        # 补第三层（缓存 + WS 广播 + DB 持久化一并完成）：本方法在
                        # async 上下文，可直接 await；失败仅记日志不中断本轮恢复。
                        # 变量用 te：内层 except 结束后 Python 会 del e，不能覆盖外层的 e
                        try:
                            await worker_state_manager.transition(worker.id, "error", error_message=error_msg)
                        except Exception as te:
                            logger.error(
                                f"[StrategyManager] 恢复校验失败状态同步异常: worker_id={worker.id}, error={te}"
                            )
                        config_errors.append(
                            {
                                "worker_id": worker.id,
                                "name": worker.name,
                                "error": str(e),
                            }
                        )
                        continue

                    logger.info(f"[StrategyManager] 恢复启动运行中的策略: worker_id={worker.id}, name={worker.name}")
                    try:
                        await self._do_start_strategy(worker.id, worker)
                    except Exception as e:
                        logger.error(f"[StrategyManager] 恢复启动策略失败: worker_id={worker.id}, error={e}")
                        strategy_registry.update_status(worker.id, "error", error_message=str(e))
                        # 补第三层（缓存 + WS 广播 + DB 持久化）：重启恢复失败也要让
                        # 缓存与 WS 立即变 error，否则前端仍显示「运行中」
                        try:
                            await worker_state_manager.transition(worker.id, "error", error_message=str(e))
                        except Exception as te:
                            logger.error(f"[StrategyManager] 恢复失败状态同步异常: worker_id={worker.id}, error={te}")
                        # 恢复失败同样发生在 sink 挂载前，手动双写让前端日志 tab 可见
                        append_worker_error_log(worker.id, f"恢复启动失败: {e}")

            if config_errors:
                logger.warning(
                    f"[StrategyManager] {len(config_errors)} 个策略配置异常，已标记为 error 状态，请修复后重启"
                )

    def _persist_worker_price_plan(
        self,
        worker_id: int,
        strategy_name: str,
        params: dict,
        ref_prices: dict[str, float | None],
        by_instrument: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """按完整 instrument_id 多份固化价格计划。

        ref_prices 缺失（None/<=0）→ 该标的落 pending 占位，不阻塞其他标的（Partial 固化）。
        每标的的参数 = resolve_strategy_params(params, by_instrument, instrument_id)，
        与执行实例同参数（预览=执行同源）。预览是纯函数，逐标的调用互不影响。
        """
        # 函数内 import：strategy.service 在模块加载期与 workers 包有循环依赖，
        # 且 get_strategy_service 持有模块级单例，只在启动链路真正用到
        from strategy.param_resolver import resolve_strategy_params
        from strategy.routes import get_strategy_service
        from strategy.service import PlanPreviewError

        if not ref_prices:
            return
        svc = get_strategy_service()
        if not svc.has_price_plan(strategy_name):
            return
        # 9 位纳秒 ISO（项目时间戳规范），与 marketdata/service.py 同款手法
        now = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "000+00:00")
        plans: dict[str, dict | None] = {}
        for instrument_id, ref in ref_prices.items():
            if ref and float(ref) > 0:
                try:
                    plan = svc.preview_price_plan(
                        strategy_name,
                        resolve_strategy_params(params, by_instrument, instrument_id),
                        float(ref),
                    )
                    plans[instrument_id] = {
                        "instrument_id": instrument_id,
                        "state": "fixed",
                        "ref_price": float(ref),
                        "plan": plan,
                        "fixed_at": now,
                    }
                except PlanPreviewError as exc:  # 既有 pending 占位语义
                    plans[instrument_id] = None
                    logger.warning(
                        f"price plan pending worker_id={worker_id} instrument_id={instrument_id} code={exc.code}"
                    )
            else:
                plans[instrument_id] = None
        crud.save_worker_price_plans(int(worker_id), plans)

    async def _anchor_missing_refs_with_spot(
        self,
        worker_id: int,
        strategy_name: str,
        ref_prices: dict[str, float | None],
        exchange: str,
        price_plan_market_type: str,
    ) -> None:
        """ref 缺失（None/<=0）的标的一律用启动实时价重锚，就地补齐 ref_prices。

        非弹窗启动（重启恢复 / restart / 批量）没有 ref_prices，此前全部落 None
        会把已固化计划覆写成全 pending；现按「固化用现价」口径以启动时刻行情重锚，
        旧固化价不保留。弹窗显式传入的 ref 非 None，天然不被本函数触碰。
        取价失败（网络 / 上市新币 / 不支持的市场）：该标的维持 None →
        _persist 落 pending 占位，不阻断启动。
        """
        # 函数内 import：strategy.service 在模块加载期与 workers 包有循环依赖
        # （同 _persist_worker_price_plan）
        from strategy.routes import get_strategy_service

        # 无计划能力的策略跳过重锚（省一次无谓行情回源）；探测本身失败按有能力处理
        # ——宁可白取一次价，也不能让 None ref 把已固化计划覆写成 pending
        try:
            plan_capable = bool(get_strategy_service().has_price_plan(strategy_name))
        except Exception as exc:
            logger.warning(f"price plan capability probe failed worker_id={worker_id}: {exc}")
            plan_capable = True
        if not plan_capable:
            return

        # 价格计划/ticker 端点认 spot/futures；调用方已从 instrument_class 转换。
        mtype = {"future": "futures", "swap": "futures"}.get(price_plan_market_type, price_plan_market_type)
        from instrument_ids import to_raw_symbol

        for instrument_id, ref in ref_prices.items():
            if ref is not None and float(ref) > 0:
                continue
            try:
                raw_symbol = to_raw_symbol(instrument_id)
                quote = await fetch_latest_price(raw_symbol, mtype, exchange)
                ref_prices[instrument_id] = float(quote["price"])
            except Exception as exc:
                logger.warning(
                    "price plan spot re-anchor failed "
                    f"worker_id={worker_id} instrument_id={instrument_id} market={mtype} err={exc}"
                )

    async def start_strategy(self, worker_id: int, ref_price: float | dict[str, float | None] | None = None) -> bool:
        """启动策略

        Args:
            worker_id: Worker ID
            ref_price: 启动参考价（锚定固化价格计划；None 时计划落 pending）。
                dict = {instrument_id: ref_price}（多标的，启动确认弹窗逐标的采集），
                标量只锚定第一个标的、其余落 pending

        Returns:
            是否启动成功
        """
        # 从 starting 转换到外层异常收口都持同一把锁：A 失败写 error 未结束时，
        # B 不可能已 starting/running；锁释放后 B 的启动不会再被 A 的迟到异常覆盖。
        lock = await self._acquire_lifecycle_lock(worker_id, wait=False)
        if lock is None:
            logger.info(f"[StrategyManager] Worker {worker_id} 启动/停止正在进行，拒绝并发启动")
            return False
        with self._locks_guard:
            self._starting_workers.add(worker_id)
        acquired_new = False
        try:
            try:
                with get_db_session() as db:
                    worker = crud.get_worker(db, worker_id)
                    if worker is None:
                        raise WorkerNotFoundException(worker_id)

                    logger.info(
                        f"[StrategyManager] ===== start_strategy 被调用 ====="
                        f"\n  worker_id={worker_id} (type={type(worker_id).__name__})"
                        f"\n  数据库 name={worker.name}"
                    )

                    # Rust 日志桥按需上电（幂等）：initialize()（桥的原安装点）是泳道测试
                    # 遗留路径，生产不调用——若不在此处装桥，paper/live 的 Rust WARN+ 告警
                    # （订单被拒、断线重连等）永远不会进入 Python 日志面。axon 侧
                    # try_init 抢占式幂等：已装时返回 False，静默跳过
                    if axon_worker.install_rust_logging():
                        logger.info("[StrategyManager] Rust 日志桥已安装（WARN+ 转发至 axon_quant.rust logger）")

                    # 先拒绝本进程内尚未收口的旧 Driver，再占跨进程所有权。
                    self._reject_residual_start(worker_id)
                    # 先占跨进程所有权，再写 starting：另一个后端仍持有该 Worker
                    # 时，本进程不能创建第二个 Driver，也不能改写对方状态。
                    allowed, acquired_new = self._acquire_ownership(worker_id)
                    if not allowed:
                        raise WorkerAlreadyRunningException(worker_id)
                    # 必须等生命周期锁到手后再写 starting。否则并发 A 尚未完成
                    # error 收口时，B 会先写 starting，随后抢锁失败且无人收口。
                    started_transition = await worker_state_manager.transition(worker_id, "starting")
                    if not started_transition:
                        current = await worker_state_manager.get_state(worker_id)
                        status = current.status if current else "unknown"
                        if status == "running":
                            raise WorkerAlreadyRunningException(worker_id)
                        raise WorkerOperationException(
                            "启动", worker_id, f"取得启动锁后状态已变为 ({status})，本次启动已取消"
                        )
                    return await self._do_start_strategy_locked(worker_id, worker, db, ref_price=ref_price)
            except WorkerNotFoundException as e:
                logger.warning(f"[StrategyManager] {e.message}")
                return False
            except WorkerAlreadyRunningException as e:
                # 重复启动的输家没有自己的 run，不能把运行中实例改成 error。
                logger.info(f"[StrategyManager] 启动被拒: {e.message}")
                return False
            except _StalePaperStartError as e:
                logger.warning(f"[StrategyManager] 过期 paper 启动失败已忽略: {e}")
                return False
            except Exception as e:
                logger.error(
                    f"[StrategyManager] 启动策略失败: worker_id={worker_id}, error={e}\n{traceback.format_exc()}"
                )
                await worker_state_manager.transition(worker_id, "error", error_message=str(e))
                # 启动失败的异常发生在 per-worker 日志 sink 挂载之前，全局日志前端看不到；
                # 手动写入 per-worker 通道（文件 + 内存环），详情页日志 tab / 头部才能看到原因
                append_worker_error_log(worker_id, f"启动失败: {e}")
                return False
        finally:
            with self._locks_guard:
                self._starting_workers.discard(worker_id)
            # 启动失败/被拒且没有运行实例时归还所有权；成功启动的实例继续持有。
            if acquired_new and worker_id not in self._kernel_runs:
                self._release_ownership(worker_id)
            lock.release()

    def _rule_paper_start_lock(self, worker_id: int) -> threading.Lock:
        with self._locks_guard:
            return self._start_locks.setdefault(worker_id, threading.Lock())

    def _reject_residual_start(self, worker_id: int) -> None:
        """停止超时留下的活 Driver 必须保留所有权，禁止任何新启动尝试。"""
        from .state import strategy_registry

        run = self._kernel_runs.get(worker_id)
        if run is None:
            return
        runtime = strategy_registry.get(worker_id)
        if run.get("stop_requested") or (runtime is not None and runtime.status == "error"):
            raise RuntimeError("旧 driver 尚未退出并完成收口，请先确认停止状态后再启动")
        raise WorkerAlreadyRunningException(worker_id)

    def _acquire_ownership(self, worker_id: int) -> tuple[bool, bool]:
        """启动专用：已有句柄时拒绝重入，避免旧驱动收尾误释放新一代锁。"""
        with self._locks_guard:
            existing = self._ownership.get(worker_id)
        if existing is not None and existing.held:
            return False, False
        ownership = WorkerOwnership(worker_id)
        if not ownership.acquire():
            return False, False
        with self._locks_guard:
            self._ownership[worker_id] = ownership
        return True, True

    def _release_ownership(self, worker_id: int) -> None:
        # 部分隔离测试用 __new__ 构造仅含被测字段的 manager；未初始化所有权
        # 表等同于“没有持有锁”，不能让异常收尾再抛 AttributeError。
        locks_guard = getattr(self, "_locks_guard", None)
        ownerships = getattr(self, "_ownership", None)
        if locks_guard is None or ownerships is None:
            return
        with locks_guard:
            ownership = ownerships.pop(worker_id, None)
        if ownership is not None:
            ownership.release()

    def begin_stop_ownership(self, worker_id: int) -> tuple[bool, bool]:
        """停止前占位。返回 (是否允许, 是否本次新取得)；已有活动所有者不算新取得。"""
        with self._locks_guard:
            existing = self._ownership.get(worker_id)
        if existing is not None and existing.held:
            return True, False
        ownership = WorkerOwnership(worker_id)
        if not ownership.acquire():
            return False, False
        with self._locks_guard:
            self._ownership[worker_id] = ownership
        return True, True

    def release_prepared_stop(self, worker_id: int, *, acquired_new: bool, only_if_idle: bool = False) -> None:
        """只回滚停止方本次新取得的句柄；acquired_new=False 时不得碰启动方锁。

        only_if_idle 用于后台停止任务异常：Manager 可能仍持有未退出的 Driver，
        此时必须保留所有权。状态预检失败的即时回滚不需要该条件。
        """
        if not acquired_new:
            return
        if only_if_idle and (
            worker_id in self._kernel_runs or worker_id in self._starting_workers or worker_id in self._stopping_workers
        ):
            return
        self._release_ownership(worker_id)

    async def _acquire_lifecycle_lock(self, worker_id: int, *, wait: bool) -> threading.Lock | None:
        """获取 worker 生命周期锁。

        try_acquire 是同步非阻塞调用；等待时用 asyncio.sleep 轮询。这样任务在
        任何 await 点被取消都不可能“随后在工作线程迟到 acquire 成功却无人释放”。
        """
        lock = self._rule_paper_start_lock(worker_id)
        while not lock.acquire(blocking=False):
            if not wait:
                return None
            await asyncio.sleep(0.02)
        return lock

    async def _do_start_strategy(
        self, worker_id: int, worker, db=None, ref_price: float | dict[str, float | None] | None = None
    ) -> bool:
        """实际执行策略启动操作

        使用 axon_quant 的 exchange adapter 替代 交易引擎的 TradingNode。

        Args:
            worker_id: Worker ID
            worker: Worker ORM 对象
            db: 数据库会话（可选）
            ref_price: 启动参考价（锚定固化价格计划）

        Returns:
            是否启动成功
        """
        # 公开 start_strategy 走 _locked 并已持锁；测试/恢复路径直调本方法时
        # 仍自行获取同一把锁，保持启动互斥契约。
        lock = await self._acquire_lifecycle_lock(worker_id, wait=False)
        if lock is None:
            raise WorkerAlreadyRunningException(worker_id)
        acquired_new = False
        try:
            self._reject_residual_start(worker_id)
            allowed, acquired_new = self._acquire_ownership(worker_id)
            if not allowed:
                raise WorkerAlreadyRunningException(worker_id)
            return await self._do_start_strategy_locked(worker_id, worker, db, ref_price)
        finally:
            if acquired_new and worker_id not in self._kernel_runs:
                self._release_ownership(worker_id)
            lock.release()

    async def _do_start_strategy_locked(
        self, worker_id: int, worker, db=None, ref_price: float | dict[str, float | None] | None = None
    ) -> bool:
        from .state import StrategyRuntime, strategy_registry

        logger.info(
            f"[StrategyManager] ===== _do_start_strategy 开始 ====="
            f"\n  入参 worker_id={worker_id} (type={type(worker_id).__name__})"
            f"\n  入参 worker.id={worker.id} (type={type(worker.id).__name__})"
            f"\n  入参 worker.name={worker.name}"
        )

        runtime = strategy_registry.get(worker_id)
        if runtime is None:
            # 直调路径（core_service 进程内启动）在 lifespan 全量注册之后创建的
            # worker 不在注册表中（create_worker 只落 DB），此处兜底注册，
            # 口径与 _load_workers_from_db 一致
            runtime = StrategyRuntime(
                worker_id=worker.id,
                strategy_id=worker.strategy_id,
                name=worker.name or f"worker-{worker.id}",
                status="stopped",
            )
            strategy_registry.register(runtime)
            logger.info(f"[StrategyManager] Worker {worker.id} 未在注册表中，已兜底注册后继续启动")

        if worker_id in self._kernel_runs:
            self._reject_residual_start(worker_id)
        if runtime.is_running:
            raise WorkerAlreadyRunningException(worker_id)

        # Worker ORM 没有独立 exchange 列，真实来源是 trading_config；这里只保留
        # 对旧对象/测试桩属性的兼容读取，稍后与配置交叉核对，不能让默认值掩盖 okx。
        worker_exchange = getattr(worker, "exchange", None)
        if hasattr(worker_exchange, "value"):
            worker_exchange = worker_exchange.value

        # 兜底取 paper：与 schemas.TradingConfig.trading_mode 默认值一致（此前兜底 testnet
        # 会让未显式配置的 worker 假装走 testnet，实际 monetize 路径并没有 testnet 语义）
        trading_mode = getattr(worker, "trading_mode", "paper") or "paper"
        if hasattr(trading_mode, "value"):
            trading_mode = trading_mode.value

        # 创建日志目录
        backend_dir = os.path.dirname(os.path.dirname(__file__))
        log_directory = os.path.join(backend_dir, "logs", "worker")
        os.makedirs(log_directory, exist_ok=True)

        # 加载策略
        try:
            from backtest.strategy_loader_service import StrategyLoaderService
            from strategy.models import Strategy

            # 关联的策略对象
            strategy = getattr(worker, "strategy", None)
            if strategy is None and db is not None:
                strategy = db.query(Strategy).filter(Strategy.id == worker.strategy_id).first()

            if strategy is None:
                msg = f"无法找到 worker {worker_id} 关联的策略"
                raise ValueError(msg)

            # 解析交易配置，获取统一标的 ID 和时间周期
            from instrument_ids import InstrumentId, raw_instrument_map

            trading_config = worker.get_trading_config_dict() if hasattr(worker, "get_trading_config_dict") else {}
            config_venue = trading_config.get("venue")
            if config_venue and worker_exchange and str(config_venue).lower() != str(worker_exchange).lower():
                raise ValueError(
                    f"worker {worker_id} 的 exchange 属性 {worker_exchange} 与 "
                    f"trading_config.venue {config_venue} 不一致，拒绝启动"
                )
            exchange = config_venue or worker_exchange or "BINANCE"
            exchange = str(exchange).strip().lower()
            instrument_ids = [
                str(InstrumentId(value))
                for value in (worker.get_instrument_ids() if hasattr(worker, "get_instrument_ids") else [])
            ]
            # K线周期读取：interval 为 canonical 键，兼容迁移 41 前的旧 timeframe 键
            timeframe = trading_config.get("interval") or trading_config.get("timeframe", "1h")

            if not instrument_ids:
                msg = f"worker {worker_id} 未配置交易标的"
                raise ValueError(msg)
            for instrument_id in instrument_ids:
                if InstrumentId(instrument_id).venue != str(exchange).upper():
                    raise ValueError(f"标的 {instrument_id} 的 venue 与 worker exchange {exchange} 不一致，拒绝启动")
            # 同一交易所的 raw symbol 不得同时映射到两个统一身份（如现货/永续共用 raw）。
            raw_instrument_map(instrument_ids)

            # 解析策略参数
            params = {}
            if strategy.parameters:
                try:
                    raw_params = (
                        json.loads(strategy.parameters) if isinstance(strategy.parameters, str) else strategy.parameters
                    )
                    if isinstance(raw_params, dict):
                        params = raw_params
                except (json.JSONDecodeError, TypeError) as e:
                    logger.warning(f"[StrategyManager] 策略参数 JSON 解析失败: {e}")

            # 合并 worker 级策略参数覆盖（来源：创建表单 params → config['strategy_params']，
            # 及 API 直接写入 config 的存量数据）：合并序「策略行参数 < worker 参数」。
            # 值为 None 视为未覆盖（表单层已过滤空值，这里是第二道防线，占位项不污染运行参数）
            override_params = (worker.get_config_dict() or {}).get("strategy_params")
            if isinstance(override_params, dict):
                params.update({k: v for k, v in override_params.items() if v is not None})

            # R2 防护：特征类策略在 paper/live 无数据源，启动即拒绝（覆盖下方全部路由分支）
            self._reject_feature_strategy_if_configured(worker_id, params)

            # RL 策略不走 StrategyLoaderService（那里只加载规则 / LLM 策略源码）：
            # 模型与观测规格直接注册到统一内核 / LiveDriver 的 RL host
            if (getattr(strategy, "strategy_type", None) or "rule") == "rl":
                if len(instrument_ids) > 1:
                    # 路线图第 1 项：RL 按标的执行；本轮维持只挂首标的（spec D4）
                    logger.warning(
                        f"[StrategyManager] worker {worker_id} RL 策略多标的暂只挂首个标的: "
                        f"instrument_ids={instrument_ids}, 首标的={instrument_ids[0]}"
                    )
                rl_mode = trading_config.get("trading_mode", trading_mode)
                if rl_mode == "live":
                    # 实盘闸门（设计文档 9.4）：testnet 对账通过前不放行主网；
                    # OKX 另给 venue 级 code，避免矩阵放行 OKX swap 被误读成放行主网
                    try:
                        ensure_worker_trading_mode(exchange, "live")
                    except MarketSelectionError as exc:
                        raise ValueError(f"{exc.code}: {exc}") from exc
                    msg = f"worker {worker_id} 配置了 RL 主网实盘（live），主网闸门尚未开放，请先使用 testnet 模式"
                    raise ValueError(msg)
                instrument_class = trading_config.get("instrument_class", "swap")
                if rl_mode == "testnet":
                    self.start_rl_live(worker_id, params, timeframe, instrument_ids, exchange, instrument_class)
                elif rl_mode == "paper":
                    self.start_rl_paper(worker_id, params, timeframe, instrument_ids, exchange, instrument_class)
                else:
                    msg = (
                        f"worker {worker_id} 的 RL 策略 trading_mode={rl_mode} 不支持，"
                        "可选: paper（模拟盘）/ testnet（合约测试网实盘）"
                    )
                    raise ValueError(msg)
                await self._finalize_start(worker_id, runtime, db)
                logger.info(f"[StrategyManager] RL 循环已启动: worker_id={worker_id}, mode={rl_mode}")
                return True

            # 规则/LLM 路由模式与 RL 同构：trading_config 可覆盖 worker 属性；
            # 主网闸门未开放前 live 拒绝启动（上方 RL 分支同款语义）
            rule_mode = trading_config.get("trading_mode", trading_mode)
            if rule_mode == "live":
                # 主网闸门未开放前 live 拒绝启动（与上方 RL 分支同语义）；
                # OKX 主网单独给 okx_live_not_ready code
                try:
                    ensure_worker_trading_mode(exchange, "live")
                except MarketSelectionError as exc:
                    raise ValueError(f"{exc.code}: {exc}") from exc
                msg = f"worker {worker_id} 配置了主网实盘（live），主网闸门尚未开放，请先使用 testnet 模式"
                raise ValueError(msg)

            # paper/live 录制文件按 worker 命名、放在 worker/ 子目录：loader 缺省
            # {strategy}_{mode}_{ts}.jsonl 每次启动换名，Worker 决策页无法定位。
            # 仅 cascade 策略需要录制（rule/RL 不读该键），条件注入避免污染非
            # cascade 的策略参数。replay_file 取相对 replay_root 的路径
            # （worker/worker_{id}.jsonl），与 worker_replay_path 单源一致；
            # 用户显式 replay_file 优先，setdefault 不覆盖。
            if strategy.name == "cascade_signal":
                params.setdefault(
                    "replay_file",
                    worker_replay_path(worker_id).relative_to(default_replay_dir()).as_posix(),
                )

            # D2 多标的逐标的实例（spec 2026-11-28）：参数 = 公共 + 标的覆盖（resolver 唯一出口），
            # 每个标的一个独立策略实例（指标窗口/持仓状态隔离），共享同一账户与风控。
            # resolve/loader 均为函数内 import：strategy 包与 workers 包循环依赖（既有注释同款）
            from strategy.param_resolver import resolve_strategy_params

            by_instrument = (worker.get_config_dict() or {}).get("strategy_params_by_instrument") or {}
            strategy_instances: dict[str, Any] = {}
            for instrument_id in instrument_ids:
                instrument_params = resolve_strategy_params(params, by_instrument, instrument_id)
                strategy_instances[instrument_id] = StrategyLoaderService.load_strategy(
                    # Strategy 模型的策略名字段是 name（无 strategy_name 属性）
                    strategy_name=strategy.name,
                    strategy_params=instrument_params,
                    instrument_ids=[instrument_id],
                    bar_types=[timeframe],
                    run_mode="live" if rule_mode == "testnet" else "paper",
                )
            strategy_instance = strategy_instances[instrument_ids[0]]
        except Exception as e:
            logger.error(f"[StrategyManager] 策略加载失败: worker_id={worker_id}, error={e}\n{traceback.format_exc()}")
            # 加载失败直接抛出，由 start_strategy 的异常处理统一上报 worker error 状态
            raise

        logger.info(
            f"[StrategyManager] 策略已加载: worker_id={worker_id}, strategy_class={type(strategy_instance).__name__}"
        )

        # 价格计划固化（spec §3.3/§4.A）：与启动确认弹窗的 preview 互为镜像——
        # 同一 price_plan 纯函数 + 同一 ref ⇒ 预览必然等于执行计划。
        # ref_price 归一为逐标的入参：dict = 弹窗逐标的采集（多标的分散执行）；
        # 标量 = 只锚定第一个标的、其余现价重锚；未提供（重启恢复 / restart /
        # 批量）= 全部现价重锚。取价失败该标的落 pending，固化失败不阻断启动。
        if isinstance(ref_price, dict):
            # ref_prices dict 里缺键的标的视为缺失，走下方现价重锚
            ref_prices = {instrument_id: ref_price.get(instrument_id) for instrument_id in instrument_ids}
        elif ref_price is not None and float(ref_price) > 0:
            ref_prices = {
                instrument_ids[0]: float(ref_price),
                **{instrument_id: None for instrument_id in instrument_ids[1:]},
            }
        else:
            ref_prices = {instrument_id: None for instrument_id in instrument_ids}
        # 缺失标的一律用启动实时价重锚（旧固化价不保留）；失败仍落 pending 占位
        try:
            await self._anchor_missing_refs_with_spot(
                worker_id,
                strategy.name,
                ref_prices,
                exchange,
                _price_plan_market_type(trading_config.get("instrument_class", "spot")),
            )
        except Exception as exc:
            logger.warning(f"price plan spot anchor failed worker_id={worker_id} err={exc}")
        try:
            self._persist_worker_price_plan(worker_id, strategy.name, params, ref_prices, by_instrument)
        except Exception as exc:
            logger.warning(f"price plan persist failed worker_id={worker_id} err={exc}")

        # 规则/LLM 路由：testnet → LiveDriver 接合约测试网真实账户，其余按 paper 演练
        if rule_mode == "testnet":
            self.start_crypto_live(
                worker_id,
                params,
                strategy_instances,
                timeframe,
                instrument_ids,
                exchange,
                trading_config.get("instrument_class", "swap"),
            )
            await self._finalize_start(worker_id, runtime, db)
            logger.info(f"[StrategyManager] 规则/LLM testnet 驱动循环已启动: worker_id={worker_id}")
            return True

        # 规则/LLM paper 演练统一挂 PaperDriver（testnet 公共行情 + 内置撮合，
        # 与回测 Kernel 同一份 Rust 引擎口径）
        driver, risk_enabled = self._assemble_rule_paper_driver(
            worker_id,
            strategy_instances,
            params,
            timeframe,
            instrument_ids,
            exchange=exchange,
            instrument_class=trading_config.get("instrument_class", "swap"),
        )

        raw_symbols = [to_venue_symbol(instrument_id) for instrument_id in instrument_ids]
        gateway_enabled = _paper_gateway_enabled(params)
        replay_tick_interval_s = _resolve_replay_tick_interval_s(params)
        gateway_tick_interval_s = (
            _resolve_positive_tick_interval_s(params, "book_gateway_tick_interval_ms") if gateway_enabled else None
        )
        stop_event = threading.Event()
        startup_result: dict[str, str] = {}
        generation = uuid.uuid4().hex
        thread = threading.Thread(
            target=self._paper_thread_main,
            # 首轮拉 2 根：规则/LLM 无观测窗口预热需求（RL 传 window+2）
            args=(
                worker_id,
                driver,
                timeframe,
                raw_symbols,
                2,
                stop_event,
                risk_enabled,
                replay_tick_interval_s,
                gateway_tick_interval_s,
                gateway_enabled,
                startup_result,
            ),
            kwargs={"instrument_ids": instrument_ids, "venue": exchange.upper()},
            daemon=True,
            name=f"paper-driver-{worker_id}",
        )
        run = {
            "generation": generation,
            "driver": driver,
            "stop_event": stop_event,
            "thread": thread,
        }
        self._kernel_runs[worker_id] = run
        thread.start()
        try:
            await self._wait_for_paper_startup(worker_id, run, startup_result)
        except Exception as exc:
            # 当前仍持 start 生命周期锁，不可能有新 B 插入。先对本代落 error，
            # 再按身份清理；不能先 pop 后用 get() is run 判断，否则本代也会被误判。
            from .state import strategy_registry

            if self._kernel_runs.get(worker_id) is run:
                strategy_registry.update_status(worker_id, "error", error_message=str(exc))
                if db is not None:
                    crud.update_worker_status(db, worker_id, "error")
                    db.commit()
                self._kernel_runs.pop(worker_id, None)
            raise

        logger.info(
            f"[StrategyManager] paper driver 已启动: worker_id={worker_id}, "
            f"instrument_ids={instrument_ids}, raw_symbols={raw_symbols}, interval={timeframe}, "
            f"gateway_books={gateway_enabled}, bar_source={'REST' if gateway_enabled else 'feed_bar'}"
        )

        # 统一收尾：注册表 / DB / worker_state 三处状态流转；同代校验防止旧启动晚到。
        if self._kernel_runs.get(worker_id) is not run:
            raise _StalePaperStartError("paper 启动完成前运行实例已被新一代替换")
        await self._finalize_start(worker_id, runtime, db, generation=generation)

        logger.info(f"[StrategyManager] 策略已启动: worker_id={worker_id}")
        return True

    async def _wait_for_paper_startup(
        self, worker_id: int, run: dict[str, Any], startup_result: dict[str, str]
    ) -> None:
        """等待驱动线程完成 connect/start；失败只清理同一代 run。"""
        thread = run["thread"]
        while "status" not in startup_result:
            if not thread.is_alive():
                break
            await asyncio.sleep(0.05)
        if startup_result.get("status") != "started":
            # 不在此处 pop：调用方需要 run 身份完成同代 error 收口，然后再清理。
            raise RuntimeError(startup_result.get("error") or "paper 驱动线程在启动完成前退出")

    def _assemble_rule_paper_driver(
        self,
        worker_id: int,
        strategy_instances: dict[str, Any],
        params: dict[str, Any],
        timeframe: str,
        instrument_ids: list[str],
        exchange: str = "binance",
        instrument_class: str = "swap",
    ) -> tuple[Any, bool]:
        """装配规则/LLM 策略的 PaperDriver（不启动泵线程，可独立测试）。

        strategy_instances: {symbol: 已加载策略实例}（逐标的参数已由调用方 resolve 完成）。
        每个标的各挂一个 RustStrategyAdapter；资金/风控仍取公共 params（D2 共享账户口径）。

        fee_rate 用引擎默认（None → 0.001），与回测 Kernel 同口径；RL 路径
        才传模型 meta 记录的训练费率（缺字段回落 RL_TRANSACTION_COST）。策略必须经 RustStrategyAdapter
        适配后挂载：target_position 占比换算 / hold 保持目标位 / ctx.features
        注入三处语义都由它对齐回测行为，直接挂 BaseStrategy 会全部偏差。

        Returns:
            (driver, 是否已装配 pre-trade 风控)
        """
        from axon_quant import worker as axon_worker

        from strategy.rust_adapter import RustStrategyAdapter

        if timeframe not in _PAPER_INTERVAL_SECONDS:
            msg = f"worker {worker_id} paper 模式不支持时间周期 {timeframe}，支持: {sorted(_PAPER_INTERVAL_SECONDS)}"
            raise ValueError(msg)

        initial_cash = float(params.get("initial_capital", 100_000.0))
        raw_symbols = [to_venue_symbol(value) for value in instrument_ids]
        # paper 行情源只支持 USDT-M 永续（BINANCE fapi / OKX v5 swap）；若允许
        # spot ID，会把永续行情喂给现货账务。因此这里明确只接受永续。
        futures_mode = all(value.split(".", 1)[0].upper().endswith("-PERP") for value in instrument_ids)
        if not futures_mode:
            raise ValueError(
                "paper 当前仅支持 USDT-M 永续 instrument_id（如 BTCUSDT-PERP.BINANCE / BTCUSDT-PERP.OKX）；"
                "历史 spot 配置须经身份迁移器按实际永续行情语义转换"
            )
        exchange_name = str(exchange or "binance").strip().lower()
        if exchange_name not in ("binance", "okx") or any(
            not value.upper().endswith(f".{exchange_name.upper()}") for value in instrument_ids
        ):
            raise ValueError("paper 行情泵仅支持 binance / okx 的 USDT 永续 instrument_id；其他 venue 不能共用该行情源")
        enable_events = bool(params.get("enable_event_callbacks", False))
        gateway_enabled = _paper_gateway_enabled(params)
        replay_path_raw = params.get("book_replay_path")
        recording_path_raw = params.get("book_recording_path")
        driver_kwargs: dict[str, Any] = {}
        if recording_path_raw:
            # QuantCell 尚未开放录制文件的路径、轮转和清理策略，任何模式都不允许静默忽略该键。
            raise ValueError("QuantCell paper 暂不开放 book_recording_path")
        if gateway_enabled:
            if not enable_events:
                raise ValueError("配置 book_gateway_enabled 时必须同时开启 enable_event_callbacks")
            if replay_path_raw:
                raise ValueError("book_gateway_enabled 不能与 book_replay_path 同时配置")
            if exchange.lower() != "binance":
                raise ValueError("实时 gateway 簿当前仅支持 binance USDT-M 永续行情")
            if str(instrument_class).lower() != "swap":
                raise ValueError("实时 gateway 簿当前仅支持 binance USDT-M 永续行情")
            from axon_quant.exchange import ExchangeConfig, ExchangeId

            driver_kwargs["gateway_config"] = ExchangeConfig(
                exchange_id=ExchangeId.Binance,
                api_key="",
                api_secret="",
                rest_base_url="https://testnet.binancefuture.com",
                ws_url="wss://fstream.binancefuture.com/ws",
                testnet=True,
                proxy=_resolve_exchange_proxy(exchange),
            )
            # REST 收市 K 线仍是唯一 on_bar 来源；gateway 只提供 trade/簿。
            driver_kwargs["rest_bar_source"] = True
        if replay_path_raw:
            if not enable_events:
                raise ValueError("配置 book_replay_path 时必须同时开启 enable_event_callbacks")
            rows_per_tick = int(params.get("book_replay_rows_per_tick", 1))
            if rows_per_tick < 0:
                raise ValueError("book_replay_rows_per_tick 必须是非负整数")
            driver_kwargs["book_replay_path"] = str(_resolve_book_replay_path(replay_path_raw))
            driver_kwargs["book_replay_rows_per_tick"] = rows_per_tick
        driver = axon_worker.PaperDriver(
            instrument_ids,
            initial_cash=initial_cash,
            futures=futures_mode,
            interval=timeframe,
            raw_symbols=raw_symbols,
            **driver_kwargs,
        )
        for instrument_id in instrument_ids:
            # 逐标的独立实例（指标窗口/持仓状态隔离），共享同一账户。
            driver.add_strategy(
                RustStrategyAdapter(
                    strategy_instances[instrument_id],
                    initial_cash=initial_cash,
                    instrument_id=instrument_id,
                ),
                instrument_id=instrument_id,
                enable_events=enable_events,
            )
        # B3：pre-trade 风控装配（opt-in，未配置行为不变）
        risk_enabled = apply_risk_config(driver, params, worker_id, initial_cash)
        return driver, risk_enabled

    async def _finalize_start(self, worker_id: int, runtime, db=None, generation: str | None = None) -> None:
        """启动成功后的统一收尾：注册表 / DB / worker_state 三处状态流转。

        规则策略与 RL 实盘两条启动路径共用，避免各写一份后漂移。
        传 generation 时只允许该代 paper run 写入 running。
        """
        from .state import strategy_registry

        if generation is not None:
            run = self._kernel_runs.get(worker_id)
            if run is None or run.get("generation") != generation or run.get("stop_requested"):
                raise _StalePaperStartError(f"worker {worker_id} 的过期/已停止启动不得覆盖最终状态")

        strategy_registry.update_status(worker_id, "running")
        runtime.set_pid(os.getpid())
        if runtime.started_at is None:
            runtime.started_at = datetime.now(UTC).isoformat()
        if db is not None:
            crud.update_worker_status(db, worker_id, "running", pid=os.getpid())
            db.commit()
        await worker_state_manager.transition(worker_id, "running")

    def _load_rl_spec(self, worker_id: int, params: dict[str, Any]) -> dict[str, Any]:
        """加载 RL 模型并整理推理回调 + 观测规格（回测内核 / LiveDriver 共用）。

        校验链：model_path 存在 → 观测规格元数据存在 → spec_version 匹配 → 模型可加载。
        params 带 `ensemble_id` 时走集成路径，成员 obs 规格经一致性校验，以第一成员为准。

        Returns:
            dict：predict / model_id / spec_version / window_size / features /
            action_space / stats / fee_rate，调用方按序传入 add_rl_strategy 即可；
            `fee_rate` 取自训练产物 meta（缺字段回落 `RL_TRANSACTION_COST`）。

        Raises:
            ValueError: 模型文件缺失、缺少观测规格元数据、`spec_version` 不匹配，
                或原生扩展 / SB3 不可用。调用方必须按启动失败处理，不能回退到规则策略。
        """
        from services.rl_service import (
            KERNEL_ACTION_SPACE,
            KERNEL_FEATURES,
            KERNEL_SPEC_VERSION,
            KERNEL_WINDOW_SIZE,
            RLService,
            make_predict_fn,
            observation_stats_from_meta,
            require_kernel_obs,
            rl_meta_path,
            transaction_cost_from_meta,
        )

        # ---- 集成分支:ensemble_id 优先于 model_path(spec §4.3) ----
        # 校验/成员加载全部收敛在 services 层,worker 只做内核 spec 组装
        ensemble_id = str(params.get("ensemble_id") or "").strip()
        if ensemble_id:
            # 函数内 import:与上方延迟 import 块同风格,避免模块加载期拉起重依赖链
            from services.ensemble_aggregator import make_ensemble_predict_fn
            from services.ensemble_service import load_ensemble_spec

            requested_spec = str(params.get("spec_version") or KERNEL_SPEC_VERSION)
            member_specs = load_ensemble_spec(ensemble_id, spec_version=requested_spec)
            meta = member_specs.meta
            # 内核 host 只喂指标向量 obs：原始序列模型显式拒绝（不静默错维推理）
            require_kernel_obs(meta)
            return {
                "predict": make_ensemble_predict_fn(member_specs.member_predict_fns),
                "model_id": ensemble_id,
                "spec_version": requested_spec,
                "window_size": int(meta.get("window_size") or KERNEL_WINDOW_SIZE),
                "features": meta.get("features") or KERNEL_FEATURES,
                "action_space": KERNEL_ACTION_SPACE,
                # stats 以第一成员 meta 为基准(全成员已通过一致性校验)
                "stats": observation_stats_from_meta(meta, model_path=member_specs.representative_path),
                "fee_rate": transaction_cost_from_meta(meta),
            }

        model_path = str(params.get("model_path") or "").strip()
        if not model_path:
            msg = f"worker {worker_id} 的 RL 策略缺少 model_path 参数"
            raise ValueError(msg)
        if not os.path.isfile(model_path):
            msg = f"RL 模型文件不存在: {model_path}"
            raise ValueError(msg)

        meta_file = rl_meta_path(model_path)
        if not meta_file.is_file():
            msg = f"RL 模型缺少观测规格元数据，无法校验口径: {meta_file}"
            raise ValueError(msg)
        meta = json.loads(meta_file.read_text(encoding="utf-8"))

        requested_spec = str(params.get("spec_version") or KERNEL_SPEC_VERSION)
        if meta.get("spec_version") != requested_spec:
            msg = f"RL 模型 spec_version 不匹配: 模型={meta.get('spec_version')} 期望={requested_spec}"
            raise ValueError(msg)

        # 内核 host 只喂指标向量 obs：原始序列模型显式拒绝（不静默错维推理）
        require_kernel_obs(meta)

        model = RLService().load_model(model_path)
        if model is None:
            msg = f"无法加载 RL 模型: {model_path}"
            raise ValueError(msg)

        return {
            "predict": make_predict_fn(model),
            "model_id": str(meta.get("model_id") or Path(model_path).stem),
            "spec_version": requested_spec,
            "window_size": int(meta.get("window_size") or KERNEL_WINDOW_SIZE),
            "features": meta.get("features") or KERNEL_FEATURES,
            "action_space": KERNEL_ACTION_SPACE,
            # 训练期归一化统计量：缺了内核 Z-Score 恒为 0，与训练分布不一致
            "stats": observation_stats_from_meta(meta, model_path=model_path),
            # 成本口径与训练同源：训练用的 cost profile 落在 meta；旧模型回落常量
            "fee_rate": transaction_cost_from_meta(meta),
        }

    def build_rl_kernel(
        self,
        worker_id: int,
        params: dict[str, Any],
        timeframe: str,
        instrument_ids: list[str],
    ):
        """校验 RL 模型并把推理回调注册到统一内核的 RL host（回测用）。

        只做「构造 + 注册」：内核需要逐 bar 数据驱动才能跑。实时驱动已改走
        `start_rl_live`（LiveDriver），本方法保留给回测 / 后续 pump 接入复用。

        Args:
            worker_id: Worker ID（用于缓存 kernel 与日志）
            params: 策略参数，需含 `model_path`；可选 `spec_version` / `initial_capital`
            timeframe: K 线周期（内核据此推导收市时刻）
            instrument_ids: 统一标的 ID 列表，RL host 只挂第一个

        Returns:
            已装配 RL host 的 `worker.Kernel`
        """
        # 延迟导入：原生扩展与 RL 服务都是可选重依赖
        from axon_quant import worker as axon_worker

        spec = self._load_rl_spec(worker_id, params)

        instrument_id = instrument_ids[0]
        kernel = axon_worker.Kernel(
            initial_cash=float(params.get("initial_capital", 100_000.0)),
            interval=timeframe,
            # 费率与训练环境同源：取训练产物 meta 记录的成本（缺字段回落常量）
            fee_rate=spec["fee_rate"],
        )
        kernel.add_rl_strategy(
            spec["predict"],
            spec["model_id"],
            spec["spec_version"],
            spec["window_size"],
            spec["features"],
            spec["action_space"],
            instrument_id,
            stats=spec["stats"],
        )
        self._rl_kernels[worker_id] = kernel

        logger.info(
            f"[StrategyManager] RL host 已注册: worker_id={worker_id}, "
            f"model_id={spec['model_id']}, spec_version={spec['spec_version']}, instrument_id={instrument_id}"
        )
        return kernel

    def start_rl_live(
        self,
        worker_id: int,
        params: dict[str, Any],
        timeframe: str,
        instrument_ids: list[str],
        exchange: str,
        instrument_class: str,
    ) -> dict[str, Any]:
        """装配 RL 实盘 LiveDriver 并启动逐 tick 驱动线程（testnet）。

        构造过程不联网（connect 在驱动线程里做），配置 / 凭证 / 模型问题
        直接抛 ValueError，由调用方按启动失败上报。

        v1 边界：仅 Binance USDT-M 永续 testnet（spot 不支持、主网闸门未开，
        见设计文档 9.4）。

        Args:
            worker_id: Worker ID（用于运行态缓存与 journal 定位）
            params: 策略参数，需含 `model_path`；可选 `credentials_account`
                （缺省回退系统配置的测试网 Key）/ `spec_version` / `initial_capital`
            timeframe: K 线周期（驱动 bar 闭合节奏）
            instrument_ids: 统一标的 ID 列表，RL host 只挂第一个
            exchange: 交易所标识（v1 仅 binance）
            instrument_class: 合约类别（v1 仅 swap）

        Returns:
            运行态 dict：{driver, stop_event, thread, journal_path}
        """
        from axon_quant import worker as axon_worker

        if exchange.lower() not in ("binance", "okx"):
            msg = f"worker {worker_id} RL 实盘仅支持 binance/okx，当前配置: {exchange}"
            raise ValueError(msg)
        if str(instrument_class).lower() != "swap":
            msg = (
                f"worker {worker_id} RL 实盘 v1 仅支持永续合约（swap），"
                f"当前 instrument_class={instrument_class}，spot 暂不支持"
            )
            raise ValueError(msg)
        self._require_perp_instrument_ids(worker_id, instrument_ids)

        # 凭证解析：策略参数 credentials_account 优先，缺省回退系统配置的测试网 Key
        api_key, api_secret, passphrase = _resolve_live_credential_bundle(worker_id, exchange, params)

        # 按 venue 装配 testnet/Demo 配置（Binance USDT-M / OKX Demo）
        config = _testnet_exchange_config(exchange, api_key, api_secret, passphrase)

        # spec 需在 driver 构造前就位：fee_rate 取自训练产物 meta
        spec = self._load_rl_spec(worker_id, params)
        first_instrument_id = instrument_ids[0]
        raw_symbols = [to_venue_symbol(value) for value in instrument_ids]

        driver = axon_worker.LiveDriver(
            config,
            instrument_ids,
            initial_cash=float(params.get("initial_capital", 100_000.0)),
            interval=timeframe,
            raw_symbols=raw_symbols,
            # 费率与训练环境同源：取训练产物 meta 记录的成本（缺字段回落常量）
            fee_rate=spec["fee_rate"],
            # adopt 持仓接管（与引擎默认一致）：fresh start 遇交易所残留持仓时
            # 抄进影子账本带仓起跑；前端本期无此表单，需要 reject 时手改 worker params
            existing_positions=params.get("existing_positions", "adopt"),
        )

        driver.add_rl_strategy(
            spec["predict"],
            spec["model_id"],
            spec["spec_version"],
            spec["window_size"],
            spec["features"],
            spec["action_space"],
            first_instrument_id,
            stats=spec["stats"],
        )
        # B3：pre-trade 风控装配（opt-in，未配置行为不变）
        risk_enabled = apply_risk_config(driver, params, worker_id, float(params.get("initial_capital", 100_000.0)))

        journal_path = self._rl_live_journal_path(worker_id)
        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._driver_live_thread_main,
            args=(
                worker_id,
                driver,
                journal_path,
                stop_event,
                # live 成交落库：构造失败返回 None，线程内跳过轮询，不阻断启动
                self._build_live_trade_sync(
                    worker_id,
                    api_key,
                    api_secret,
                    instrument_ids,
                    venue=exchange,
                    passphrase=passphrase,
                ),
                risk_enabled,
            ),
            daemon=True,
            name=f"rl-live-{worker_id}",
        )
        thread.start()
        live = {
            "driver": driver,
            "stop_event": stop_event,
            "thread": thread,
            "journal_path": journal_path,
        }
        self._kernel_runs[worker_id] = live

        logger.info(
            f"[StrategyManager] RL LiveDriver 已装配: worker_id={worker_id}, "
            f"instrument_ids={instrument_ids}, interval={timeframe}, journal={journal_path}"
        )
        return live

    def start_crypto_live(
        self,
        worker_id: int,
        params: dict[str, Any],
        strategy_instances: dict[str, Any],
        timeframe: str,
        instrument_ids: list[str],
        exchange: str,
        instrument_class: str,
    ) -> dict[str, Any]:
        """装配规则/LLM 策略的实盘 LiveDriver 并启动逐 tick 驱动线程（testnet）。

        闸门 / 凭证 / ExchangeConfig / journal resume 语义与 start_rl_live 同构；
        差异仅在策略挂载（RustStrategyAdapter 包装 + add_strategy）与费率口径
        （引擎默认 0.001，与 paper/回测一致，不传训练环境费率）。构造过程不
        联网（connect 在驱动线程里做），配置 / 凭证问题直接抛 ValueError，
        由调用方按启动失败上报。

        v1 边界：仅 Binance USDT-M 永续 testnet（spot 不支持、主网闸门未开，
        见设计文档 9.4）。

        Args:
            worker_id: Worker ID（用于运行态缓存与 journal 定位）
            params: 策略参数；可选 `credentials_account`（缺省回退系统配置的测试网 Key）
                与 `initial_capital`
            strategy_instances: {instrument_id: 已加载策略实例}，逐标的经 RustStrategyAdapter 包装挂载
            timeframe: K 线周期（驱动 bar 闭合节奏）
            instrument_ids: 统一标的 ID 列表，逐标的挂载（共享账户多实例）
            exchange: 交易所标识（v1 仅 binance）
            instrument_class: 合约类别（v1 仅 swap）

        Returns:
            运行态 dict：{driver, stop_event, thread, journal_path}
        """
        from axon_quant import worker as axon_worker

        from strategy.rust_adapter import RustStrategyAdapter

        if exchange.lower() not in ("binance", "okx"):
            msg = f"worker {worker_id} 实盘仅支持 binance/okx，当前配置: {exchange}"
            raise ValueError(msg)
        if str(instrument_class).lower() != "swap":
            msg = (
                f"worker {worker_id} 实盘 v1 仅支持永续合约（swap），"
                f"当前 instrument_class={instrument_class}，spot 暂不支持"
            )
            raise ValueError(msg)
        self._require_perp_instrument_ids(worker_id, instrument_ids)

        # 凭证解析：策略参数 credentials_account 优先，缺省回退系统配置的测试网 Key
        api_key, api_secret, passphrase = _resolve_live_credential_bundle(worker_id, exchange, params)

        # 按 venue 装配 testnet/Demo 配置（Binance USDT-M / OKX Demo）
        config = _testnet_exchange_config(exchange, api_key, api_secret, passphrase)

        initial_cash = float(params.get("initial_capital", 100_000.0))
        raw_symbols = [to_venue_symbol(value) for value in instrument_ids]
        driver = axon_worker.LiveDriver(
            config,
            instrument_ids,
            initial_cash=initial_cash,
            interval=timeframe,
            raw_symbols=raw_symbols,
            # adopt 持仓接管（与引擎默认一致）：fresh start 遇交易所残留持仓时
            # 抄进影子账本带仓起跑；前端本期无此表单，需要 reject 时手改 worker params
            existing_positions=params.get("existing_positions", "adopt"),
        )
        for instrument_id in instrument_ids:
            # 逐标的独立实例（与 paper 同口径），共享账户/风控。
            driver.add_strategy(
                RustStrategyAdapter(
                    strategy_instances[instrument_id],
                    initial_cash=initial_cash,
                    instrument_id=instrument_id,
                ),
                instrument_id=instrument_id,
            )
        # B3：pre-trade 风控装配（opt-in，未配置行为不变）
        risk_enabled = apply_risk_config(driver, params, worker_id, initial_cash)

        journal_path = self._live_journal_path(worker_id)
        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._driver_live_thread_main,
            args=(
                worker_id,
                driver,
                journal_path,
                stop_event,
                # live 成交落库：构造失败返回 None，线程内跳过轮询，不阻断启动
                self._build_live_trade_sync(
                    worker_id,
                    api_key,
                    api_secret,
                    instrument_ids,
                    venue=exchange,
                    passphrase=passphrase,
                ),
                risk_enabled,
            ),
            daemon=True,
            name=f"live-{worker_id}",
        )
        thread.start()
        live = {"driver": driver, "stop_event": stop_event, "thread": thread, "journal_path": journal_path}
        self._kernel_runs[worker_id] = live

        logger.info(
            f"[StrategyManager] LiveDriver 已装配（规则/LLM）: worker_id={worker_id}, "
            f"instrument_ids={instrument_ids}, interval={timeframe}, journal={journal_path}"
        )
        return live

    @staticmethod
    def _reject_feature_strategy_if_configured(worker_id: int, params: dict[str, Any]) -> None:
        """R2 防护：配置了因子特征的策略拒绝 paper/testnet（live）启动。

        回测由 engine_service 按 factor_name/factor_names attach_feature_frames
        逐 bar 注入 ctx.features；paper/live 只喂 OHLCV bar（PaperDriver/LiveDriver
        无特征帧通道），ctx.has_feature 恒 False —— 引擎按 hold 静默空转而非报错，
        与回测行为不一致。在装备期显式拒绝，避免用户拿着空转的 paper 当验证结论。
        """
        factor_name = str(params.get("factor_name") or "").strip()
        factor_names = params.get("factor_names")
        if factor_name or factor_names:
            msg = (
                f"worker {worker_id} 配置了因子特征参数（factor_name/factor_names）。"
                "paper/testnet 实练不注入逐 bar 因子特征，策略将全程 hold 空转；"
                "特征类策略仅支持回测验证，请去掉该参数或改用回测"
            )
            raise ValueError(msg)

    @staticmethod
    @staticmethod
    def _require_perp_instrument_ids(worker_id: int, instrument_ids: list[str]) -> None:
        """实盘统一 ID 必须是 ``...-PERP.VENUE``：引擎 Swap 内核只认该身份后缀。

        OKX 原生 instId（``BTC-USDT-SWAP``）由 ``to_venue_symbol`` 在装配边界
        转换，不能直接当统一 ID，否则引擎会按现货币种解析失败。
        """
        from instrument_ids import InstrumentId

        bad = [value for value in instrument_ids if not InstrumentId(value).symbol.endswith("-PERP")]
        if bad:
            msg = f"worker {worker_id} 实盘仅接受永续统一 ID（如 BTCUSDT-PERP.OKX），收到非永续身份: {bad}"
            raise ValueError(msg)

    def _build_live_trade_sync(
        worker_id: int,
        api_key: str,
        api_secret: str,
        instrument_ids: list[str],
        *,
        venue: str = "BINANCE",
        passphrase: str | None = None,
    ) -> Any | None:
        """构造 live 成交落库同步器；统一身份与 raw 交易所代码分开保存。

        构造失败只记日志并返回 None（观测性组件，不阻断实盘启动）。
        """
        try:
            return LiveTradeSync(
                worker_id=worker_id,
                api_key=api_key,
                api_secret=api_secret,
                instrument_ids=instrument_ids,
                venue=venue,
                passphrase=passphrase,
            )
        except Exception as e:
            logger.warning(
                f"[StrategyManager] LiveTradeSync 构造失败，live 成交将不落库: worker_id={worker_id}, error={e}"
            )
            return None

    def _driver_live_thread_main(
        self,
        worker_id: int,
        driver: Any,
        journal_path: str,
        stop_event: threading.Event,
        trade_sync: Any | None = None,
        risk_enabled: bool = False,
    ) -> None:
        """实盘驱动线程监督入口（RL / 规则 / LLM LiveDriver 共用）。

        一轮 = _driver_live_thread_once（connect → resume/start → 1s 轮询 tick）。
        三层容错：
        - 轮内 connect 秒级快速重试（扛最常见的秒级网络抖动），全失败上抛；
        - 监督层捕获任意阶段的异常逃逸：先判定是否恢复守卫拒绝（走 auto-recover
          归档 fresh start，复用既有语义），否则退避后重跑整轮——Rust 侧 connect
          有同 Driver 实例重入保护、resume 对账幂等，重入安全；
        - 连续自愈失败达 _LIVE_SELFHEAL_STREAK_LIMIT 熔断，落 worker error 终态并
          清运行态，防止持久故障下的无限重启循环。成功进入 tick 循环即清零连败。

        线程只有两条退出路径：监督正常返回（用户停止）/ 熔断终态。
        trade_sync 非空时按窗口节流轮询交易所成交并落库，失败只记日志。
        risk_enabled 时按 DB 当日已实现盈亏回灌风控（每轮检查跨日清零）。
        execution_lock_enabled 开（P0-03，默认关）时按 10s 节拍争/续执行锁，
        失锁窗口内暂停 tick 与成交同步，防止两个 worker 对同账户同 symbol 重复下单。
        """
        # per-worker 日志通道：sink 挂载失败/线程早退时不卸载，错误日志仍能被前端看到
        start_worker_log_sink(worker_id)
        # 线程内日志统一 bind worker_id，经 log_utils 的 per-worker sink 分流到
        # logs/worker/worker_{id}.log + 内存环，供前端日志面板读取
        wlog = logger.bind(worker_id=worker_id)
        # 可变容器：once 成功进入 tick 循环时清零（熔断计数复位）
        streak = {"count": 0}
        while not stop_event.is_set():
            try:
                self._driver_live_thread_once(
                    worker_id, driver, journal_path, stop_event, trade_sync, risk_enabled, streak
                )
                return  # 正常退出：stop_event 置位让 tick 循环结束
            except Exception as e:
                # P-恢复：对账守卫拒绝（恢复守卫拒绝继续交易）走自动恢复——归档旧
                # journal 并以交易所为准 fresh start；守卫拒绝不计连败（它是账务
                # 一致性处置，不是连接故障）
                if resume_auto_recovery.try_auto_recover(
                    worker_id,
                    str(e),
                    trade_sync,
                    wlog,
                    archive_fn=self.archive_journal_files,
                    journal_path=str(journal_path),
                ):
                    streak["count"] = 0
                    wlog.warning(
                        f"[StrategyManager] 自动恢复归档完成，5s 后以交易所为事实源重启整轮: worker_id={worker_id}"
                    )
                    if stop_event.wait(_LIVE_SELFHEAL_RESTART_DELAY_S):
                        return
                    continue
                streak["count"] += 1
                try:
                    obs_metrics.inc_pump_exception(worker_id, "connect")
                    obs_metrics.inc_self_heal(worker_id)
                except Exception:
                    pass
                if streak["count"] >= _LIVE_SELFHEAL_STREAK_LIMIT:
                    wlog.error(
                        f"[StrategyManager] testnet 驱动线程自愈连续失败 {streak['count']} 轮，熔断停止重试: "
                        f"worker_id={worker_id}, last_error={e}\n{traceback.format_exc()}"
                    )
                    self._mark_rl_live_error(
                        worker_id, f"testnet 连接/恢复连续 {streak['count']} 轮自愈失败，已熔断: {e}"
                    )
                    # 线程已死，原地清掉运行态，避免残留条目让后续 stop/restart 摸到僵尸驱动
                    self._kernel_runs.pop(worker_id, None)
                    self._release_ownership(worker_id)
                    return
                delay = min(_LIVE_SELFHEAL_BACKOFF_S * 2 ** (streak["count"] - 1), _LIVE_SELFHEAL_BACKOFF_CAP_S)
                wlog.warning(
                    f"[StrategyManager] testnet 驱动线程异常退出，自愈重启 "
                    f"{streak['count']}/{_LIVE_SELFHEAL_STREAK_LIMIT}: worker_id={worker_id}, "
                    f"error={e}，{delay:.0f}s 后重试"
                )
                # wait 而非 sleep：停止请求可立即打断退避，直接结束监督循环
                if stop_event.wait(delay):
                    return

    def _driver_live_thread_once(
        self,
        worker_id: int,
        driver: Any,
        journal_path: str,
        stop_event: threading.Event,
        trade_sync: Any | None,
        risk_enabled: bool,
        streak: dict[str, int],
    ) -> None:
        """单轮驱动：connect（秒级快速重试）→ resume/start → setup → tick 循环。

        任何阶段异常一律上抛监督层（_driver_live_thread_main）决策自愈或熔断，
        本方法不再就地写终态——"一次连接失败即线程死亡"是本次修复前的生产行为，
        已由监督层取代。
        """
        wlog = logger.bind(worker_id=worker_id)
        journal = Path(journal_path)
        # connect 快速重试：启动期网络抖动常在秒级恢复，监督层 30s 起步的慢退避
        # 不适用于这个时间尺度；全失败再上抛，决策权交监督层
        last_err: Exception | None = None
        for attempt in range(1, _LIVE_CONNECT_ATTEMPTS + 1):
            if stop_event.is_set():
                return
            try:
                driver.connect()
                last_err = None
                break
            except Exception as e:
                last_err = e
                try:
                    obs_metrics.inc_pump_exception(worker_id, "connect")
                except Exception:
                    pass
                if attempt < _LIVE_CONNECT_ATTEMPTS:
                    delay = _LIVE_CONNECT_BACKOFF_S * 2 ** (attempt - 1)
                    wlog.warning(
                        f"[StrategyManager] testnet 连接失败（{attempt}/{_LIVE_CONNECT_ATTEMPTS}）: "
                        f"worker_id={worker_id}, error={e}，{delay:.0f}s 后重试"
                    )
                    if stop_event.wait(delay):
                        return
        if last_err is not None:
            wlog.error(
                f"[StrategyManager] testnet 连接连续 {_LIVE_CONNECT_ATTEMPTS} 次失败，上抛监督层: "
                f"worker_id={worker_id}, error={last_err}"
            )
            raise last_err

        if journal.is_file() and journal.stat().st_size > 0:
            # 崩溃恢复：重演 journal + 对账，报告仅记日志
            report = driver.resume(str(journal))
            wlog.info(f"[StrategyManager] testnet 崩溃恢复完成: worker_id={worker_id}, report={report}")
        else:
            driver.start(str(journal))

        wlog.info(f"[StrategyManager] testnet tick 循环启动: worker_id={worker_id}")
        # 成功进入 tick 循环 = 本轮自愈成功，清零监督层熔断连败计数
        streak["count"] = 0
        # 启动观测（P0-01/P0-02）：孤立成交与同步游标 gap 只告警不阻断，放线程
        # 起步处是因为两者都需要 DB/网络而 start 路径不承受 IO；history 表此前
        # 无写入方，本处为首个写入方（old/new 均为当前运行态 running）。
        if trade_sync is not None:
            try:
                orphan_ids = find_orphan_fill_client_ids(worker_id)
                if orphan_ids:
                    wlog.warning(
                        f"[StrategyManager] 孤立成交观测: worker_id={worker_id} "
                        f"{len(orphan_ids)} 个 client_order_id 无对应订单: {orphan_ids}"
                    )
                    with get_db_session() as db:
                        db.add(
                            WorkerStatusHistory(
                                worker_id=worker_id,
                                old_status="running",
                                new_status="running",
                                reason=f"orphan_fill: {len(orphan_ids)} 个成交无订单意图 {orphan_ids[:5]}",
                            )
                        )
                        db.commit()
            except Exception as e:
                wlog.warning(f"[StrategyManager] 孤立成交观测失败: worker_id={worker_id}, error={e}")
            try:
                gap_hours, gap_warned, gap_truncated = trade_sync.backfill_from_cursor()
                if gap_warned or gap_truncated:
                    suffix = "（已截断为最近 24h）" if gap_truncated else ""
                    wlog.warning(f"[StrategyManager] 同步游标落后 {gap_hours:.1f}h: worker_id={worker_id}{suffix}")
                    with get_db_session() as db:
                        db.add(
                            WorkerStatusHistory(
                                worker_id=worker_id,
                                old_status="running",
                                new_status="running",
                                reason=f"sync_gap: 游标落后 {gap_hours:.1f}h{suffix}",
                            )
                        )
                        db.commit()
            except Exception as e:
                wlog.warning(f"[StrategyManager] 同步游标回补检查失败: worker_id={worker_id}, error={e}")

        # P0-03 执行锁（灰度，默认关）：锁 = order_lease 行（symbol:account_id）；
        # trade_sync 为 None（无落库通道 → 无账户口径）时不参与锁。函数内 import
        # get_flag 与 crud 同口径（utils.config_manager 顶层拉 collector.db，防
        # worker.__init__ 循环链在部分入口被点爆）
        # P1-05：对账是发现账实漂移的唯一运行期手段，默认必须开；需要静默的
        # 部署通过 config_manager 显式关掉
        exec_lock_on = False
        periodic_recon_on = True
        funding_close_on = True
        if trade_sync is not None:
            from utils.config_manager import get_flag

            exec_lock_on = get_flag("worker.execution.execution_lock_enabled", False)
            # P1-02/P1-05 运行期周期对账（默认开）：与执行锁开关同部位读取，
            # 线程生命周期内只读一次
            if get_flag("worker.reconciliation.periodic_enabled", True):
                from worker.reconciliation import run_periodic_reconcile

                periodic_recon_on = True
            # P1-03 资金费/平仓专项对账（默认开）：并入周期对账 tick，
            # 二开关独立，只开专项不跑三资时也可工作
            if get_flag("worker.reconciliation.funding_close_enabled", True):
                from worker.reconciliation import run_funding_close_reconcile

                funding_close_on = True
        if exec_lock_on:
            # 「启动成功后 acquire」占位：失败不阻断，循环首拍再争（状态沿写 history）
            try:
                execution_lock.acquire(trade_sync.instrument_id, trade_sync.account_id, worker_id)
            except Exception as e:
                wlog.warning(f"[StrategyManager] 执行锁启动占位失败: worker_id={worker_id}, error={e}")
        lease_ok = not exec_lock_on
        lease_contended = False  # 争锁状态沿：进入时写一次 history，防逐 tick 刷屏
        last_lease_check = 0.0

        last_snapshot = float("-inf")
        last_trade_sync = 0.0
        # 周期对账起点锚在"现在"：resume 刚做过全量对账，首轮 tick 不必重复跑
        last_reconcile = time.monotonic()
        # P1-05 超窗告警：对账连续失败跨过 2 个窗口说明观测通道实质失效
        # （告警只在状态沿打一次，防逐 tick 刷屏）
        recon_fail_streak = 0
        recon_overwindow_alerted = False
        # 当日盈亏回灌：live 以 DB 当日已实现盈亏为准（重启不重置当日亏损额度）。
        # 注意 resume 恢复路径不装配风控（Rust 侧契约），此时绑定层方法 no-op
        pnl_feeder = RiskPnlFeeder(driver, daily_scoped=True) if risk_enabled else None
        if pnl_feeder is not None and trade_sync is not None:
            try:
                pnl_feeder.feed(trade_sync.daily_realized_pnl())
            except Exception as e:
                wlog.warning(f"[StrategyManager] live 当日盈亏首次回灌失败: worker_id={worker_id}, error={e}")
        # 风控拒单（Rust 侧 "risk rejected: {reason}"）是设计内行为（拒开仓放减仓），
        # live 1s/tick 会持续命中同一原因，按原因去重防刷屏；tick 恢复后清空再触发才重记
        last_risk_reject: str | None = None
        while not stop_event.is_set():
            # 执行锁检查/续期：与成交同步同节拍（10s < TTL 30s），acquire 幂等即续期；
            # DB 异常按失锁处理（安全侧暂停交易），恢复后自动续上
            if exec_lock_on and time.monotonic() - last_lease_check >= LIVE_TRADE_SYNC_INTERVAL_S:
                last_lease_check = time.monotonic()
                try:
                    lease_ok = execution_lock.acquire(trade_sync.instrument_id, trade_sync.account_id, worker_id)
                except Exception as e:
                    lease_ok = False
                    wlog.error(f"[StrategyManager] 执行锁检查异常（按失锁处理）: worker_id={worker_id}, error={e}")
                if lease_ok:
                    # 顺手清崩溃残留的过期锁行；换主不依赖 sweep，失败无所谓
                    try:
                        execution_lock.sweep_expired()
                    except Exception:
                        pass
                # 状态沿写 history：进入失锁记一次，恢复只在内存清沿（防逐 tick 刷屏）
                if not lease_ok and not lease_contended:
                    lease_contended = True
                    wlog.warning(
                        f"[StrategyManager] 执行锁被其它 worker 持有，暂停交易: worker_id={worker_id}, "
                        f"lease={trade_sync.instrument_id}"
                    )
                    try:
                        with get_db_session() as db:
                            db.add(
                                WorkerStatusHistory(
                                    worker_id=worker_id,
                                    old_status="running",
                                    new_status="running",
                                    reason=f"lease_contended: {trade_sync.instrument_id} 执行锁被其它 worker 持有",
                                )
                            )
                            db.commit()
                    except Exception as e:
                        wlog.warning(f"[StrategyManager] 争锁 history 写入失败: worker_id={worker_id}, error={e}")
                elif lease_ok:
                    lease_contended = False
            # 失锁窗口完全静默：不 tick（不下单）、不回灌风控、不落成交
            if not lease_ok:
                stop_event.wait(_LIVE_TICK_INTERVAL_S)
                continue
            # 跨日清零必须每轮做：昨日熔断若只在成交时解除，空仓账户会永远等不到
            if pnl_feeder is not None:
                try:
                    pnl_feeder.reset_if_new_day()
                except Exception as e:
                    wlog.warning(f"[StrategyManager] live 风控跨日清零失败: worker_id={worker_id}, error={e}")
            try:
                _tick_t0 = time.perf_counter()
                driver.tick()
                last_risk_reject = None
                # 成功 tick 心跳（P1 监控）：Prometheus 侧据「长期不涨」判 worker 卡死
                try:
                    obs_metrics.set_pump_success(worker_id, "live")
                except Exception:
                    pass
            except Exception as e:
                msg = str(e)
                if msg.startswith("risk rejected: "):
                    reason = msg.removeprefix("risk rejected: ")
                    if reason != last_risk_reject:
                        last_risk_reject = reason
                        wlog.warning(
                            f"[StrategyManager] 风控拒单(拒开仓放减仓): worker_id={worker_id}, reason={reason}"
                        )
                else:
                    last_risk_reject = None
                    wlog.error(f"[StrategyManager] testnet tick 异常: worker_id={worker_id}, error={e}")
            finally:
                # P2-01：live tick 节拍耗时（轮询延迟指标）；观测路径异常不影响交易循环
                try:
                    obs_metrics.observe_pump_round(worker_id, "live", _tick_t0)
                except Exception:
                    pass
                # 首页「交易引擎」行：最近 N 轮 tick 的均值/p95（与上面同一计时点）
                try:
                    runtime_health.record_engine_tick(time.perf_counter() - _tick_t0)
                except Exception:
                    pass
            # snapshot 推送按窗口节流，失败静默（观测性推送不反噬交易循环）
            now_s = time.monotonic()
            if now_s - last_snapshot >= _LIVE_SNAPSHOT_INTERVAL_S:
                last_snapshot = now_s
                try:
                    self._push_kernel_snapshot(worker_id, driver.snapshot())
                except Exception as e:
                    wlog.debug(f"[StrategyManager] live snapshot 推送失败: worker_id={worker_id}, error={e}")
            # live 成交落库轮询按窗口节流，失败只记日志（同 snapshot：观测性不反噬交易循环）
            if trade_sync is not None and now_s - last_trade_sync >= LIVE_TRADE_SYNC_INTERVAL_S:
                last_trade_sync = now_s
                # 影子账本是成交/仓位 worker 归属的唯一锚点（P0-03 多 worker 共享
                # 账户隔离）：sync_once 只落 fill_ids 命中的成交，sync_positions 以
                # positions 净额为权威。snapshot 失败时整体跳过本轮且不推进任何
                # 游标——宁可漏记一轮，也不把共享账户里别人的成交/仓位记到本 worker
                try:
                    local_snap = driver.snapshot()
                except Exception as e:
                    local_snap = None
                    wlog.warning(
                        f"[StrategyManager] live 影子账本快照失败，本轮跳过成交/仓位同步: "
                        f"worker_id={worker_id}, error={e}"
                    )
                if local_snap is not None:
                    try:
                        inserted = trade_sync.sync_once(local_fill_ids=set(local_snap.get("fill_ids") or []))
                    except Exception as e:
                        inserted = 0
                        # P2-01：同步失败计数（指标直方图挂了也不影响交易循环）
                        try:
                            obs_metrics.inc_sync_failure(worker_id, "live")
                        except Exception:
                            pass
                        wlog.warning(f"[StrategyManager] live 成交落库轮询失败: worker_id={worker_id}, error={e}")
                    # 有新成交才查当日汇总：回灌是风控额度更新，不能靠旧值漂移
                    if inserted and pnl_feeder is not None:
                        try:
                            pnl_feeder.feed(trade_sync.daily_realized_pnl())
                        except Exception as e:
                            wlog.warning(f"[StrategyManager] live 当日盈亏回灌失败: worker_id={worker_id}, error={e}")
                    # live 持仓对账落库：影子账本净额为权威源（账户级 fetch_positions
                    # 降级为富化），幻影持仓与跨 worker 脏仓位就此根治。失败只记日志
                    # （观测性不反噬交易循环）
                    try:
                        trade_sync.sync_positions(local_positions=dict(local_snap.get("positions") or {}))
                    except Exception as e:
                        wlog.warning(f"[StrategyManager] live 持仓对账失败: worker_id={worker_id}, error={e}")
            # 运行期周期对账（P1-02/P1-05，默认开）：本地影子账 vs 交易所三资，结果与
            # resume 对账落同一套报告文件并写入 worker_logs。fill 快照是覆盖型
            # 窗口，venue ⊇ local 永不产生 extra_fills 误报。失败只记日志
            # （观测性不反噬交易循环，同 trade_sync 口径）
            if periodic_recon_on and now_s - last_reconcile >= _LIVE_RECONCILE_INTERVAL_S:
                last_reconcile = now_s
                try:
                    for item in run_periodic_reconcile(
                        worker_id, driver, trade_sync.adapter, trade_sync.instrument_id, journal.parent
                    ):
                        if not item["ok"]:
                            wlog.warning(
                                f"[StrategyManager] 周期对账发现账实不符: worker_id={worker_id}, "
                                f"file={item['file']}, counts={item['counts']}"
                            )
                    recon_fail_streak = 0
                    recon_overwindow_alerted = False
                except Exception as e:
                    recon_fail_streak += 1
                    wlog.warning(f"[StrategyManager] 周期对账失败: worker_id={worker_id}, error={e}")
                # 连续失败跨 2 个窗口（每次失败都在窗口边界记账）→ 观测通道
                # 失效，升级告警（状态沿只打一次）
                if recon_fail_streak >= 2 and not recon_overwindow_alerted:
                    recon_overwindow_alerted = True
                    wlog.error(
                        f"[StrategyManager] 周期对账连续 {recon_fail_streak} 个窗口失败，账实漂移无法观测，请人工介入: "
                        f"worker_id={worker_id}"
                    )
            # 资金费/平仓专项对账（P1-03，默认关）：与周期对账同节奏，先后
            # 独立 try——专项挂了不拖累三资对账结果
            if funding_close_on and now_s - last_reconcile >= _LIVE_RECONCILE_INTERVAL_S:
                try:
                    since_ms = int((time.time() - _FUNDING_WINDOW_S) * 1000)
                    for item in run_funding_close_reconcile(
                        worker_id, driver, trade_sync.adapter, trade_sync.instrument_id, since_ms
                    ):
                        if not item["ok"]:
                            wlog.warning(
                                f"[StrategyManager] 专项对账发现异常: worker_id={worker_id}, "
                                f"kind={item.get('kind')}, counts={item.get('counts')}"
                            )
                except Exception as e:
                    wlog.warning(f"[StrategyManager] 专项对账失败: worker_id={worker_id}, error={e}")
            # wait 而非 sleep：stop 可即时唤醒
            stop_event.wait(_LIVE_TICK_INTERVAL_S)

        wlog.info(f"[StrategyManager] testnet tick 循环退出: worker_id={worker_id}")

        # 正常退出（stop_strategy 的 join 等待期间到达）让出执行锁；kill -9 到不了
        # 这里，残留锁靠 TTL 过期换主自愈。release 幂等且非持锁方无副作用
        if exec_lock_on and trade_sync is not None:
            try:
                execution_lock.release(trade_sync.instrument_id, trade_sync.account_id, worker_id)
                wlog.info(f"[StrategyManager] 执行锁已释放: worker_id={worker_id}")
            except Exception as e:
                wlog.warning(f"[StrategyManager] 执行锁释放失败（等 TTL 自愈）: worker_id={worker_id}, error={e}")

    def start_rl_paper(
        self,
        worker_id: int,
        params: dict[str, Any],
        timeframe: str,
        instrument_ids: list[str],
        exchange: str,
        instrument_class: str,
    ) -> dict[str, Any]:
        """装配 RL paper 模拟盘 PaperDriver 并启动逐 bar 驱动线程。

        与 start_rl_live 同闸门（仅 binance 永续），差异：
        - 无需凭证：撮合走 PaperSink 内置盘口种子，不连真实账户
        - 行情走 testnet 公共 REST 轮询（收市 K 线），而非 WS 实时推送

        Args:
            worker_id: Worker ID（用于运行态缓存与日志）
            params: 策略参数，需含 `model_path`；可选 `spec_version` / `initial_capital`
            timeframe: K 线周期（决定轮询节拍与 REST interval 参数）
            instrument_ids: 统一标的 ID 列表，RL host 只挂第一个
            exchange: 交易所标识（v1 仅 binance）
            instrument_class: 合约类别（v1 仅 swap）

        Returns:
            运行态 dict：{driver, stop_event, thread}（paper 无 journal，不做崩溃恢复）
        """
        from axon_quant import worker as axon_worker

        if exchange.lower() != "binance":
            msg = f"worker {worker_id} RL paper 暂只支持 binance，当前配置: {exchange}"
            raise ValueError(msg)
        if str(instrument_class).lower() != "swap":
            msg = (
                f"worker {worker_id} RL paper v1 仅支持永续合约（swap），"
                f"当前 instrument_class={instrument_class}，spot 暂不支持"
            )
            raise ValueError(msg)
        if timeframe not in _PAPER_INTERVAL_SECONDS:
            msg = f"worker {worker_id} RL paper 不支持时间周期 {timeframe}，支持: {sorted(_PAPER_INTERVAL_SECONDS)}"
            raise ValueError(msg)

        spec = self._load_rl_spec(worker_id, params)
        first_instrument_id = instrument_ids[0]
        raw_symbols = [to_raw_symbol(value) for value in instrument_ids]

        # 决策流记录使用完整身份；raw symbol 只用于交易所行情边界。
        predict = wrap_rl_predict(
            spec["predict"],
            path=worker_replay_path(worker_id),
            model_id=spec["model_id"],
            instrument_id=first_instrument_id,
        )

        driver = axon_worker.PaperDriver(
            instrument_ids,
            initial_cash=float(params.get("initial_capital", 100_000.0)),
            # 费率与训练环境同源：取训练产物 meta 记录的成本（缺字段回落常量）
            fee_rate=spec["fee_rate"],
            interval=timeframe,
            raw_symbols=raw_symbols,
        )
        driver.add_rl_strategy(
            predict,
            spec["model_id"],
            spec["spec_version"],
            spec["window_size"],
            spec["features"],
            spec["action_space"],
            first_instrument_id,
            stats=spec["stats"],
        )
        # B3：pre-trade 风控装配（opt-in，未配置行为不变）
        risk_enabled = apply_risk_config(driver, params, worker_id, float(params.get("initial_capital", 100_000.0)))

        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._paper_thread_main,
            args=(
                worker_id,
                driver,
                timeframe,
                raw_symbols,
                # 首轮拉取条数：补满 RL 观测窗口再留 2 根余量，由通用泵原样使用
                spec["window_size"] + 2,
                stop_event,
                risk_enabled,
            ),
            kwargs={"instrument_ids": instrument_ids},
            daemon=True,
            name=f"rl-paper-{worker_id}",
        )
        thread.start()
        paper = {"driver": driver, "stop_event": stop_event, "thread": thread}
        self._kernel_runs[worker_id] = paper

        logger.info(
            "[StrategyManager] RL PaperDriver 已装配: "
            f"worker_id={worker_id}, instrument_ids={instrument_ids}, interval={timeframe}"
        )
        return paper

    def _paper_thread_main(
        self,
        worker_id: int,
        driver: Any,
        timeframe: str,
        raw_symbols: list[str],
        first_limit: int,
        stop_event: threading.Event,
        risk_enabled: bool = False,
        replay_tick_interval_s: float | None = None,
        gateway_tick_interval_s: float | None = None,
        gateway_enabled: bool = False,
        startup_result: dict[str, str] | None = None,
        instrument_ids: list[str] | None = None,
        venue: str = "BINANCE",
    ) -> None:
        """paper 行情泵驱动线程（RL/规则/LLM driver 共用）：start → 睡到收市点 → 拉收市 K 线喂 driver。

        与 live 驱动线程一样线程内自兜底：启动失败降级 worker error，
        单轮拉取/喂单异常只记日志继续。停机的 driver.shutdown 由 stop_strategy
        统一做（线程退出后才能安全 shutdown）。

        Args:
            first_limit: 首轮拉取的 K 线条数（调用方按需决定，如 RL 传观测窗口+2）；
                之后固定拉最近 2 根防窗口重叠
            risk_enabled: 是否已装配 pre-trade 风控（决定是否启用当日盈亏回灌）
        """
        # per-worker 日志通道：sink 挂载失败/线程早退时不卸载，错误日志仍能被前端看到
        start_worker_log_sink(worker_id)
        # 线程内日志统一 bind worker_id，经 log_utils 的 per-worker sink 分流到
        # logs/worker/worker_{id}.log + 内存环，供前端日志面板读取
        wlog = logger.bind(worker_id=worker_id)
        step_s = _PAPER_INTERVAL_SECONDS.get(timeframe, 60)
        try:
            # 公共 WS 连接可能等待数十秒，必须放在驱动线程，不能阻塞 FastAPI 事件循环。
            if gateway_enabled:
                driver.connect()
            driver.start()
        except Exception as e:
            wlog.error(
                f"[StrategyManager] paper 泵启动失败: worker_id={worker_id}, error={e}\n{traceback.format_exc()}"
            )
            if startup_result is not None:
                startup_result.update(status="failed", error=f"paper 泵启动失败: {e}")
            else:
                # RL paper 等旧调用没有同步启动等待，仍由线程内收口。
                self._mark_rl_live_error(worker_id, f"paper 泵启动失败: {e}")
            try:
                driver.shutdown()
            except Exception:
                pass
            return

        if startup_result is not None:
            startup_result["status"] = "started"
        wlog.info(f"[StrategyManager] paper 泵循环启动: worker_id={worker_id}, interval={timeframe}")
        limit = first_limit
        seen_open_ms: dict[str, int] = {}
        # 当日盈亏回灌：paper 账纯内存，用权益差值（含盯市）换算当日盈亏
        pnl_feeder = RiskPnlFeeder(driver, daily_scoped=False) if risk_enabled else None
        # 风控拒单（Rust 侧 "risk rejected: {reason}"）是设计内行为（拒开仓放减仓），
        # 按原因去重防逐 bar 刷屏；泵轮恢复后清空再触发才重记（同 live 泵）
        last_risk_reject: str | None = None
        # 成交落库：内核 fill 只存 Rust 内存，泵轮后增量拉取落库（失败只记日志）。
        # 构造失败降级 None：paper 泵继续跑（演练循环不受落库通道故障拖累），
        # sync_once 调用处对 None 短路——修前这里构造抛异常会连带线程死亡
        try:
            if not instrument_ids:
                raise ValueError("缺少 instrument_ids，无法映射 paper 成交身份")
            trade_sync: PaperTradeSync | None = PaperTradeSync(worker_id, instrument_ids)
        except Exception as e:
            trade_sync = None
            wlog.error(
                f"[StrategyManager] PaperTradeSync 构造失败，paper 成交将不落库: worker_id={worker_id}, error={e}"
            )
        while not stop_event.is_set():
            _round_t0 = time.perf_counter()
            try:
                self._paper_pump_round(
                    worker_id,
                    driver,
                    raw_symbols,
                    instrument_ids or [],
                    timeframe,
                    seen_open_ms,
                    limit,
                    pnl_feeder,
                    wlog,
                    venue=venue,
                )
                limit = 2
                last_risk_reject = None
                # 成功泵轮心跳（P1 监控）：Prometheus 侧据「长期不涨」判 worker 卡死
                try:
                    obs_metrics.set_pump_success(worker_id, "paper")
                except Exception:
                    pass
            except Exception as e:
                msg = str(e)
                if msg.startswith("risk rejected: "):
                    reason = msg.removeprefix("risk rejected: ")
                    if reason != last_risk_reject:
                        last_risk_reject = reason
                        wlog.warning(
                            f"[StrategyManager] 风控拒单(拒开仓放减仓): worker_id={worker_id}, reason={reason}"
                        )
                else:
                    last_risk_reject = None
                    wlog.error(f"[StrategyManager] paper 泵拉取/喂单异常: worker_id={worker_id}, error={e}")
                    # P1-03 漏 bar 补拉：失败轮之后直接回 limit=2 会漏掉中断期间
                    # 收市的 bar。改用固定回看窗口，seen_open_ms 去重保证窗口内
                    # 已喂过的 bar 不重喂。
                    # ponytail: 固定窗口而非按时间差精确算根数——testnet 单轮
                    # REST 拉取便宜，50 根对 1m 约覆盖 50 分钟、15m 覆盖 12h，
                    # paper 演练场景足够；若泵中断超窗再靠启动时 first_limit
                    # 重置观测窗口，不在热循环里做精确补齐。
                    limit = PAPER_CATCHUP_LIMIT
                    wlog.warning(
                        f"[StrategyManager] paper 泵下轮回看补拉 {PAPER_CATCHUP_LIMIT} 根: worker_id={worker_id}"
                    )
            finally:
                # P2-01：paper 泵轮耗时（轮询延迟指标）；观测路径异常不影响交易循环
                try:
                    obs_metrics.observe_pump_round(worker_id, "paper", _round_t0)
                except Exception:
                    pass
                # 首页「交易引擎」行同源读数（paper 拉取/喂单轮）
                try:
                    runtime_health.record_engine_tick(time.perf_counter() - _round_t0)
                except Exception:
                    pass
            try:
                if trade_sync is not None:
                    trade_sync.sync_once(driver)
            except Exception as e:
                # P2-01：同步失败计数（指标挂了也不影响交易循环）
                try:
                    obs_metrics.inc_sync_failure(worker_id, "paper")
                except Exception:
                    pass
                wlog.warning(f"[StrategyManager] paper 成交落库失败: worker_id={worker_id}, error={e}")
            live_tick_interval_s = (
                gateway_tick_interval_s if gateway_tick_interval_s is not None else replay_tick_interval_s
            )
            if live_tick_interval_s is None:
                # wait 而非 sleep：stop 可即时唤醒；+0.5s 缓冲等交易所端收市 K 线就绪
                stop_event.wait(step_s - (time.time() % step_s) + 0.5)
            else:
                # 实时 gateway 推进 WS 消息/簿，回放推进 JSONL 行。等待下一根 K 线
                # 期间高频 tick；REST 拉取、成交落库和 snapshot 保持原收市节拍。
                now = time.time()
                next_bar_at = now + step_s - (now % step_s) + 0.5
                while not stop_event.is_set() and time.time() < next_bar_at:
                    try:
                        driver.tick()
                    except Exception as e:
                        wlog.warning(f"[StrategyManager] paper 行情 tick 失败: worker_id={worker_id}, error={e}")
                    stop_event.wait(live_tick_interval_s)

        wlog.info(f"[StrategyManager] paper 泵循环退出: worker_id={worker_id}")

    def _paper_pump_round(
        self,
        worker_id: int,
        driver: Any,
        raw_symbols: list[str],
        instrument_ids: list[str],
        timeframe: str,
        seen_open_ms: dict[str, int],
        limit: int,
        pnl_feeder: RiskPnlFeeder | None = None,
        wlog: Any | None = None,
        venue: str = "BINANCE",
    ) -> None:
        """拉一轮收市 K 线并注入 driver，全部喂完后 tick 一次。

        已收市判定用 open_ms + step_ms <= now（不信任交易所 closeTime 的 -1ms
        惯例）；按开市时间去重，REST 窗口重叠时不会重复喂同一根 bar。
        抽成独立方法：线程循环只负责节拍，这份核心逻辑可在测试中同步直调。

        Args:
            pnl_feeder: 非空时用权益快照回灌当日盈亏（B3 风控，跨日清零由其内部处理）
            wlog: 泵线程绑定的 worker 日志句柄；测试同步直调时可缺省，回退全局 logger
        """
        log = wlog or logger
        step_ms = _PAPER_INTERVAL_SECONDS[timeframe] * 1000
        now_ms = int(time.time() * 1000)
        if len(raw_symbols) != len(instrument_ids):
            raise ValueError("raw_symbols 与 instrument_ids 数量不一致，无法映射 paper 行情")
        for api_symbol, instrument_id in zip(raw_symbols, instrument_ids, strict=True):
            for row in self._paper_fetch_klines(api_symbol, timeframe, limit, venue=venue):
                kline = as_kline(row)  # monkeypatch 注入的原始行与 client 输出统一转 typed
                open_ms = kline["open_time"]
                if open_ms + step_ms > now_ms:
                    continue  # 未收市的最新 K 线不喂（决策只用收盘确认价）
                if open_ms <= seen_open_ms.get(api_symbol, 0):
                    continue
                seen_open_ms[api_symbol] = open_ms
                # feed_bar 吃开市时刻纳秒，事件时间戳由引擎按 interval 推成收市时刻
                driver.feed_bar(
                    instrument_id,
                    open_ms * 1_000_000,
                    kline["open"],
                    kline["high"],
                    kline["low"],
                    kline["close"],
                    kline["volume"],
                )
        driver.tick()
        # 泵轮末尾只取一次快照：当日盈亏回灌与前端推送共用
        try:
            snap = driver.snapshot()
        except Exception as e:
            log.debug(f"[StrategyManager] paper snapshot 获取失败: worker_id={worker_id}, error={e}")
            return
        if pnl_feeder is not None:
            try:
                pnl_feeder.feed(float(snap.get("equity") or 0.0))
            except Exception as e:
                # 回灌失败只降级告警：风控额度暂时失真，但不能停掉行情泵
                log.warning(f"[StrategyManager] paper 当日盈亏回灌失败: worker_id={worker_id}, error={e}")
        # 观测性推送，失败不打断行情泵
        try:
            self._push_kernel_snapshot(worker_id, snap)
        except Exception as e:
            log.debug(f"[StrategyManager] paper snapshot 推送失败: worker_id={worker_id}, error={e}")

    def _paper_fetch_klines(
        self, api_symbol: str, timeframe: str, limit: int, venue: str = "BINANCE"
    ) -> list[PaperKline]:
        """拉公共收市 K 线，委托 pump_client typed 实现（BINANCE / OKX）。

        保留方法作为测试挂点：services 测试 monkeypatch 本方法注入平台
        原始行，泵轮消费端用 as_kline 统一转换，两种注入形态均兼容。
        """
        return fetch_paper_klines(api_symbol, timeframe, limit, venue=venue)

    @staticmethod
    def _push_kernel_snapshot(worker_id: int, snap: Any) -> None:
        """把 driver.snapshot() 转成 kernel.snapshot 事件推到前端 WS 通道。

        形状 {"event": "kernel.snapshot", worker_id, equity, positions}；主 loop
        未就绪时 broadcast_threadsafe 静默丢弃，这里只做形状转换。
        """
        if not isinstance(snap, dict):
            return
        from .state import connection_manager

        connection_manager.broadcast_threadsafe(
            {
                "event": "kernel.snapshot",
                "schema_version": EVENTS_SCHEMA_VERSION,
                "worker_id": worker_id,
                "equity": snap.get("equity"),
                "positions": snap.get("positions"),
            }
        )

    def _mark_rl_live_error(self, worker_id: int, message: str) -> None:
        """把驱动循环（RL live/paper、规则/LLM live、paper 泵）运行失败落到 registry + DB 的 error 状态。

        线程内的失败没有启动调用方兜底，必须自带上报；DB 写失败不影响降级结果。
        """
        from .state import strategy_registry

        strategy_registry.update_status(worker_id, "error", error_message=message)
        # 驱动循环的失败可能发生在 sink 挂载之外（如 RL 推理循环），同样手动双写
        append_worker_error_log(worker_id, f"运行失败: {message}")
        # 第三层：worker_state_manager 缓存 + WS 广播 + DB 持久化（transition 是 async，
        # 泵线程没有运行中的事件循环，用 asyncio.run 短暂桥接；transition 返回 bool、
        # 失败不抛异常。此层失败仅记日志，不影响上面两层落账）
        try:
            transitioned = asyncio.run(worker_state_manager.transition(worker_id, "error", error_message=message))
            if not transitioned:
                logger.warning(
                    f"[StrategyManager] 第三层状态转换未生效（非法转换或 worker 不存在）: "
                    f"worker_id={worker_id}, error={message}"
                )
        except Exception as e:
            logger.error(f"[StrategyManager] 第三层状态同步失败: worker_id={worker_id}, error={e}")
        self._persist_worker_error_db(worker_id, message)

    async def _mark_stop_timeout_error(self, worker_id: int, message: str) -> None:
        """停止超时的 async 收口：调用方已在事件循环，必须直接 await 状态机。"""
        from .state import strategy_registry

        strategy_registry.update_status(worker_id, "error", error_message=message)
        append_worker_error_log(worker_id, f"运行失败: {message}")
        try:
            await worker_state_manager.transition(worker_id, "error", error_message=message)
        except Exception as e:
            logger.error(f"[StrategyManager] 停止超时状态同步失败: worker_id={worker_id}, error={e}")
        self._persist_worker_error_db(worker_id, message)

    @staticmethod
    def _persist_worker_error_db(worker_id: int, message: str) -> None:
        try:
            with get_db_session() as db:
                crud.update_worker_status(db, worker_id, "error")
                db.commit()
        except Exception as e:
            logger.error(f"[StrategyManager] RL 循环错误状态落库失败: worker_id={worker_id}, error={e}")

    def _rl_live_journal_path(self, worker_id: int) -> str:
        """RL 实盘 journal 文件路径：backend/data/rl_live/worker_{id}.jsonl。

        journal 驱动 resume 对账，进程重启后据此恢复持仓与资金状态。
        """
        data_dir = os.environ.get("QUANTCELL_DATA_DIR")
        base = Path(data_dir) if data_dir else Path(__file__).resolve().parent.parent / "data"
        rl_live_dir = base / "rl_live"
        rl_live_dir.mkdir(parents=True, exist_ok=True)
        return str(rl_live_dir / f"worker_{worker_id}.jsonl")

    def _live_journal_path(self, worker_id: int) -> str:
        """规则/LLM 实盘 journal 文件路径：backend/data/live/worker_{id}.jsonl。

        与 RL 的 data/rl_live/ 分目录：存量 RL journal 的 resume 指纹不因本路径引入变化。
        """
        data_dir = os.environ.get("QUANTCELL_DATA_DIR")
        base = Path(data_dir) if data_dir else Path(__file__).resolve().parent.parent / "data"
        live_dir = base / "live"
        live_dir.mkdir(parents=True, exist_ok=True)
        return str(live_dir / f"worker_{worker_id}.jsonl")

    def archive_journal_files(self, worker_id: int) -> list[dict]:
        """把已停止 worker 的 journal（及对账报告）归档到来源目录的 archive/ 子目录。

        归档 = 移走 journal，下次启动即 fresh start 重新锚定基准权益（resume 守卫
        不再对旧 journal 对账）。命名 worker_{id}.{ts}.jsonl / worker_{id}.reconcile.{ts}.json，
        同名冲突追加 _1 递增，永不覆盖历史归档。
        部分移动失败时直接抛 RuntimeError：已成功的文件保留在 archive/ 不回滚
        （文件级操作无事务，回滚反而制造半旧不新的中间态）。
        """
        timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        # reconcile 报告当前无自动写盘方（Rust worker.reconcile 只返回 dict 不落盘），
        # 这里"存在即收"是防御性收集，未来落盘方出现后无需改动本方法
        candidates: list[Path] = []
        # 两个路径 helper 的既有契约返回 str（多处调用方按字符串使用），
        # 这里需要 Path 语义（stem/with_name），故就地包装
        for base in (Path(self._live_journal_path(worker_id)), Path(self._rl_live_journal_path(worker_id))):
            candidates.append(base)
            candidates.append(base.with_name(f"{base.stem}.reconcile.json"))
        existing = [p for p in candidates if p.is_file()]
        if not existing:
            raise ValueError(f"worker {worker_id} 无可归档的 journal 文件")

        moved: list[dict] = []
        for src in existing:
            archive_dir = src.parent / "archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            dest = self._unique_archive_path(archive_dir, src.name, timestamp)
            os.replace(src, dest)
            logger.info(f"归档 journal: {src} -> {dest}")
            moved.append({"from": str(src), "to": str(dest)})
        return moved

    @staticmethod
    def _unique_archive_path(archive_dir: Path, filename: str, timestamp: str) -> Path:
        """归档目标重名时追加 _1/_2 递增，保证不覆盖任何历史归档文件。"""
        stem = Path(filename).stem  # worker_7 / worker_7.reconcile
        suffix = Path(filename).suffix  # .jsonl / .json
        candidate = archive_dir / f"{stem}.{timestamp}{suffix}"
        index = 1
        while candidate.exists():
            candidate = archive_dir / f"{stem}.{timestamp}_{index}{suffix}"
            index += 1
        return candidate

    def is_stop_settled(self, worker_id: int) -> bool:
        """restart 门禁：stop 已结束、无残留 run，且生命周期锁已释放。"""
        with self._locks_guard:
            if worker_id in self._stopping_workers:
                return False
            lock = self._start_locks.get(worker_id)
        if lock is not None and lock.locked():
            return False
        return worker_id not in self._kernel_runs

    async def stop_strategy(self, worker_id: int) -> bool:
        """停止策略

        Args:
            worker_id: Worker ID

        Returns:
            是否停止成功
        """
        from .state import strategy_registry

        runtime = strategy_registry.get(worker_id)

        # 等启动的完整错误/running 收口结束；获取过程可取消，不会泄漏锁。
        lock = await self._acquire_lifecycle_lock(worker_id, wait=True)
        with self._locks_guard:
            self._stopping_workers.add(worker_id)
        try:
            allowed, _new_owner = self.begin_stop_ownership(worker_id)
            if not allowed:
                raise WorkerOperationException("停止", worker_id, "Worker 正由另一个后端进程运行，请在 Owner 进程停止")
            # stopped 幂等判断必须在锁内：启动装配期间 registry 可能仍是 stopped，
            # 在锁外提前返回会让 stop 成功而启动继续。
            if (
                runtime is not None
                and runtime.status == "stopped"
                and worker_id not in self._kernel_runs
                and worker_id not in self._starting_workers
            ):
                logger.info(f"[StrategyManager] Worker {worker_id} 已经处于 stopped 状态")
                return True

            if runtime is None:
                state = await worker_state_manager.get_state(worker_id)
                if state is None and worker_id not in self._kernel_runs:
                    raise WorkerNotFoundException(worker_id)

            await worker_state_manager.transition(worker_id, "stopping")

            # driver 运行态：固定本次 run 身份。锁持有到 shutdown 和最终状态写完，
            # 期间任何新 start 都被拒绝，旧 stop 不可能碰到下一代 run。
            run = self._kernel_runs.get(worker_id)
            if run is not None:
                run["stop_requested"] = True
                run["stop_event"].set()
                # 同步 join/shutdown 不可被协程取消打断；API 链路本就在工作线程的
                # 独立 event loop 中执行。若改用 to_thread，取消可能提前释放锁，
                # 让新 start 与仍在运行的旧 shutdown 重叠。
                run["thread"].join(timeout=_DRIVER_STOP_JOIN_TIMEOUT_S)
                if run["thread"].is_alive():
                    logger.error(
                        f"[StrategyManager] driver 线程未能在 {_DRIVER_STOP_JOIN_TIMEOUT_S:.0f}s 内停止，"
                        f"拒绝收口 driver，状态落 error: worker_id={worker_id}"
                    )
                    message = (
                        f"停止超时：driver 线程未能在 {_DRIVER_STOP_JOIN_TIMEOUT_S:.0f}s 内退出，已拒绝收口 driver"
                    )
                    await self._mark_stop_timeout_error(worker_id, message)
                    return False
                if self._kernel_runs.get(worker_id) is run:
                    self._kernel_runs.pop(worker_id, None)
                try:
                    run["driver"].shutdown()
                except Exception as e:
                    logger.error(f"[StrategyManager] driver 关闭失败: worker_id={worker_id}, error={e}")

            self._rl_kernels.pop(worker_id, None)
            if runtime is not None:
                runtime.stopped_at = datetime.now(UTC).isoformat()
                strategy_registry.update_status(worker_id, "stopped")
            try:
                with get_db_session() as db:
                    crud.update_worker_status(db, worker_id, "stopped")
                    db.commit()
            except Exception as e:
                logger.error(f"[StrategyManager] 更新数据库状态失败: worker_id={worker_id}, error={e}")
            await worker_state_manager.transition(worker_id, "stopped")

            logger.bind(worker_id=worker_id).info(f"[StrategyManager] 策略已停止: worker_id={worker_id}")
            stop_worker_log_sink(worker_id)
            return True
        finally:
            with self._locks_guard:
                self._stopping_workers.discard(worker_id)
            # 超时/异常但运行条目仍在时保留所有权，防止其他进程启动第二个 Driver。
            if worker_id not in self._kernel_runs:
                self._release_ownership(worker_id)
            lock.release()

    async def delete_strategy(self, worker_id: int) -> bool:
        """删除策略

        Args:
            worker_id: Worker ID

        Returns:
            是否删除成功
        """
        from .state import strategy_registry

        runtime = strategy_registry.get(worker_id)
        if runtime is None:
            raise WorkerNotFoundException(worker_id)

        if runtime.is_running:
            await self.stop_strategy(worker_id)

        strategy_registry.unregister(worker_id)
        # stop 路径已卸则幂等静默；stopped 状态直达删除（不经 stop）时兜底清理
        stop_worker_log_sink(worker_id)
        await worker_state_manager.remove_worker(worker_id)

        try:
            with get_db_session() as db:
                crud.delete_worker(db, worker_id)
                db.commit()
        except Exception as e:
            logger.error(f"[StrategyManager] 删除策略失败: worker_id={worker_id}, error={e}")
            return False

        logger.info(f"[StrategyManager] 策略已删除: worker_id={worker_id}")
        return True

    def get_strategy_state(self, worker_id: int) -> dict[str, Any] | None:
        """获取策略运行时状态"""
        from .state import strategy_registry

        runtime = strategy_registry.get(worker_id)
        if runtime is None:
            return None
        return runtime.to_dict()

    def list_strategies(self) -> list[dict[str, Any]]:
        """列出所有策略摘要"""
        from .state import strategy_registry

        return [rt.to_dict() for rt in strategy_registry.list_all()]

    def get_system_state(self) -> dict[str, Any]:
        """获取系统整体状态"""
        from .state import strategy_registry

        strategies = strategy_registry.list_all()
        running_count = sum(1 for s in strategies if s.is_running)
        error_count = sum(1 for s in strategies if s.status == "error")

        return {
            "total_strategies": len(strategies),
            "running_strategies": running_count,
            "error_strategies": error_count,
        }

    def get_summary(self) -> dict[str, Any]:
        """获取系统摘要（用于日志和状态展示）"""
        from .state import strategy_registry

        strategies = strategy_registry.list_all()
        running_count = sum(1 for s in strategies if s.is_running)
        error_count = sum(1 for s in strategies if s.status == "error")

        return {
            "total_workers": len(strategies),
            "running_workers": running_count,
            "error_workers": error_count,
            "status_breakdown": {
                "running": running_count,
                "error": error_count,
                "stopped": len(strategies) - running_count - error_count,
            },
        }

    def engine_status(self) -> dict[str, Any]:
        """获取引擎状态概览（兼容 TradingEngine API）"""
        from .state import strategy_registry

        strategies = strategy_registry.list_all()
        running = [s for s in strategies if s.status == "running"]
        # mode 按运行中策略的实际 trading_mode 推导（此前恒报 paper 是假数据）；
        # 无运行中策略时为 None，多种 mode 并存时报 mixed
        modes = {s.mode for s in running}
        if not modes:
            mode: str | None = None
        elif len(modes) == 1:
            mode = modes.pop()
        else:
            mode = "mixed"
        return {
            "exchange": "binance",
            "mode": mode,
            # B3 起 pre-trade 风控已接线到 paper/live 驱动（axon-risk 引擎），
            # 是否对某个 worker 生效由 params.risk / worker_risk_control 决定（opt-in）
            "risk_available": True,
            "total_strategies": len(strategies),
            "running_strategies": len(running),
        }

    def get_running_driver(self, worker_id: int) -> Any | None:
        """返回 worker 当前运行的 driver（paper/live 泵）——人工风控实时推送目标；未运行返回 None。

        stop 各路径已 pop _kernel_runs 并对 driver shutdown，无需在此额外处理。
        """
        run = self._kernel_runs.get(worker_id)
        return run.get("driver") if run else None

    def get_strategy_status(self, strategy_id: str) -> dict[str, Any] | None:
        """获取策略状态（兼容 TradingEngine API，支持 string ID）"""
        from .state import strategy_registry

        # 支持 string 和 int 类型的 strategy_id
        try:
            worker_id = int(strategy_id)
        except ValueError:
            worker_id = strategy_id

        runtime = strategy_registry.get(worker_id)
        if runtime is None:
            # 尝试按名称查找
            for rt in strategy_registry.list_all():
                if rt.name == strategy_id or str(rt.worker_id) == strategy_id:
                    return rt.to_dict()
            return None
        return runtime.to_dict()

    def register_strategy(
        self,
        strategy: Any,
        instrument_ids: list[str],
        strategy_name: str = "",
        params: dict[str, Any] | None = None,
        mode: str = "paper",
    ) -> str:
        """注册策略（内存级别，无持久化，兼容 TradingEngine API）"""
        from .state import StrategyRuntime, strategy_registry

        # 生成临时 worker_id：uuid4 代替 hash()——Python 对对象 id 的哈希
        # 随机化使 hash() 跨进程不可复现，uuid12 位数撞库概率可忽略
        temp_id = int(uuid.uuid4().hex[:12], 16)
        runtime = StrategyRuntime(
            worker_id=temp_id,
            strategy_id=0,
            name=strategy_name or strategy.__class__.__name__,
            strategy=strategy,
            instrument_ids=list(instrument_ids),
            params=params or {},
            mode=mode,
        )
        strategy_registry.register(runtime)

        logger.info(f"[StrategyManager] 策略已注册: {temp_id} {instrument_ids}")
        return str(temp_id)

    def shutdown(self) -> None:
        """关闭系统，释放资源"""
        start_time = time.monotonic()
        logger.info("[StrategyManager] ========== shutdown 开始 ==========")

        from .state import strategy_registry

        strategies = strategy_registry.list_all()
        logger.info(
            f"[StrategyManager] shutdown: 共 {len(strategies)} 个策略, "
            f"其中运行中 {sum(1 for s in strategies if s.is_running)} 个"
        )

        # 停掉 driver 驱动线程并收口（规则/LLM paper、RL paper、RL live 共用）。
        # 与 stop_strategy 同语义：超时线程仍持有 driver，收口会踩 use-after-shutdown，
        # 跳过即可（进程随即退出，由 OS 回收）
        for worker_id, run in self._kernel_runs.items():
            try:
                run["stop_event"].set()
                run["thread"].join(timeout=_DRIVER_STOP_JOIN_TIMEOUT_S)
                if run["thread"].is_alive():
                    logger.warning(
                        f"[StrategyManager] shutdown: worker_id={worker_id} driver线程未在 5s 内停止，跳过收口"
                    )
                else:
                    run["driver"].shutdown()
                    logger.info(f"[StrategyManager] shutdown: worker_id={worker_id} driver 已停止")
            except Exception as e:
                logger.warning(f"[StrategyManager] shutdown: worker_id={worker_id} 停止 driver 失败: {e}")
        self._kernel_runs.clear()

        self._rl_kernels.clear()
        # 正常关闭已退出的 Driver 不再需要跨进程所有权；未退出的运行条目在上面
        # 被跳过时也已 clear，进程即将退出，由 OS 统一释放剩余文件锁。
        with self._locks_guard:
            ownerships = list(self._ownership.values())
            self._ownership.clear()
        for ownership in ownerships:
            ownership.release()

        elapsed = time.monotonic() - start_time
        logger.info(
            f"[StrategyManager] shutdown: 总耗时 {elapsed:.3f}s\n[StrategyManager] ========== shutdown 完成 =========="
        )


# =============================================================================
# 模块级单例：worker_system 供 lifespan 和其他模块直接导入使用
# =============================================================================

worker_system = StrategyManager()


# axon 日志桥当前级别的 Python 镜像（初始化为 WARN 与 Rust 侧默认一致）；
# 仅经 set_rust_log_level 写入，GET 端点读这里，不需要 Rust 侧暴露 getter。
# 进程级全局：影响本进程内所有 live/paper worker 的 Rust 日志输出
_rust_log_level: str = "warn"

_VALID_RUST_LEVELS = ("error", "warn", "info", "debug")


def set_rust_log_level(level: str) -> str:
    """切换 Rust 引擎日志级别（进程级全局，重启后端回退 warn）

    幂等预装日志桥：StrategyManager.initialize()（桥的原安装点）是泳道测试
    遗留路径，生产不调用——空闲后端桥未装时 axon 侧 set 会报"日志桥未安装"。
    install 本身抢占式幂等（未装时装上，已装返回 False 无副作用），每次 set
    前补一次 install 让切级别在任意时刻可用并顺带上电 WARN+ 转发。
    """
    global _rust_log_level
    normalized = level.strip().lower()
    if normalized not in _VALID_RUST_LEVELS:
        raise ValueError(f"不支持的日志级别: {level}")
    axon_worker.install_rust_logging()
    axon_worker.set_rust_log_level(normalized)
    _rust_log_level = normalized
    logger.warning(f"Rust 日志级别切换为 {normalized}（进程级生效，后端重启回退 warn）")
    return normalized


def get_rust_log_level() -> str:
    return _rust_log_level


def set_rust_log_levels(levels: list[str]) -> str:
    """多选级别集合聚合为单门限（选中最详细档），委托 set_rust_log_level 生效。

    聚合规则：verbosity 序数取 max。tracing LevelFilter 是最低门槛语义（>= 门限
    的事件全部产出），取最详细档保证每个选中级别都可达产出；未选级别可能仍
    产出（超集），显示精确性由前端白名单过滤保证（会话已确认的显示语义）。
    """
    verbosity = {"error": 0, "warn": 1, "info": 2, "debug": 3}
    target = max(levels, key=lambda lv: verbosity[lv.strip().lower()])
    return set_rust_log_level(target)


def _register_to_state() -> None:
    """将实例注册到 state.py 的全局单例"""
    import worker.state as _state

    if _state.strategy_manager is None:
        _state.strategy_manager = worker_system
        logger.info("[StrategyManager] 已注册到 state.py 单例枢纽")


_register_to_state()
