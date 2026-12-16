"""驱动线程监督自愈稳定性测试（P0-2026-11-29）。

覆盖 worker 意外停止修复的三条核心保障：
1. connect 瞬时抖动（如 SYN 黑洞、15s 握手超时击落）→ 监督层退避自愈重连，
   运行态不丢失、不落终态，恢复后持续 tick；
2. 运行期整轮异常（start/tick 阶段抛错）→ 自愈重跑整轮后恢复；
3. 监护线程兜底扫描 `_sweep_dead_driver_threads`：仅「死线程 + 未请求停止 +
   状态 running」四条件齐备才落 error 清运行态，其余一律不动。

LiveDriver / 凭证 / DB / 状态广播全部进程内替换，不联网、不落真库。
退避常量按用例缩短，真实等待压缩到百毫秒级。
"""

import threading
import time
from pathlib import Path

import pytest


def _fake_strategy():
    """最小策略替身（与 test_rule_live_driver 同口径）：RustStrategyAdapter 构造期需要。"""
    from types import SimpleNamespace

    return SimpleNamespace(
        config=SimpleNamespace(name="dual_ma", instrument_id="BTCUSDT-PERP.BINANCE"),
        on_start=lambda ctx: None,
        on_bar=lambda bar, ctx: None,
    )


def _patch_infra(monkeypatch) -> list[tuple[int, str]]:
    """DB / 日志 / 状态广播全部 no-op 化，返回 transition 调用记录供断言。"""

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def commit(self):
            pass

    monkeypatch.setattr("worker.strategy_manager.get_db_session", lambda: _FakeSession())
    monkeypatch.setattr("worker.crud.update_worker_status", lambda *a, **k: None)
    monkeypatch.setattr("worker.strategy_manager.start_worker_log_sink", lambda *a, **k: None)
    monkeypatch.setattr("worker.strategy_manager.append_worker_error_log", lambda *a, **k: None)
    monkeypatch.setattr(
        "worker.strategy_manager.StrategyManager._build_live_trade_sync",
        staticmethod(lambda *a, **k: None),
    )
    # worker_state_manager.transition 会做 WS 广播 + DB 持久化，进程内替换为记录器
    from worker.worker_state import worker_state_manager

    transitions: list[tuple[int, str]] = []

    async def _fake_transition(worker_id, to_status, **kwargs):
        transitions.append((worker_id, to_status))
        return True

    monkeypatch.setattr(worker_state_manager, "transition", _fake_transition)
    return transitions


def _shrink_backoffs(monkeypatch, *, streak_limit: int = 3) -> None:
    """监督层退避常量按用例缩短：connect 1 次即上抛、自愈退避 20ms 起。"""
    import worker.strategy_manager as sm

    monkeypatch.setattr(sm, "_LIVE_CONNECT_ATTEMPTS", 1)
    monkeypatch.setattr(sm, "_LIVE_CONNECT_BACKOFF_S", 0.01)
    monkeypatch.setattr(sm, "_LIVE_SELFHEAL_STREAK_LIMIT", streak_limit)
    monkeypatch.setattr(sm, "_LIVE_SELFHEAL_BACKOFF_S", 0.02)


def _cleanup_kernel_run(mgr, worker_id: int) -> None:
    """测试兜底收线：停事件 + join，避免驱动线程悬挂污染同进程后续用例。"""
    live = mgr._kernel_runs.pop(worker_id, None)
    if live is not None:
        live["stop_event"].set()
        live["thread"].join(timeout=5)


