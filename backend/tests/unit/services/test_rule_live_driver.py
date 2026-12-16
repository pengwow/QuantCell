"""规则/LLM 策略实盘（testnet）接线：start_crypto_live + _do_start_strategy 路由。

覆盖：
1. start_crypto_live 装配参数：binance 永续 testnet 闸门、credentials_account 凭证、
   journal 落 data/live/、策略经 RustStrategyAdapter 包装挂载；
2. connect 失败线程内降级 worker error（与 RL live 同语义）；
3. _do_start_strategy 按 trading_mode 路由规则/LLM worker：
   testnet → LiveDriver、paper → PaperDriver、live → 主网闸门拒绝。

LiveDriver / PaperDriver / 凭证 / DB 全部替换为进程内假实现，不联网、不落真库。
"""

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest


def _fake_strategy() -> SimpleNamespace:
    """最小 BaseStrategy 替身：RustStrategyAdapter 构造期需要 config 与 on_start。"""
    return SimpleNamespace(
        config=SimpleNamespace(name="dual_ma", instrument="BTC/USDT"),
        on_start=lambda ctx: None,
        on_bar=lambda bar, ctx: None,
    )


def _patch_db(monkeypatch) -> None:
    """_mark_rl_live_error / _finalize_start / stop_strategy 的 DB 落库替换为 no-op。

    B2 成交落库组件 LiveTradeSync 同样要进程内替换：它会拿假 key 真请求 testnet
    REST（-2014 Invalid API-key），既违反本文件"不联网"承诺，网络抖动还会拖长
    tick 拍内耗时，让 stop 的 join(5s) 超时误触发 fail-closed 跳过收口。
    """

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def commit(self):
            pass

    monkeypatch.setattr("worker.strategy_manager.get_db_session", lambda: _FakeSession())
    monkeypatch.setattr("worker.crud.update_worker_status", lambda *args, **kwargs: None)
    # per-worker 日志 sink / 错误日志通道同样进程内替换：不往真实 logs/worker/ 写文件，
    # 也不污染开发机的 worker_8.log（修前测试会往真实日志目录喷 connect 失败记录）
    monkeypatch.setattr("worker.strategy_manager.start_worker_log_sink", lambda *a, **k: None)
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)
    # 构造入口在 start_crypto_live / start_rl_live 里，直接替换构造器返回 None
    # （业务语义：None = 同步器缺失，线程内跳过成交轮询，不阻断启动）
    monkeypatch.setattr(
        "worker.strategy_manager.StrategyManager._build_live_trade_sync",
        staticmethod(lambda *args, **kwargs: None),
    )


