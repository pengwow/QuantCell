"""Worker 多标的逐标的装配（spec 2026-11-28 §4.1 D2）。

只锁装配公约（不测泵线程）：PaperDriver/LiveDriver 每个标的各挂一个独立
RustStrategyAdapter；资金/风控仍取公共参数。
"""

import asyncio
import threading
import types
from unittest.mock import AsyncMock

import pytest

from worker.exceptions import WorkerAlreadyRunningException
from worker.strategy_manager import StrategyManager, _resolve_replay_tick_interval_s


class _FakeStrategy:
    """最小策略桩：RustStrategyAdapter 需要 config.instrument_id 与 on_start"""

    def __init__(self, instrument_id="BTCUSDT-PERP.BINANCE"):
        self.config = types.SimpleNamespace(instrument_id=instrument_id, params={})

    def on_start(self, ctx=None):
        pass


class _FakeDriver:
    def __init__(self, symbols, initial_cash=0.0, interval=None, **kwargs):
        self.symbols = symbols
        self.initial_cash = initial_cash
        self.kwargs = kwargs
        self.added = []  # (adapter, symbol, enable_events)
        self.connect_calls = 0

    def connect(self):
        self.connect_calls += 1

    def add_strategy(self, strategy, name=None, instrument_id=None, enable_events=False):
        self.added.append((strategy, instrument_id, enable_events))

    def set_risk_config(self, *args, **kwargs):
        pass


def test_paper_driver_mounts_one_adapter_per_symbol(monkeypatch):
    """D2：两标的 → add_strategy 两次、instrument_id 为完整 ID、adapter 身份互不相同"""
    # 注意：`import axon_quant.worker` 会 ModuleNotFoundError（worker 是 __init__ 里
    # 懒暴露的子模块，未注册 sys.modules['axon_quant.worker']），必须走 from 导入，
    # 与 _assemble_rule_paper_driver 内部的 `from axon_quant import worker` 同源。
    from axon_quant import worker as axon_worker

    monkeypatch.setattr(axon_worker, "PaperDriver", _FakeDriver)
    monkeypatch.setattr("worker.strategy_manager.apply_risk_config", lambda *a, **k: False)

    ids = ["BTCUSDT-PERP.BINANCE", "ETHUSDT-PERP.BINANCE"]
    instances = {item: _FakeStrategy(item) for item in ids}
    driver, risk_enabled = StrategyManager()._assemble_rule_paper_driver(
        1, instances, {"initial_capital": 10000.0}, "1m", ids
    )

    assert len(driver.added) == 2
    assert [instrument_id for _, instrument_id, _ in driver.added] == ids
    assert driver.kwargs["raw_symbols"] == ["BTCUSDT", "ETHUSDT"]
    assert driver.kwargs["futures"] is True
    assert driver.added[0][0] is not driver.added[1][0]
    assert all(enabled is False for _, _, enabled in driver.added)
    assert driver.initial_cash == 10000.0  # 资金取公共参数
    assert risk_enabled is False


@pytest.mark.parametrize(
    "ids",
    [
        ["BTCUSDT.BINANCE"],
        ["BTCUSDT.BINANCE", "ETHUSDT-PERP.BINANCE"],
    ],
)
def test_paper_rejects_spot_ids_before_driver_construction(monkeypatch, ids):
    from axon_quant import worker as axon_worker

    monkeypatch.setattr(axon_worker, "PaperDriver", _FakeDriver)
    instances = {item: _FakeStrategy(item) for item in ids}
    with pytest.raises(ValueError, match="仅支持 USDT-M 永续"):
        StrategyManager()._assemble_rule_paper_driver(1, instances, {}, "1m", ids)


