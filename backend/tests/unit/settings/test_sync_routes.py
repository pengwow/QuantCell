"""同步入口路由单测：统一分发 / 失败映射 / per-asset 状态输出。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Worker.relationship("Strategy") 是字符串引用，两个 mapper 模块都注册后 configure 才能通过
import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument
from services import instrument_sync as instrument_sync_module
from services.instrument_sync import InstrumentSyncManager, SyncStatus
from settings import routes


@pytest.fixture()
def manager(monkeypatch):
    mgr = InstrumentSyncManager()
    monkeypatch.setattr(instrument_sync_module, "instrument_sync_manager", mgr)
    # check_symbols_exist 走内存库，避免查到真实数据库影响断言
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine, tables=[CryptoInstrument.__table__, StockInstrument.__table__, FuturesInstrument.__table__]
    )
    monkeypatch.setattr(instrument_sync_module, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(instrument_sync_module, "init_database_config", lambda: None)
    return mgr


async def test_trigger_sync_symbols_dispatches_asset_class(monkeypatch, manager):
    seen: dict[str, str] = {}

    async def _fake(asset_class: str):
        seen["asset_class"] = asset_class
        return {"success": True, "message": "ok", "count": 3}

    monkeypatch.setattr(manager, "async_perform_sync", _fake)
    resp = await routes.trigger_sync_symbols(asset_class="futures")
    assert seen["asset_class"] == "futures"
    assert resp["code"] == 0 and resp["data"]["count"] == 3


async def test_trigger_sync_symbols_failure_maps_to_500(monkeypatch, manager):
    async def _fake(asset_class: str):
        return {"success": False, "message": "数据源异常，已重试 3 次"}

    monkeypatch.setattr(manager, "async_perform_sync", _fake)
    resp = await routes.trigger_sync_symbols(asset_class="stock")
    assert resp["code"] == 500
    assert "数据源异常" in resp["message"]


async def test_sync_status_returns_per_asset(manager):
    # manager 无公开 setter，直接置私有状态模拟"同步中"
    manager._states["stock"].status = SyncStatus.RUNNING
    # get_sync_status 是同步 def（走线程池避免阻塞事件循环），直接调用取返回值
    resp = routes.get_sync_status()
    data = resp["data"]
    assert set(data) == {"crypto", "stock", "futures"}
    assert data["stock"]["status"] == "running"
    assert data["crypto"]["status"] == "idle"
    assert data["crypto"]["has_symbols_data"] is False


async def test_health_check_reports_per_asset_sync_status(manager):
    # health_check 是同步 def（走线程池避免阻塞事件循环），直接调用取返回值
    resp = routes.health_check()
    assert set(resp["data"]["sync_status"]) == {"crypto", "stock", "futures"}