def test_start_crypto_live_assembles_driver_and_stop_shutdowns(monkeypatch, tmp_path):
    """start_crypto_live 接线全链路自检：配置边界拒绝 → 装配 → connect/start/tick → stop 停机。"""
    axon_quant = pytest.importorskip("axon_quant")
    if not hasattr(axon_quant, "worker"):
        pytest.skip("axon_quant.worker 不可用")

    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    calls: dict[str, object] = {}
    first_tick_done = threading.Event()

    class FakeLiveDriver:
        def __init__(self, config, symbols, **kwargs):
            calls["config"] = config
            calls["symbols"] = symbols
            calls["init"] = kwargs

        def add_strategy(self, adapter, **kwargs):
            calls["adapter"] = adapter
            calls["register_instrument_id"] = kwargs.get("instrument_id")

        def connect(self):
            calls["connect"] = True

        def start(self, journal):
            calls["start"] = journal

        def tick(self):
            calls["ticks"] = int(calls.get("ticks", 0)) + 1
            first_tick_done.set()

        def shutdown(self):
            calls["shutdown"] = True

    class FakeCredentials:
        def get_credential_bundle(self, name):
            calls["credential"] = name
            return "key-1", "secret-1", "pass-1"

    monkeypatch.setattr(axon_quant.worker, "LiveDriver", FakeLiveDriver)
    monkeypatch.setattr("credentials.service.CredentialsService", FakeCredentials)
    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_db(monkeypatch)

    # 配置边界：market_type / 交易所 / 凭证缺省必须入口即拒，不静默装配。
    # 凭证解析支持「credentials_account 缺省 → 回退系统配置测试网 Key」，
    # 这里清空系统配置，让「两处都没配」的报错边界不依赖开发库里的真实配置
    monkeypatch.setattr("settings.models.SystemConfigBusiness.get_all", staticmethod(lambda: {}))
    mgr = StrategyManager(max_workers=1)
    good = {"credentials_account": "acct-1"}
    with pytest.raises(ValueError, match="仅支持永续合约"):
        mgr.start_crypto_live(
            7, dict(good), {"BTCUSDT-PERP.BINANCE": _fake_strategy()}, "1h", ["BTCUSDT-PERP.BINANCE"], "binance", "spot"
        )
    with pytest.raises(ValueError, match="永续统一 ID"):
        mgr.start_crypto_live(
            7, dict(good), {"BTCUSDT.OKX": _fake_strategy()}, "1h", ["BTCUSDT.OKX"], "okx", "swap"
        )
    with pytest.raises(ValueError, match="credentials_account"):
        mgr.start_crypto_live(
            7, {}, {"BTCUSDT-PERP.BINANCE": _fake_strategy()}, "1h", ["BTCUSDT-PERP.BINANCE"], "binance", "swap"
        )

    runtime = StrategyRuntime(worker_id=7, strategy_id=0, name="live-test", status="starting")
    strategy_registry.register(runtime)
    try:
        journal = mgr._live_journal_path(7)
        assert journal.startswith(str(tmp_path)) and "/live/" in journal.replace("\\", "/"), (
            "规则/LLM journal 必须落在 data/live/ 并随 QUANTCELL_DATA_DIR 重定向"
        )

        strategy_instance = _fake_strategy()
        mgr.start_crypto_live(
            7,
            dict(good),
            {"BTCUSDT-PERP.BINANCE": strategy_instance},
            "1h",
            ["BTCUSDT-PERP.BINANCE"],
            "binance",
            "swap",
        )

        assert first_tick_done.wait(timeout=10), "驱动线程应在超时前完成首次 tick"
        cfg = calls["config"]
        # 合约 testnet URL（binance_testnet_config 是现货 URL，不能用）
        assert "testnet.binancefuture.com" in cfg.rest_base_url
        assert "binancefuture" in cfg.ws_url
        assert cfg.api_key == "key-1"
        assert calls["credential"] == "acct-1"
        assert calls["symbols"] == ["BTCUSDT-PERP.BINANCE"]
        assert calls["start"] == journal, "journal 不存在时走全新 start"
        # 费率走引擎默认（与 paper/回测同口径），不传训练环境费率
        assert "fee_rate" not in calls["init"]
        adapter = calls["adapter"]
        assert adapter.instrument_id == "BTCUSDT-PERP.BINANCE"
        assert calls["register_instrument_id"] == "BTCUSDT-PERP.BINANCE"

        # 停机：事件唤醒 tick 循环 → join → driver.shutdown → 运行态清理
        asyncio.run(mgr.stop_strategy(7))
        assert calls["shutdown"] is True
        assert 7 not in mgr._kernel_runs
    finally:
        # stop 没跑到也要兜底收线，避免测试进程悬挂驱动线程
        live = mgr._kernel_runs.pop(7, None)
        if live is not None:
            live["stop_event"].set()
            live["thread"].join(timeout=5)
            driver = live["driver"]
            driver.shutdown = lambda: None
            driver.shutdown()
        strategy_registry.unregister(7)