@pytest.mark.parametrize(
    ("exchange", "instrument_id"),
    [(None, "BTCUSDT-PERP.OKX"), ("binance", "BTCUSDT-PERP.OKX")],
)
def test_paper_rejects_cross_venue_feed(monkeypatch, exchange, instrument_id):
    from axon_quant import worker as axon_worker

    monkeypatch.setattr(axon_worker, "PaperDriver", _FakeDriver)
    instances = {instrument_id: _FakeStrategy(instrument_id)}
    with pytest.raises(ValueError, match="仅支持 binance / okx"):
        StrategyManager()._assemble_rule_paper_driver(1, instances, {}, "1m", [instrument_id], exchange=exchange)


def test_paper_okx_swap_uses_venue_symbol(monkeypatch):
    """OKX paper 复用同一 PaperDriver，只需把统一 ID 映射成原生 instId。"""
    from axon_quant import worker as axon_worker

    monkeypatch.setattr(axon_worker, "PaperDriver", _FakeDriver)
    monkeypatch.setattr("worker.strategy_manager.apply_risk_config", lambda *a, **k: False)
    instrument_id = "BTCUSDT-PERP.OKX"
    driver, _ = StrategyManager()._assemble_rule_paper_driver(
        1,
        {instrument_id: _FakeStrategy(instrument_id)},
        {},
        "1m",
        [instrument_id],
        exchange="okx",
    )
    assert driver.kwargs["raw_symbols"] == ["BTC-USDT-SWAP"]


def test_paper_replay_options_require_explicit_events_and_safe_path(monkeypatch, tmp_path):
    from axon_quant import worker as axon_worker

    monkeypatch.setattr(axon_worker, "PaperDriver", _FakeDriver)
    monkeypatch.setattr("worker.strategy_manager.apply_risk_config", lambda *a, **k: False)
    book_root = tmp_path / "books"
    book_root.mkdir()
    monkeypatch.setattr("worker.strategy_manager.get_book_data_dir", lambda: book_root)
    book_file = book_root / "btc.jsonl"
    book_file.write_text("{}\n", encoding="utf-8")
    outside_file = tmp_path / "outside.jsonl"
    outside_file.write_text("{}\n", encoding="utf-8")
    try:
        (book_root / "linked.jsonl").symlink_to(outside_file)
    except OSError:
        pytest.skip("当前环境不允许创建符号链接")
    manager = StrategyManager()
    instances = {"BTCUSDT-PERP.BINANCE": _FakeStrategy("BTCUSDT-PERP.BINANCE")}

    with pytest.raises(ValueError, match="enable_event_callbacks"):
        manager._assemble_rule_paper_driver(
            1,
            instances,
            {"book_replay_path": "btc.jsonl"},
            "1m",
            ["BTCUSDT-PERP.BINANCE"],
        )

    with pytest.raises(ValueError, match="相对路径"):
        manager._assemble_rule_paper_driver(
            1,
            instances,
            {"enable_event_callbacks": True, "book_replay_path": str(book_file)},
            "1m",
            ["BTCUSDT-PERP.BINANCE"],
        )

    with pytest.raises(ValueError, match="越界"):
        manager._assemble_rule_paper_driver(
            1,
            instances,
            {"enable_event_callbacks": True, "book_replay_path": "../outside.jsonl"},
            "1m",
            ["BTCUSDT-PERP.BINANCE"],
        )

    with pytest.raises(ValueError, match="越界"):
        manager._assemble_rule_paper_driver(
            1,
            instances,
            {"enable_event_callbacks": True, "book_replay_path": "linked.jsonl"},
            "1m",
            ["BTCUSDT-PERP.BINANCE"],
        )

    with pytest.raises(ValueError, match="rows_per_tick"):
        manager._assemble_rule_paper_driver(
            1,
            instances,
            {
                "enable_event_callbacks": True,
                "book_replay_path": "btc.jsonl",
                "book_replay_rows_per_tick": -1,
            },
            "1m",
            ["BTCUSDT-PERP.BINANCE"],
        )

    driver, _ = manager._assemble_rule_paper_driver(
        1,
        instances,
        {
            "enable_event_callbacks": True,
            "book_replay_path": "btc.jsonl",
            "book_replay_rows_per_tick": 0,
        },
        "1m",
        ["BTCUSDT-PERP.BINANCE"],
    )
    assert driver.kwargs["book_replay_path"] == str(book_file.resolve())
    assert driver.kwargs["book_replay_rows_per_tick"] == 0
    assert driver.added[0][2] is True


