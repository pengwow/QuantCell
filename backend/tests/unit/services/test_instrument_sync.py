"""标的目录同步管理器单测：分发路由 / per-asset 互斥 / 重试 / 缺失检查 / 定时 job。"""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Worker.relationship("Strategy") 是字符串引用，两个 mapper 模块都注册后 configure 才能通过
import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument
from services import instrument_sync
from services.instrument_sync import InstrumentSyncManager, SyncStatus, sync_missing_asset_classes


@pytest.fixture()
def manager():
    return InstrumentSyncManager()


@pytest.fixture()
def memory_db(monkeypatch):
    """把 SessionLocal 换成内存库，避免碰真实数据库。"""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine, tables=[CryptoInstrument.__table__, StockInstrument.__table__, FuturesInstrument.__table__]
    )
    session_factory = sessionmaker(bind=engine)
    monkeypatch.setattr(instrument_sync, "SessionLocal", session_factory)
    monkeypatch.setattr(instrument_sync, "init_database_config", lambda: None)
    return session_factory


def test_sync_targets_cover_stock_markets():
    assert instrument_sync.SYNC_TARGETS == ("crypto", "stock:cn_a", "stock:us", "futures")


def test_resolve_target_defaults_stock_to_cn_a():
    assert instrument_sync.resolve_target("stock") == "stock:cn_a"
    assert instrument_sync.resolve_target("stock", "us") == "stock:us"
    with pytest.raises(ValueError, match="不支持 market"):
        instrument_sync.resolve_target("futures", "us")
    with pytest.raises(ValueError, match="未知股票市场"):
        instrument_sync.resolve_target("stock", "hk")


def test_dispatch_routes_each_asset_class(manager, monkeypatch, memory_db):
    calls: list[str] = []
    monkeypatch.setattr(
        instrument_sync,
        "sync_crypto_symbols",
        lambda **kw: (calls.append("crypto"), {"success": True, "message": "ok"})[1],
    )
    monkeypatch.setattr(
        instrument_sync,
        "sync_stock",
        lambda db, market="cn_a": (calls.append(f"stock:{market}"), {"success": True, "message": "ok"})[1],
    )
    monkeypatch.setattr(
        instrument_sync, "sync_futures", lambda db: (calls.append("futures"), {"success": True, "message": "ok"})[1]
    )
    for target in ("crypto", "stock:cn_a", "futures"):
        assert manager.perform_sync(target)["success"]
    # stock 的市场必须透传给 sync_stock，不能统一落成默认 A 股
    assert calls == ["crypto", "stock:cn_a", "futures"]
    # 每个目标成功后状态独立记录
    assert manager.status("stock:cn_a") is SyncStatus.SUCCESS
    assert manager.last_sync_time("crypto") is not None


def test_stock_markets_are_isolated(manager, monkeypatch, memory_db):
    calls: list[str] = []
    monkeypatch.setattr(
        instrument_sync, "sync_stock", lambda db, market="cn_a": (calls.append(market), {"success": True})[1]
    )
    assert manager.perform_sync("stock:us")["success"]
    assert manager.perform_sync("stock:cn_a")["success"]
    assert calls == ["us", "cn_a"]
    # 两个市场各自独立记状态，互不覆盖
    assert manager.status("stock:us") is SyncStatus.SUCCESS
    assert manager.status("stock:cn_a") is SyncStatus.SUCCESS


def test_unknown_asset_class_rejected(manager):
    with pytest.raises(ValueError, match="未知同步目标"):
        manager.perform_sync("bond")


def test_same_asset_concurrent_trigger_skipped_others_parallel(manager, monkeypatch, memory_db):
    monkeypatch.setattr(instrument_sync, "sync_stock", lambda db, market="cn_a": {"success": True, "message": "ok"})
    # 直接把 stock:cn_a 状态置为运行中，模拟另一线程正在同步（不要持锁再调 perform_sync，Lock 不可重入会死锁）
    manager._states["stock:cn_a"].status = SyncStatus.RUNNING
    result = manager.perform_sync("stock:cn_a")
    assert result == {"success": False, "message": "stock:cn_a 同步任务已在运行中"}
    # stock:cn_a 被拒的同时 crypto 与另一个市场都不受影响
    assert manager.is_syncing("crypto") is False
    assert manager.is_syncing("stock:us") is False
    manager._states["stock:cn_a"].status = SyncStatus.IDLE  # 还原，避免影响后续用例