def test_connect_flaky_self_heals_and_keeps_running(monkeypatch, tmp_path):
    """connect 瞬时抖动：监督层自愈重跑整轮，恢复后持续 tick 且运行态不丢失。"""
    axon_quant = pytest.importorskip("axon_quant")
    if not hasattr(axon_quant, "worker"):
        pytest.skip("axon_quant.worker 不可用")

    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    calls = {"connect": 0, "ticks": 0, "starts": []}
    stable_tick = threading.Event()

    class FlakyDriver:
        """第 1 次 connect 抛错（模拟 15s 握手超时击落），其余正常。"""

        def __init__(self, *args, **kwargs):
            pass

        def add_strategy(self, *a, **k):
            pass

        def connect(self):
            calls["connect"] += 1
            if calls["connect"] == 1:
                raise RuntimeError("transient network failure")

        def start(self, journal):
            calls["starts"].append(journal)
            Path(journal).write_text('{"seq": 1}\n', encoding="utf-8")

        def tick(self):
            calls["ticks"] += 1
            if calls["ticks"] >= 2:
                stable_tick.set()

        def shutdown(self):
            pass

    monkeypatch.setattr(axon_quant.worker, "LiveDriver", FlakyDriver)
    monkeypatch.setattr(
        "credentials.service.CredentialsService",
        lambda: type("C", (), {"get_credential_bundle": staticmethod(lambda name: ("k", "s", None))})(),
    )
    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_infra(monkeypatch)
    _shrink_backoffs(monkeypatch)

    mgr = StrategyManager(max_workers=1)
    runtime = StrategyRuntime(worker_id=31, strategy_id=0, name="stability-flaky", status="starting")
    strategy_registry.register(runtime)
    try:
        mgr.start_crypto_live(
            31,
            {"credentials_account": "acct-1"},
            {"BTCUSDT-PERP.BINANCE": _fake_strategy()},
            "1h",
            ["BTCUSDT-PERP.BINANCE"],
            "binance",
            "swap",
        )
        # 第 1 轮 connect 失败 → 20ms 退避 → 第 2 轮成功并持续 tick（远小于 5s）
        assert stable_tick.wait(timeout=5), "connect 抖动后应在退避一拍内自愈并恢复 tick"
        assert calls["connect"] == 2, "第 1 轮 connect 失败 + 自愈重跑共 2 次"
        assert len(calls["starts"]) == 1, "自愈重跑走全新 start（首轮未落 journal）"
        assert calls["ticks"] >= 2, "恢复后 tick 循环持续运行"
        assert 31 in mgr._kernel_runs, "瞬时抖动自愈不得清空运行态"
        assert runtime.status != "error", "瞬时抖动不得落 error 终态"
        live_thread = mgr._kernel_runs[31]["thread"]
        assert live_thread.is_alive(), "驱动线程应保持存活"
    finally:
        _cleanup_kernel_run(mgr, 31)
        strategy_registry.unregister(31)


def test_runtime_crash_self_heals_to_next_round(monkeypatch, tmp_path):
    """运行期整轮异常（start 抛错）：自愈重跑整轮 → 第二轮成功进入 tick。"""
    axon_quant = pytest.importorskip("axon_quant")
    if not hasattr(axon_quant, "worker"):
        pytest.skip("axon_quant.worker 不可用")

    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    class CrashOnceDriver:
        """connect 恒通；start 第 1 次抛错（模拟启动期故障），第 2 次成功。"""

        def __init__(self):
            self.connects = 0
            self.starts = 0
            self.ticks = 0

        def add_strategy(self, *a, **k):
            pass

        def connect(self):
            self.connects += 1

        def start(self, journal):
            self.starts += 1
            if self.starts == 1:
                raise RuntimeError("boom during start")
            Path(journal).write_text('{"seq": 1}\n', encoding="utf-8")

        def tick(self):
            self.ticks += 1

        def shutdown(self):
            pass

    driver_holder: dict[str, CrashOnceDriver] = {}

    def _make_driver(*args, **kwargs):
        driver_holder["d"] = CrashOnceDriver()
        return driver_holder["d"]

    monkeypatch.setattr(axon_quant.worker, "LiveDriver", _make_driver)
    monkeypatch.setattr(
        "credentials.service.CredentialsService",
        lambda: type("C", (), {"get_credential_bundle": staticmethod(lambda name: ("k", "s", None))})(),
    )
    monkeypatch.setenv("QUANTCELL_DATA_DIR", str(tmp_path))
    _patch_infra(monkeypatch)
    _shrink_backoffs(monkeypatch)

    mgr = StrategyManager(max_workers=1)
    runtime = StrategyRuntime(worker_id=32, strategy_id=0, name="stability-crash", status="starting")
    strategy_registry.register(runtime)
    try:
        mgr.start_crypto_live(
            32,
            {"credentials_account": "acct-1"},
            {"BTCUSDT-PERP.BINANCE": _fake_strategy()},
            "1h",
            ["BTCUSDT-PERP.BINANCE"],
            "binance",
            "swap",
        )
        driver = driver_holder["d"]
        deadline = time.time() + 5
        while time.time() < deadline and driver.ticks < 2:
            time.sleep(0.02)
        assert driver.starts == 2, f"start 第 1 次抛错后自愈应重跑整轮，实际 {driver.starts} 次"
        assert driver.connects == 2, "自愈重跑整轮需重新 connect"
        assert driver.ticks >= 2, "第二轮应成功进入并持续 tick"
        assert 32 in mgr._kernel_runs and runtime.status != "error", "自愈成功不得落终态"
    finally:
        _cleanup_kernel_run(mgr, 32)
        strategy_registry.unregister(32)