def test_paper_gateway_validation_and_public_config(monkeypatch):
    from axon_quant import worker as axon_worker

    monkeypatch.setattr(axon_worker, "PaperDriver", _FakeDriver)
    monkeypatch.setattr("worker.strategy_manager.apply_risk_config", lambda *a, **k: False)
    monkeypatch.setattr("worker.strategy_manager._resolve_exchange_proxy", lambda exchange: "http://proxy:7890")
    manager = StrategyManager()
    instrument_id = "BTCUSDT-PERP.BINANCE"
    instances = {instrument_id: _FakeStrategy(instrument_id)}
    base = {"book_gateway_enabled": True, "enable_event_callbacks": True}

    with pytest.raises(ValueError, match="enable_event_callbacks"):
        manager._assemble_rule_paper_driver(1, instances, {"book_gateway_enabled": True}, "1m", [instrument_id])
    with pytest.raises(ValueError, match="不能与 book_replay_path"):
        manager._assemble_rule_paper_driver(
            1, instances, {**base, "book_replay_path": "btc.jsonl"}, "1m", [instrument_id]
        )
    with pytest.raises(ValueError, match="book_recording_path"):
        manager._assemble_rule_paper_driver(
            1, instances, {"book_recording_path": "record.jsonl"}, "1m", [instrument_id]
        )
    with pytest.raises(ValueError, match="仅支持 binance"):
        manager._assemble_rule_paper_driver(
            1, instances, base, "1m", [instrument_id], exchange="okx", instrument_class="swap"
        )
    with pytest.raises(ValueError, match=r"仅支持.*永续"):
        manager._assemble_rule_paper_driver(1, instances, base, "1m", [instrument_id], instrument_class="spot")

    driver, _ = manager._assemble_rule_paper_driver(1, instances, base, "1m", [instrument_id], instrument_class="swap")
    config = driver.kwargs["gateway_config"]
    assert config.api_key == ""
    assert config.testnet is True
    assert config.proxy == "http://proxy:7890"
    assert driver.kwargs["rest_bar_source"] is True
    assert driver.kwargs["futures"] is True
    assert driver.connect_calls == 0, "连接在线程内执行，避免阻塞异步启动请求"
    assert driver.added[0][2] is True

    default_driver, _ = manager._assemble_rule_paper_driver(1, instances, {}, "1m", [instrument_id])
    assert "gateway_config" not in default_driver.kwargs
    assert default_driver.connect_calls == 0

    spot_instances = {"BTCUSDT.BINANCE": _FakeStrategy("BTCUSDT.BINANCE")}
    with pytest.raises(ValueError, match="仅支持 USDT-M 永续"):
        manager._assemble_rule_paper_driver(1, spot_instances, base, "1m", ["BTCUSDT.BINANCE"], instrument_class="spot")