def test_start_crypto_live_okx_demo_assembly(monkeypatch, tmp_path):
    """OKX Demo 装配：ExchangeId.Okx + demo host + passphrase + 原生 instId 映射。"""
    axon_quant = pytest.importorskip("axon_quant")
    if not hasattr(axon_quant, "worker"):
        pytest.skip("axon_quant.worker 不可用")

    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    calls: dict[str, object] = {}

    class FakeLiveDriver:
        def __init__(self, config, symbols, **kwargs):
            calls["config"] = config
            calls["symbols"] = symbols
            calls["init"] = kwargs

        def add_strategy(self, adapter, **kwargs):
            pass

        def connect(self):
            pass

        def start(self, journal):
            pass

        def tick(self):
            pass

        def shutdown(self):
            pass

    class FakeCredentials:
        def get_credential_bundle(self, name):
            return "key-okx", "secret-okx", "pass-okx"

    monkeypatch.setattr(axon_quant.worker, "LiveDriver", FakeLiveDriver)
    monkeypatch.setattr("credentials.service.CredentialsService", FakeCredentials)
    monkeypatch.setattr("settings.models.SystemConfigBusiness.get_all", staticmethod(lambda: {}))
    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_db(monkeypatch)

    runtime = StrategyRuntime(worker_id=8, strategy_id=0, name="okx-demo", status="starting")
    strategy_registry.register(runtime)
    mgr = StrategyManager(max_workers=1)
    try:
        mgr.start_crypto_live(
            8,
            {"credentials_account": "acct-okx"},
            {"BTCUSDT-PERP.OKX": _fake_strategy()},
            "1h",
            ["BTCUSDT-PERP.OKX"],
            "okx",
            "swap",
        )
        cfg = calls["config"]
        assert str(cfg.exchange_id) == "okx"
        assert cfg.testnet is True
        assert cfg.rest_base_url == "https://www.okx.com"
        assert "wspap.okx.com" in cfg.ws_url
        # passphrase 必须透传到 ExchangeConfig；secret 不可出现在 repr 里
        assert cfg.passphrase == "pass-okx"
        assert "secret-okx" not in repr(cfg)
        assert calls["symbols"] == ["BTCUSDT-PERP.OKX"]
        assert calls["init"]["raw_symbols"] == ["BTC-USDT-SWAP"]
        asyncio.run(mgr.stop_strategy(8))
    finally:
        live = mgr._kernel_runs.pop(8, None)
        if live is not None:
            live["stop_event"].set()
            live["thread"].join(timeout=5)
        strategy_registry.unregister(8)


def test_start_crypto_live_connect_failure_trips_breaker(monkeypatch, tmp_path):
    """connect 持续失败：监督循环退避自愈到上限后熔断，终态 error + 运行态清空。

    监督自愈语义（P0-2026-11-29）之后：一次 connect 失败不再立即终态（那是
    生产行为），而是退避重试；持久故障由熔断兜底收敛到显式 error，不无限重启。
    退避常量按用例缩短，真实等待压缩到百毫秒级。
    """
    axon_quant = pytest.importorskip("axon_quant")
    if not hasattr(axon_quant, "worker"):
        pytest.skip("axon_quant.worker 不可用")

    import worker.strategy_manager as sm
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    class FakeLiveDriver:
        def __init__(self, *args, **kwargs):
            pass

        def add_strategy(self, *args, **kwargs):
            pass

        def connect(self):
            raise RuntimeError("network down")

        def shutdown(self):
            pass

    class FakeCredentials:
        def get_credential_bundle(self, name):
            return "k", "s", None

    monkeypatch.setattr(axon_quant.worker, "LiveDriver", FakeLiveDriver)
    monkeypatch.setattr("credentials.service.CredentialsService", FakeCredentials)
    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_db(monkeypatch)
    # 加速：connect 1 次即上抛，自愈 3 轮熔断，退避 20ms 起
    monkeypatch.setattr(sm, "_LIVE_CONNECT_ATTEMPTS", 1)
    monkeypatch.setattr(sm, "_LIVE_CONNECT_BACKOFF_S", 0.01)
    monkeypatch.setattr(sm, "_LIVE_SELFHEAL_STREAK_LIMIT", 3)
    monkeypatch.setattr(sm, "_LIVE_SELFHEAL_BACKOFF_S", 0.02)

    mgr = StrategyManager(max_workers=1)
    runtime = StrategyRuntime(worker_id=8, strategy_id=0, name="live-err-test", status="starting")
    strategy_registry.register(runtime)
    try:
        mgr.start_crypto_live(
            8,
            {"credentials_account": "acct-1"},
            {"BTCUSDT-PERP.BINANCE": _fake_strategy()},
            "1h",
            ["BTCUSDT-PERP.BINANCE"],
            "binance",
            "swap",
        )
        # 熔断前会经历 3 轮 connect 重试 + 2 次退避（0.02 + 0.04），远小于 10s
        deadline = time.time() + 10
        while time.time() < deadline and 8 in mgr._kernel_runs:
            time.sleep(0.02)
        assert 8 not in mgr._kernel_runs, "熔断后必须清空运行态"
        assert runtime.status == "error", "持久 connect 失败熔断后必须落 error 终态"
        assert "network down" in (runtime.error_message or "")
    finally:
        live = mgr._kernel_runs.pop(8, None)
        if live is not None:
            live["stop_event"].set()
            live["thread"].join(timeout=5)
        strategy_registry.unregister(8)