def test_monitor_sweep_only_touched_zombie_states(monkeypatch):
    """监护兜底扫描：四条件齐备才落 error 清运行态，healthy/停止中/非 running 一律不动。"""
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    _patch_infra(monkeypatch)
    _shrink_backoffs(monkeypatch)
    mgr = StrategyManager(max_workers=1)

    def _dead_thread() -> threading.Thread:
        t = threading.Thread(target=lambda: None, daemon=True)
        t.start()
        t.join()
        return t

    # A：僵尸态（死线程 + 未请求停止 + running）→ 唯一应被兜底清理的形态
    runtime_a = StrategyRuntime(worker_id=41, strategy_id=0, name="sweep-a", status="running")
    strategy_registry.register(runtime_a)
    mgr._kernel_runs[41] = {"thread": _dead_thread(), "stop_event": threading.Event()}

    # B：线程活着（正常运行）→ 不动
    alive = threading.Thread(target=time.sleep, args=(60,), daemon=True)
    alive.start()
    runtime_b = StrategyRuntime(worker_id=42, strategy_id=0, name="sweep-b", status="running")
    strategy_registry.register(runtime_b)
    mgr._kernel_runs[42] = {"thread": alive, "stop_event": threading.Event()}

    # C：死线程但 stop_event 已设（stop_strategy 流程进行中，join 会收口）→ 不动
    runtime_c = StrategyRuntime(worker_id=43, strategy_id=0, name="sweep-c", status="running")
    strategy_registry.register(runtime_c)
    ev_c = threading.Event()
    ev_c.set()
    mgr._kernel_runs[43] = {"thread": _dead_thread(), "stop_event": ev_c}

    # D：死线程但状态非 running（已有人落账，如 starting/error）→ 不动
    runtime_d = StrategyRuntime(worker_id=44, strategy_id=0, name="sweep-d", status="starting")
    strategy_registry.register(runtime_d)
    mgr._kernel_runs[44] = {"thread": _dead_thread(), "stop_event": threading.Event()}

    try:
        mgr._sweep_dead_driver_threads()

        assert 41 not in mgr._kernel_runs, "僵尸态必须被兜底清理"
        assert runtime_a.status == "error", "僵尸态必须落 error 终态供前端可见"
        assert runtime_a.error_message and "意外退出" in runtime_a.error_message

        assert 42 in mgr._kernel_runs and runtime_b.status == "running", "存活线程不得误清"
        assert 43 in mgr._kernel_runs and runtime_c.status == "running", "停止中流程不得误清"
        assert 44 in mgr._kernel_runs and runtime_d.status == "starting", "非 running 状态不得误清"
    finally:
        for wid in (41, 42, 43, 44):
            run = mgr._kernel_runs.pop(wid, None)
            if run is not None and run.get("stop_event") is not None:
                run["stop_event"].set()
            strategy_registry.unregister(wid)


def test_monitor_sweep_does_not_delete_replacement_generation(monkeypatch):
    """R5-F2：扫描快照是旧 run，但锁内发现已是新 run 时不得落 error/pop。"""
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import StrategyManager

    _patch_infra(monkeypatch)
    manager = StrategyManager()
    dead = threading.Thread(target=lambda: None, daemon=True)
    dead.start()
    dead.join()
    replacement = {"generation": "B", "thread": dead, "stop_event": threading.Event()}
    runtime = StrategyRuntime(worker_id=45, strategy_id=0, name="w45", status="running")
    strategy_registry.register(runtime)
    manager._kernel_runs[45] = replacement

    # 让扫描开始时拿到的 run 快照与当前字典不同，模拟旧扫描在锁外等待后换代。
    class _Runs(dict):
        def items(self):
            return iter([(45, {"generation": "A", "thread": dead, "stop_event": threading.Event()})])

    monkeypatch.setattr(manager, "_kernel_runs", _Runs({45: replacement}))
    try:
        manager._sweep_dead_driver_threads()
        assert manager._kernel_runs[45] is replacement
        assert runtime.status == "running"
    finally:
        manager._kernel_runs.clear()
        strategy_registry.unregister(45)