def test_worker_trading_config_paper_swap(monkeypatch):
    """新契约：paper 也显式记录 crypto/swap，不再依赖 spot 默认别名。"""
    import strategy.models  # 注册 Worker.strategy 的 ORM relationship
    from worker.models import Worker
    from worker.schemas import TradingConfig

    config = TradingConfig(
        asset_class="crypto",
        venue="BINANCE",
        instrument_class="swap",
        trading_mode="paper",
    )
    assert config.instrument_class == "swap"
    stored = Worker(id=1, name="default-market", strategy_id=1)
    stored.set_trading_config_dict(config.model_dump())
    worker = types.SimpleNamespace(
        id=1,
        name="default-market",
        strategy_id=1,
        exchange="binance",
        trading_mode="paper",
        strategy=types.SimpleNamespace(strategy_type="rule", name="dual_ma", parameters={}),
        get_trading_config_dict=stored.get_trading_config_dict,
        get_instrument_ids=lambda: ["BTCUSDT-PERP.BINANCE"],
        get_config_dict=lambda: {},
    )

    captured = {}
    manager = StrategyManager()
    monkeypatch.setattr(
        manager,
        "_assemble_rule_paper_driver",
        lambda *args, **kwargs: captured.update(instrument_class=kwargs["instrument_class"]) or (object(), False),
    )
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _FakeStrategy()),
    )
    monkeypatch.setattr(manager, "_anchor_missing_refs_with_spot", AsyncMock())
    monkeypatch.setattr(manager, "_persist_worker_price_plan", lambda *args: None)
    monkeypatch.setattr(manager, "_finalize_start", AsyncMock())

    class _ImmediateThread:
        def __init__(self, *args, **kwargs):
            self._args = kwargs.get("args", args)

        def start(self):
            self._args[-1]["status"] = "started"

        def is_alive(self):
            return False

    monkeypatch.setattr("worker.strategy_manager.threading.Thread", _ImmediateThread)
    assert asyncio.run(manager._do_start_strategy(1, worker)) is True
    assert captured["instrument_class"] == "swap"


def test_paper_gateway_connect_failure_marks_worker_error(monkeypatch):
    import worker.strategy_manager as manager_module

    class _ConnectFailDriver(_ReplayDriver):
        def __init__(self, stop_event):
            super().__init__(stop_event)
            self.shutdown_calls = 0

        def connect(self):
            raise RuntimeError("market WS unavailable")

        def shutdown(self):
            self.shutdown_calls += 1

    stop_event = threading.Event()
    driver = _ConnectFailDriver(stop_event)
    manager = StrategyManager()
    errors = []
    monkeypatch.setattr(manager, "_mark_rl_live_error", lambda worker_id, message: errors.append(message))
    monkeypatch.setattr(manager_module, "start_worker_log_sink", lambda worker_id, instrument_ids=None: None)

    manager._paper_thread_main(
        1,
        driver,
        "1m",
        ["BTCUSDT"],
        2,
        stop_event,
        gateway_enabled=True,
        instrument_ids=["BTCUSDT-PERP.BINANCE"],
    )

    assert any("market WS unavailable" in message for message in errors)
    assert driver.shutdown_calls == 1


@pytest.mark.asyncio
async def test_wait_for_paper_startup_failure_only_clears_same_generation():
    manager = StrategyManager()
    old_thread = threading.Thread(target=lambda: None)
    old_thread.start()
    old_thread.join()
    new_run = {"generation": "new", "thread": old_thread}
    manager._kernel_runs[1] = new_run
    old_run = {"generation": "old", "thread": old_thread}
    old_result = {"status": "failed", "error": "old connect failed"}

    with pytest.raises(RuntimeError, match="old connect failed"):
        await manager._wait_for_paper_startup(1, old_run, old_result)
    assert manager._kernel_runs[1] is new_run, "等待函数不得自行清理任何代际，清理由启动收口负责"

    current_run = {"generation": "current", "thread": old_thread}
    manager._kernel_runs[1] = current_run
    with pytest.raises(RuntimeError, match="current connect failed"):
        await manager._wait_for_paper_startup(1, current_run, {"status": "failed", "error": "current connect failed"})
    assert manager._kernel_runs[1] is current_run


@pytest.mark.asyncio
async def test_wait_for_paper_startup_success_keeps_run_entry():
    manager = StrategyManager()
    thread = threading.Thread(target=lambda: None)
    thread.start()
    thread.join()
    run = {"generation": "current", "thread": thread}
    manager._kernel_runs[1] = run

    await manager._wait_for_paper_startup(1, run, {"status": "started"})
    assert manager._kernel_runs[1] is run