def test_retry_then_failed_state(manager, monkeypatch, memory_db):
    attempts = {"n": 0}

    def _always_fail(db, market="cn_a"):
        attempts["n"] += 1
        return {"success": False, "message": "数据源挂了"}

    monkeypatch.setattr(instrument_sync, "sync_stock", _always_fail)
    manager._max_retries = 2  # 测试里缩短重试，避免 sleep 拖过 30s timeout
    result = manager.perform_sync("stock:cn_a")
    assert result["success"] is False and attempts["n"] == 2
    assert manager.status("stock:cn_a") is SyncStatus.FAILED
    assert manager.consecutive_failures("stock:cn_a") == 1
    # 失败后再次成功要清零连续失败
    monkeypatch.setattr(instrument_sync, "sync_stock", lambda db, market="cn_a": {"success": True, "message": "ok"})
    manager.perform_sync("stock:cn_a")
    assert manager.consecutive_failures("stock:cn_a") == 0


def test_sync_exception_retries_then_failed(manager, monkeypatch, memory_db):
    """_sync_once 抛异常的重试路径：异常被捕获、重试耗尽后落 FAILED 并计数。"""
    calls = {"n": 0}

    def _boom(db, market="cn_a"):
        calls["n"] += 1
        raise RuntimeError("db down")

    monkeypatch.setattr(instrument_sync, "sync_stock", _boom)
    manager._max_retries = 2  # 缩短重试，避免 sleep 拖过 30s timeout
    result = manager.perform_sync("stock:cn_a")
    assert result["success"] is False and calls["n"] == 2
    assert manager.status("stock:cn_a") is SyncStatus.FAILED
    assert manager.consecutive_failures("stock:cn_a") == 1
    assert "db down" in result["message"]


def test_alert_when_consecutive_failures_hit_threshold(manager, monkeypatch, memory_db):
    """连续失败达到阈值 3 时触发告警。"""
    monkeypatch.setattr(
        instrument_sync, "sync_stock", lambda db, market="cn_a": {"success": False, "message": "数据源挂了"}
    )
    manager._max_retries = 1  # 直接失败，不重试也就不会 sleep
    manager._states["stock:cn_a"].consecutive_failures = 2  # 预置到阈值前一次
    alerts: list[str] = []
    monkeypatch.setattr(manager, "_send_alert", alerts.append)
    manager.perform_sync("stock:cn_a")
    assert manager.consecutive_failures("stock:cn_a") == 3
    assert len(alerts) == 1 and "连续失败 3 次" in alerts[0]


def test_heterogeneous_assets_sync_in_parallel(manager, monkeypatch, memory_db):
    """异类并行锁粒度守护：stock 同步阻塞期间 crypto 必须能立即完成。

    若有人把 per-target 锁改成全局锁，crypto 线程会等 stock 结束才拿到锁 → join 超时变红。
    """
    entered = threading.Event()  # stock 已进入同步实现
    release = threading.Event()  # 放行 stock 的阻塞

    def _blocking_stock(db, market="cn_a"):
        entered.set()
        release.wait(timeout=10)  # 超时兜底：断言失败也不会挂死测试
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(instrument_sync, "sync_stock", _blocking_stock)
    monkeypatch.setattr(instrument_sync, "sync_crypto_symbols", lambda **kw: {"success": True, "message": "ok"})

    results: dict[str, dict] = {}

    stock_thread = threading.Thread(target=lambda: results.__setitem__("stock", manager.perform_sync("stock:cn_a")))
    stock_thread.start()
    assert entered.wait(timeout=5), "stock 线程未进入同步实现"

    # stock 阻塞期间：异类 crypto 独立推进（用线程 + 超时，锁退化为全局时表现为超时而非挂死）
    crypto_thread = threading.Thread(target=lambda: results.__setitem__("crypto", manager.perform_sync("crypto")))
    crypto_thread.start()
    crypto_thread.join(timeout=5)
    assert not crypto_thread.is_alive(), "stock 同步期间 crypto 被阻塞（锁粒度疑似退化为全局锁）"
    assert results["crypto"]["success"] is True
    assert manager.is_syncing("stock:cn_a") is True  # 阻塞期间 stock 仍在跑
    assert manager.is_syncing("crypto") is False

    release.set()
    stock_thread.join(timeout=10)
    assert not stock_thread.is_alive()
    assert results["stock"]["success"] is True
    assert manager.is_syncing("stock:cn_a") is False
    assert manager.status("stock:cn_a") is SyncStatus.SUCCESS
    assert manager.status("crypto") is SyncStatus.SUCCESS