def test_do_start_strategy_routes_rule_modes(monkeypatch, tmp_path):
    """规则/LLM worker 按 trading_mode 路由：testnet → LiveDriver、paper → PaperDriver、live → 拒绝。"""
    axon_quant = pytest.importorskip("axon_quant")
    if not hasattr(axon_quant, "worker"):
        pytest.skip("axon_quant.worker 不可用")

    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    calls: dict[str, object] = {}
    first_tick_done = threading.Event()

    class FakeLiveDriver:
        def __init__(self, *args, **kwargs):
            pass

        def add_strategy(self, *args, **kwargs):
            pass

        def connect(self):
            pass

        def start(self, journal):
            calls["live_start"] = journal

        def tick(self):
            first_tick_done.set()

        def shutdown(self):
            calls["live_shutdown"] = True

    class FakePaperDriver:
        def __init__(self, symbols, **kwargs):
            calls["paper_symbols"] = symbols

        def add_strategy(self, *args, **kwargs):
            pass

        def start(self):
            calls["paper_start"] = True

        def tick(self):
            first_tick_done.set()

        def shutdown(self):
            calls["paper_shutdown"] = True

    class FakeCredentials:
        def get_credential_bundle(self, name):
            return "k", "s", None

    monkeypatch.setattr(axon_quant.worker, "LiveDriver", FakeLiveDriver)
    monkeypatch.setattr(axon_quant.worker, "PaperDriver", FakePaperDriver)
    monkeypatch.setattr("credentials.service.CredentialsService", FakeCredentials)
    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_db(monkeypatch)
    # paper 泵行情假拉取：返回空列表，线程空转不喂 bar
    monkeypatch.setattr(StrategyManager, "_paper_fetch_klines", lambda self, *args, **kwargs: [])

    captured: dict[str, object] = {}

    def fake_load_strategy(**kwargs):
        captured.update(kwargs)
        return _fake_strategy()

    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(fake_load_strategy),
    )

    def _worker(mode: str) -> SimpleNamespace:
        """worker ORM 替身：_do_start_strategy 只触这批属性。"""
        return SimpleNamespace(
            id=9,
            name="w9",
            exchange="binance",
            trading_mode=mode,
            strategy_id=1,
            get_trading_config_dict=lambda: {"trading_mode": mode, "timeframe": "1h", "market_type": "swap"},
            get_config_dict=lambda: {},  # L466 策略参数覆盖链路：空配置走公式缺省推导
            get_instrument_ids=lambda: ["BTCUSDT-PERP.BINANCE"],
            strategy=SimpleNamespace(
                strategy_type="rule",
                strategy_name="dual_ma",
                name="dual_ma",
                parameters={"credentials_account": "acct-1"},
            ),
        )

    mgr = StrategyManager(max_workers=1)

    # live → 主网闸门拒绝（与 RL 分支同语义）
    strategy_registry.register(StrategyRuntime(worker_id=10, strategy_id=1, name="w10", status="starting"))
    try:
        with pytest.raises(ValueError, match="主网闸门"):
            asyncio.run(mgr._do_start_strategy(10, _worker("live"), None))
    finally:
        strategy_registry.unregister(10)

    # testnet → start_crypto_live（LiveDriver），run_mode 标 live
    strategy_registry.register(StrategyRuntime(worker_id=9, strategy_id=1, name="w9", status="starting"))
    try:
        first_tick_done.clear()
        assert asyncio.run(mgr._do_start_strategy(9, _worker("testnet"), None)) is True
        assert first_tick_done.wait(timeout=10), "testnet 路由应启动 LiveDriver tick 循环"
        assert "live_start" in calls
        assert captured["run_mode"] == "live"
        run = mgr._kernel_runs[9]
        assert run["journal_path"].replace("\\", "/").endswith("/live/worker_9.jsonl")
        asyncio.run(mgr.stop_strategy(9))
        assert calls.get("live_shutdown") is True
    finally:
        run = mgr._kernel_runs.pop(9, None)
        if run is not None:
            run["stop_event"].set()
            run["thread"].join(timeout=5)
        strategy_registry.unregister(9)

    # paper → PaperDriver 演练，run_mode 标 paper
    strategy_registry.register(StrategyRuntime(worker_id=11, strategy_id=1, name="w11", status="starting"))
    try:
        first_tick_done.clear()
        assert asyncio.run(mgr._do_start_strategy(11, _worker("paper"), None)) is True
        assert first_tick_done.wait(timeout=10), "paper 路由应启动行情泵并完成首轮"
        assert calls.get("paper_start") is True
        assert captured["run_mode"] == "paper"
        asyncio.run(mgr.stop_strategy(11))
        assert calls.get("paper_shutdown") is True
    finally:
        run = mgr._kernel_runs.pop(11, None)
        if run is not None:
            run["stop_event"].set()
            run["thread"].join(timeout=5)
        strategy_registry.unregister(11)