@pytest.mark.asyncio
async def test_concurrent_start_is_excluded_before_driver_assembly(monkeypatch):
    """直调 _do_start_strategy 的测试自行持锁；公开 start_strategy 负责互斥。"""
    from worker.state import StrategyRuntime, strategy_registry

    manager = StrategyManager()
    first_assembly_started = threading.Event()
    release_first_assembly = threading.Event()

    def _hold_assembly(*args, **kwargs):
        first_assembly_started.set()
        # 同步等待发生在启动调用方的工作线程；事件循环仍可执行第二个启动任务。
        assert release_first_assembly.wait(timeout=5)
        raise RuntimeError("first assembly failed")

    monkeypatch.setattr(manager, "_assemble_rule_paper_driver", _hold_assembly)
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _FakeStrategy()),
    )
    monkeypatch.setattr(manager, "_anchor_missing_refs_with_spot", AsyncMock())
    monkeypatch.setattr(manager, "_persist_worker_price_plan", lambda *args: None)
    runtime = StrategyRuntime(worker_id=31, strategy_id=1, name="w31", status="starting")
    strategy_registry.register(runtime)
    worker = _startup_worker_stub(31)
    first_errors = []

    def _run_first_start():
        try:
            asyncio.run(manager._do_start_strategy(31, worker))
        except Exception as exc:  # 回传工作线程内的启动失败
            first_errors.append(exc)

    first_thread = threading.Thread(target=_run_first_start, daemon=True)
    first_thread.start()
    try:
        while not first_assembly_started.is_set():
            await asyncio.sleep(0.01)
        with pytest.raises(WorkerAlreadyRunningException):
            await manager._do_start_strategy(31, worker)
        release_first_assembly.set()
        await asyncio.to_thread(first_thread.join, 5)
        assert not first_thread.is_alive()
        assert len(first_errors) == 1 and "first assembly failed" in str(first_errors[0])
        assert 31 not in manager._kernel_runs
        assert not manager._start_locks[31].locked()
    finally:
        release_first_assembly.set()
        first_thread.join(timeout=5)
        strategy_registry.unregister(31)


@pytest.mark.asyncio
async def test_finalize_start_rejects_stale_generation():
    from worker.state import StrategyRuntime, strategy_registry

    manager = StrategyManager()
    runtime = StrategyRuntime(worker_id=32, strategy_id=1, name="w32", status="starting")
    strategy_registry.register(runtime)
    manager._kernel_runs[32] = {"generation": "current"}
    try:
        with pytest.raises(Exception, match="过期/已停止启动"):
            await manager._finalize_start(32, runtime, generation="stale")
        assert runtime.status == "starting"

        await manager._finalize_start(32, runtime, generation="current")
        assert runtime.status == "running"

        runtime.status = "starting"
        manager._kernel_runs[32]["stop_requested"] = True
        with pytest.raises(Exception, match="已停止启动"):
            await manager._finalize_start(32, runtime, generation="current")
        assert runtime.status == "starting"
    finally:
        manager._kernel_runs.pop(32, None)
        strategy_registry.unregister(32)