def test_check_symbols_exist_per_target(manager, memory_db):
    """stock 的两个市场按 venue 拆开统计，互不串、也不串到 crypto/futures。"""
    session = memory_db()
    assert manager.check_symbols_exist("crypto") is False
    assert manager.check_symbols_exist("stock:cn_a") is False
    assert manager.check_symbols_exist("stock:us") is False
    session.add(
        StockInstrument(
            instrument_id="600519.XSHG",
            asset_class="stock",
            instrument_class="equity",
            venue="XSHG",
            raw_symbol="600519",
            name="贵州茅台",
            status="active",
            lot_size=100,
            currency="CNY",
        )
    )
    session.commit()
    session.close()
    assert manager.check_symbols_exist("stock:cn_a") is True
    assert manager.check_symbols_exist("stock:us") is False  # 只有美股行才算美股目录
    assert manager.check_symbols_exist("futures") is False

    # 换成只有美股行的库：cn_a 必须回到 False，证明两个市场的统计口径真的分开
    session = memory_db()
    session.query(StockInstrument).delete()
    session.add(
        StockInstrument(
            instrument_id="AAPL.XNAS",
            asset_class="stock",
            instrument_class="equity",
            venue="XNAS",
            raw_symbol="AAPL",
            name="Apple",
            status="active",
            lot_size=1,
            currency="USD",
        )
    )
    session.commit()
    session.close()
    assert manager.check_symbols_exist("stock:us") is True
    assert manager.check_symbols_exist("stock:cn_a") is False


@pytest.mark.asyncio
async def test_sync_missing_asset_classes_only_syncs_empty(manager, monkeypatch, memory_db):
    session = memory_db()
    session.add(
        CryptoInstrument(
            instrument_id="BTCUSDT.BINANCE",
            asset_class="crypto",
            instrument_class="spot",
            venue="BINANCE",
            raw_symbol="BTC/USDT",
            name="BTC/USDT",
            status="active",
            base="BTC",
            quote="USDT",
            precision="{}",
            limits="{}",
        )
    )
    session.commit()
    session.close()
    calls: list[str] = []

    async def _fake(target: str):
        calls.append(target)
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(manager, "async_perform_sync", _fake)
    monkeypatch.setattr(instrument_sync, "instrument_sync_manager", manager)
    synced = await sync_missing_asset_classes()
    # crypto 有数据跳过，两个股票市场 + futures 空表被同步
    assert calls == ["stock:cn_a", "stock:us", "futures"]
    assert synced == ["stock:cn_a", "stock:us", "futures"]


def test_run_instrument_sync_job_iterates_all(monkeypatch, memory_db):
    """scheduler 的定时 job 体：按目标键依次执行，单个被跳过/失败不影响其他目标。"""
    from core import scheduler

    calls: list[str] = []

    def _perform(target: str):
        calls.append(target)
        return {"success": target != "stock:us", "message": "m"}

    monkeypatch.setattr(scheduler.instrument_sync_manager, "is_syncing", lambda target: target == "crypto")
    monkeypatch.setattr(scheduler.instrument_sync_manager, "perform_sync", _perform)
    summary = scheduler.run_instrument_sync_job()
    # crypto 正在手动同步被跳过，其余目标照常执行；stock:us 失败只记在自己的结果里
    assert calls == ["stock:cn_a", "stock:us", "futures"]
    assert summary == {"stock:cn_a": True, "stock:us": False, "futures": True}