def test_resolve_live_credentials_falls_back_to_system_config(monkeypatch):
    """credentials_account 缺省时回退系统配置的测试网 Key（GUI 用户免 CLI 配凭证）。

    口径与 market_data_factory 一致：按 exchange.{id}. 前缀过滤，
    只取 testnet_api_key / testnet_api_secret 两个字段。
    """
    from worker.strategy_manager import _resolve_live_credentials

    monkeypatch.setattr(
        "settings.models.SystemConfigBusiness.get_all",
        staticmethod(
            lambda: {
                "exchange.binance.testnet_api_key": "cfg-key",
                "exchange.binance.testnet_api_secret": "cfg-secret",
                "exchange.binance.paper_initial_balance": "10000",
                "exchange.okx.testnet_api_key": "not-binance",
            }
        ),
    )
    # 前缀过滤只认 binance 的 testnet key/secret，其余配置项被忽略
    assert _resolve_live_credentials(1, "binance", {}) == ("cfg-key", "cfg-secret")


@pytest.mark.asyncio
async def test_stop_waits_for_in_progress_start_lifecycle(monkeypatch):
    """启动 lifecycle 未释放前，stop 不得写 stopping 或触碰 driver。"""
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    manager = StrategyManager()
    lock = manager._rule_paper_start_lock(23)
    lock.acquire()
    runtime = StrategyRuntime(worker_id=23, strategy_id=0, name="w23", status="starting")
    strategy_registry.register(runtime)
    transitions = []

    async def _fake_transition(worker_id, to_status, **kwargs):
        transitions.append(to_status)
        return True

    monkeypatch.setattr(
        "worker.strategy_manager.worker_state_manager",
        SimpleNamespace(transition=_fake_transition),
    )
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)
    monkeypatch.setattr("worker.strategy_manager.stop_worker_log_sink", lambda *a, **k: None)

    try:
        stop_task = asyncio.create_task(manager.stop_strategy(23))
        await asyncio.sleep(0.1)
        assert transitions == [], "启动完整收口前 stop 必须等待生命周期锁"
        assert not stop_task.done()
        lock.release()
        assert await stop_task is True
        assert transitions == ["stopping", "stopped"]
    finally:
        if lock.locked():
            lock.release()
        strategy_registry.unregister(23)


@pytest.mark.asyncio
async def test_old_stop_cannot_mark_new_generation_stopped(monkeypatch):
    """R3-F3：旧 stop 在 shutdown 阻塞期间，新代不得启动；恢复后也不能写 stopped。"""
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    manager = StrategyManager()
    old_thread = threading.Thread(target=lambda: None)
    old_thread.start()
    old_thread.join()
    shutdown_started = threading.Event()
    release_shutdown = threading.Event()

    class _OldDriver:
        def shutdown(self):
            shutdown_started.set()
            assert release_shutdown.wait(timeout=5)

    old_run = {
        "generation": "old",
        "stop_event": threading.Event(),
        "thread": old_thread,
        "driver": _OldDriver(),
    }
    manager._kernel_runs[24] = old_run
    runtime = StrategyRuntime(worker_id=24, strategy_id=0, name="w24", status="running")
    strategy_registry.register(runtime)
    transitions = []

    async def _transition(worker_id, status, **kwargs):
        transitions.append(status)
        return True

    monkeypatch.setattr(
        "worker.strategy_manager.worker_state_manager",
        SimpleNamespace(transition=_transition),
    )
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)
    monkeypatch.setattr("worker.strategy_manager.stop_worker_log_sink", lambda *a, **k: None)
    monkeypatch.setattr(manager, "_persist_worker_error_db", lambda *a, **k: None)

    stop_result = []

    def _run_stop():
        stop_result.append(asyncio.run(manager.stop_strategy(24)))

    stop_thread = threading.Thread(target=_run_stop, daemon=True)
    stop_thread.start()
    while not shutdown_started.is_set():
        await asyncio.sleep(0.01)
    assert not manager.is_stop_settled(24)
    # 模拟旧 stop 尚未完成时的新启动尝试：生命周期锁应拒绝，不能覆盖 old run。
    assert not manager._rule_paper_start_lock(24).acquire(blocking=False)
    release_shutdown.set()
    await asyncio.to_thread(stop_thread.join, 5)
    assert stop_result == [True]
    assert 24 not in manager._kernel_runs
    assert transitions == ["stopping", "stopped"]
    assert manager.is_stop_settled(24)
    strategy_registry.unregister(24)