@pytest.mark.asyncio
async def test_full_start_failure_sets_error_and_clears_run(monkeypatch):
    """R3-F1：完整 start_strategy 失败不能被误判 stale 而停在 starting。"""
    from worker.state import StrategyRuntime, strategy_registry

    worker = _startup_worker_stub(33)
    manager = StrategyManager()
    runtime = StrategyRuntime(worker_id=33, strategy_id=1, name="w33", status="starting")
    strategy_registry.register(runtime)
    transitions = []

    class _FailThread:
        def __init__(self, *args, **kwargs):
            self._args = kwargs.get("args", args)

        def start(self):
            self._args[-1].update(status="failed", error="connect refused")

        def is_alive(self):
            return False

    monkeypatch.setattr("worker.strategy_manager.threading.Thread", _FailThread)
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _FakeStrategy()),
    )
    monkeypatch.setattr(manager, "_anchor_missing_refs_with_spot", AsyncMock())
    monkeypatch.setattr(manager, "_persist_worker_price_plan", lambda *args: None)
    monkeypatch.setattr(
        manager,
        "_assemble_rule_paper_driver",
        lambda *args, **kwargs: (types.SimpleNamespace(), False),
    )
    monkeypatch.setattr("worker.strategy_manager.crud.update_worker_status", lambda *a, **k: None)
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)

    class _DB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def commit(self):
            pass

    async def _transition(worker_id, status, **kwargs):
        transitions.append(status)
        return True

    monkeypatch.setattr("worker.strategy_manager.get_db_session", lambda: _DB())
    monkeypatch.setattr("worker.strategy_manager.crud.get_worker", lambda db, wid: worker)
    monkeypatch.setattr("worker.strategy_manager.worker_state_manager.transition", _transition)
    try:
        assert await manager.start_strategy(33) is False
        assert runtime.status == "error"
        assert 33 not in manager._kernel_runs
        assert transitions == ["starting", "error"]
    finally:
        strategy_registry.unregister(33)


@pytest.mark.asyncio
async def test_start_error_cleanup_is_exclusive_until_outer_finish(monkeypatch):
    """R3-F2：A 的延迟 error 收口未结束前，B 不得进入 starting 并被随后 error 覆盖。"""
    worker = _startup_worker_stub(34)
    manager = StrategyManager()
    error_entered = asyncio.Event()
    release_error = asyncio.Event()
    transitions = []
    do_start_calls = 0

    async def _do_start(*args, **kwargs):
        nonlocal do_start_calls
        do_start_calls += 1
        if do_start_calls == 1:
            raise RuntimeError("first failed")
        return True

    async def _transition(worker_id, status, **kwargs):
        transitions.append(status)
        if status == "error":
            error_entered.set()
            await release_error.wait()
        return True

    monkeypatch.setattr(manager, "_do_start_strategy_locked", _do_start)
    monkeypatch.setattr("worker.strategy_manager.worker_state_manager.transition", _transition)
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)

    class _DB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("worker.strategy_manager.get_db_session", lambda: _DB())
    monkeypatch.setattr("worker.strategy_manager.crud.get_worker", lambda db, wid: worker)
    first = asyncio.create_task(manager.start_strategy(34))
    await error_entered.wait()
    assert await manager.start_strategy(34) is False, "A 错误收口期间 B 必须被互斥拒绝"
    assert transitions == ["starting", "error"]
    release_error.set()
    assert await first is False
    assert await manager.start_strategy(34) is True
    assert transitions == ["starting", "error", "starting"]


@pytest.mark.asyncio
async def test_lifecycle_lock_cancel_does_not_leak(monkeypatch):
    manager = StrategyManager()
    lock = manager._rule_paper_start_lock(35)
    lock.acquire()

    task = asyncio.create_task(manager._acquire_lifecycle_lock(35, wait=True))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    lock.release()
    acquired = await asyncio.wait_for(manager._acquire_lifecycle_lock(35, wait=True), timeout=1)
    assert acquired is lock
    lock.release()


def _startup_worker_stub(worker_id: int):
    return types.SimpleNamespace(
        id=worker_id,
        name=f"w{worker_id}",
        strategy_id=1,
        exchange="binance",
        trading_mode="paper",
        strategy=types.SimpleNamespace(strategy_type="rule", name="dual_ma", parameters={}),
        get_trading_config_dict=lambda: {
            "asset_class": "crypto",
            "venue": "BINANCE",
            "instrument_class": "swap",
            "interval": "1m",
            "trading_mode": "paper",
        },
        get_instrument_ids=lambda: ["BTCUSDT-PERP.BINANCE"],
        get_config_dict=lambda: {},
    )


def test_replay_tick_interval_must_be_positive():
    assert _resolve_replay_tick_interval_s({}) is None
    assert _resolve_replay_tick_interval_s({"book_replay_path": "btc.jsonl"}) == 0.05
    assert (
        _resolve_replay_tick_interval_s({"book_replay_path": "btc.jsonl", "book_replay_tick_interval_ms": 250}) == 0.25
    )
    with pytest.raises(ValueError, match="book_replay_tick_interval_ms"):
        _resolve_replay_tick_interval_s({"book_replay_path": "btc.jsonl", "book_replay_tick_interval_ms": 0})


class _ReplayDriver:
    def __init__(self, stop_event):
        self.stop_event = stop_event
        self.ticks = 0
        self.connect_calls = 0

    def connect(self):
        self.connect_calls += 1

    def start(self):
        pass

    def tick(self):
        self.ticks += 1
        if self.ticks >= 3:
            self.stop_event.set()

    def snapshot(self):
        return {"equity": 10_000.0}


def test_replay_thread_ticks_between_bar_rounds(monkeypatch):
    import worker.strategy_manager as manager_module

    stop_event = threading.Event()
    driver = _ReplayDriver(stop_event)
    manager = StrategyManager()
    monkeypatch.setattr(manager, "_paper_pump_round", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager_module, "start_worker_log_sink", lambda worker_id, instrument_ids=None: None)
    monkeypatch.setattr(manager_module, "PaperTradeSync", lambda worker_id, instrument_ids=None: None)

    manager._paper_thread_main(
        1,
        driver,
        "1m",
        ["BTCUSDT"],
        2,
        stop_event,
        replay_tick_interval_s=0,
        instrument_ids=["BTCUSDT-PERP.BINANCE"],
    )

    assert driver.ticks >= 3


def test_gateway_thread_ticks_without_extra_rest_rounds(monkeypatch):
    import worker.strategy_manager as manager_module

    stop_event = threading.Event()
    driver = _ReplayDriver(stop_event)
    manager = StrategyManager()
    pump_rounds = []
    snapshots = []

    def fake_pump_round(*args, **kwargs):
        pump_rounds.append(args)

    monkeypatch.setattr(manager, "_paper_pump_round", fake_pump_round)
    monkeypatch.setattr(manager, "_push_kernel_snapshot", lambda *args: snapshots.append(args))
    monkeypatch.setattr(manager_module, "start_worker_log_sink", lambda worker_id, instrument_ids=None: None)
    monkeypatch.setattr(manager_module, "PaperTradeSync", lambda worker_id, instrument_ids=None: None)

    manager._paper_thread_main(
        1,
        driver,
        "1m",
        ["BTCUSDT"],
        2,
        stop_event,
        gateway_tick_interval_s=0,
        gateway_enabled=True,
        instrument_ids=["BTCUSDT-PERP.BINANCE"],
    )

    assert driver.ticks >= 3
    assert driver.connect_calls == 1
    assert len(pump_rounds) == 1, "等待期间不得新增 REST 泵轮"
    assert snapshots == [], "等待循环本身不得推送 snapshot；推送仍只在泵轮内发生"


def test_gateway_tick_interval_must_be_positive():
    from worker.strategy_manager import _resolve_positive_tick_interval_s

    assert _resolve_positive_tick_interval_s({}, "book_gateway_tick_interval_ms") == 0.05
    assert (
        _resolve_positive_tick_interval_s({"book_gateway_tick_interval_ms": 250}, "book_gateway_tick_interval_ms")
        == 0.25
    )
    with pytest.raises(ValueError, match="book_gateway_tick_interval_ms"):
        _resolve_positive_tick_interval_s({"book_gateway_tick_interval_ms": 0}, "book_gateway_tick_interval_ms")