@pytest.mark.asyncio
async def test_stopped_registry_does_not_bypass_stop_during_startup(monkeypatch):
    """registry 仍 stopped 但启动锁持有时，stop 必须等待并检查 run，不得提前返回。"""
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    manager = StrategyManager()
    lock = manager._rule_paper_start_lock(25)
    lock.acquire()
    manager._starting_workers.add(25)
    runtime = StrategyRuntime(worker_id=25, strategy_id=0, name="w25", status="stopped")
    strategy_registry.register(runtime)
    transitions = []

    async def _transition(worker_id, status, **kwargs):
        transitions.append(status)
        return True

    monkeypatch.setattr(
        "worker.strategy_manager.worker_state_manager",
        SimpleNamespace(transition=_transition),
    )
    monkeypatch.setattr("worker.strategy_manager.stop_worker_log_sink", lambda *a, **k: None)

    stop_task = asyncio.create_task(manager.stop_strategy(25))
    await asyncio.sleep(0.1)
    assert not stop_task.done()
    assert transitions == []
    # 不清除 starting 标记：模拟启动操作仍处于活动状态，stop 不得走幂等 stopped 捷径。
    lock.release()
    assert await stop_task is True
    assert transitions == ["stopping", "stopped"]
    strategy_registry.unregister(25)


def test_stop_strategy_join_timeout_fail_closed(monkeypatch, tmp_path):
    """P0-4 停止链竞态：join 超时（线程卡死 tick）时必须 fail-closed——

    1. 不收口 driver（活线程仍持有它，shutdown 是 use-after-shutdown）；
    2. 运行条目保留（_kernel_runs），供下次 stop 重试；
    3. 状态显式落 error（registry 层），返回 False，不继续走 stopped 落位。
    """
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_db(monkeypatch)
    # transition / 错误日志的下游全部替换 no-op（DB 与 asyncio 桥接不发真请求）
    transitions: list[tuple[int, str]] = []

    async def _fake_transition(worker_id, to_status, **kwargs):
        transitions.append((worker_id, to_status))
        return True

    monkeypatch.setattr(
        "worker.strategy_manager.worker_state_manager",
        SimpleNamespace(transition=_fake_transition),
    )
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)
    # 缩短 join 超时，避免测试真实等 5s
    monkeypatch.setattr("worker.strategy_manager._DRIVER_STOP_JOIN_TIMEOUT_S", 0.2)

    class StuckDriver:
        def __init__(self):
            self.shutdown_called = False

        def shutdown(self):
            self.shutdown_called = True

    stop_event = threading.Event()
    release = threading.Event()

    def stuck_loop():
        # 模拟 tick 卡在外部调用（网络/锁）里：stop_event 置位也唤不醒，
        # 只等 release（测试收尾置位），期间 join(0.2) 必然超时
        release.wait(timeout=3.0)

    mgr = StrategyManager(max_workers=1)
    driver = StuckDriver()
    stuck_thread = threading.Thread(target=stuck_loop, daemon=True)
    stuck_thread.start()
    mgr._kernel_runs[21] = {"stop_event": stop_event, "thread": stuck_thread, "driver": driver}

    runtime = StrategyRuntime(worker_id=21, strategy_id=0, name="w21", status="running")
    strategy_registry.register(runtime)
    try:
        assert asyncio.run(mgr.stop_strategy(21)) is False
        assert driver.shutdown_called is False, "join 超时时绝不能收口仍被活线程持有的 driver"
        assert 21 in mgr._kernel_runs, "超时后运行条目必须保留，供下次 stop 重试 join"
        assert strategy_registry.get(21).status == "error", "超时须落 error，而非继续走 stopped"
        assert transitions == [(21, "stopping"), (21, "error")], (
            "超时分支必须在当前事件循环内直接 await error transition，不能再用 asyncio.run"
        )
    finally:
        release.set()
        stuck_thread.join(timeout=5)
        mgr._kernel_runs.pop(21, None)
        strategy_registry.unregister(21)
