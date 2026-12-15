"""POST /data/download 的美股分派与任务停止单测。"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import strategy.models
import worker.models
from collector.api import data as data_api
from collector.db.database import Base
from collector.db.instrument_catalog import ensure_instrument_view
from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument
from collector.schemas.data import DownloadCryptoRequest
from collector.services import stock_coverage_service, us_collection


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[CryptoInstrument.__table__, StockInstrument.__table__, FuturesInstrument.__table__],
    )
    with engine.begin() as connection:
        ensure_instrument_view(connection)
    session = sessionmaker(bind=engine)()
    session.add_all(
        [
            StockInstrument(
                instrument_id="600519.XSHG",
                asset_class="stock",
                instrument_class="equity",
                venue="XSHG",
                raw_symbol="600519",
                name="贵州茅台",
                status="active",
                board="主板",
                lot_size=100,
                currency="CNY",
                listed_at=date(2001, 8, 27),
            ),
            StockInstrument(
                instrument_id="AAPL.XNAS",
                asset_class="stock",
                instrument_class="equity",
                venue="XNAS",
                raw_symbol="AAPL",
                name="Apple Inc.",
                status="active",
                lot_size=1,
                currency="USD",
            ),
            StockInstrument(
                instrument_id="MSFT.XNYS",
                asset_class="stock",
                instrument_class="equity",
                venue="XNYS",
                raw_symbol="MSFT",
                name="Microsoft Corporation",
                status="active",
                lot_size=1,
                currency="USD",
            ),
        ]
    )
    session.commit()
    yield session
    session.close()


@pytest.fixture()
def captured_us(monkeypatch):
    """打桩美股任务创建/执行，记录分派参数。"""
    captured: dict = {}

    def _fake_create(*, symbols, venue):
        captured["symbols"] = list(symbols)
        captured["venue"] = venue
        return "task-us"

    def _fake_run(task_id, symbols):
        captured["run"] = (task_id, list(symbols))

    monkeypatch.setattr(us_collection, "create_us_collection_task", _fake_create)
    monkeypatch.setattr(us_collection, "run_us_daily_collection", _fake_run)
    return captured


def _request(**overrides) -> DownloadCryptoRequest:
    payload = {"instrument_ids": ["AAPL.XNAS"], "interval": ["1d"], **overrides}
    return DownloadCryptoRequest(**payload)


def test_us_creates_task_and_registers_runner(db, captured_us):
    background = BackgroundTasks()
    result = data_api.download_data(_request(), background, db)
    assert result.data["task_id"] == "task-us"
    assert result.data["venue"] == "XNAS"
    assert captured_us["symbols"] == ["AAPL.XNAS"]
    task = background.tasks[0]
    assert task.args == ("task-us", ["AAPL.XNAS"])


def test_us_default_mode_is_treated_as_full(db, captured_us):
    """schema 默认 mode=inc 是 crypto 语义；未显式传 mode 的美股请求按 full 处理。"""
    data_api.download_data(_request(), BackgroundTasks(), db)
    assert captured_us["symbols"] == ["AAPL.XNAS"]


def test_us_rejects_explicit_inc(db, captured_us):
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_request(mode="inc"), BackgroundTasks(), db)
    assert exc.value.status_code == 400
    assert "us_collection_full_only" in exc.value.detail
    assert "symbols" not in captured_us


def test_us_rejects_time_window(db, captured_us):
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_request(start="2025-01-01", end="2025-01-31"), BackgroundTasks(), db)
    assert exc.value.status_code == 400
    assert "us_collection_full_only" in exc.value.detail


def test_mixed_cn_a_and_us_rejected(db, captured_us):
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_request(instrument_ids=["600519.XSHG", "AAPL.XNAS"]), BackgroundTasks(), db)
    assert exc.value.status_code == 422
    assert "mixed_stock_market" in exc.value.detail


def test_two_us_venues_share_one_task(db, captured_us):
    """XNYS + XNAS 同一数据源，允许进同一任务；venue 记 None（非单市场）。"""
    data_api.download_data(_request(instrument_ids=["AAPL.XNAS", "MSFT.XNYS"]), BackgroundTasks(), db)
    assert captured_us["venue"] is None
    assert captured_us["symbols"] == ["AAPL.XNAS", "MSFT.XNYS"]


def test_scope_market_expands_directory(db, captured_us, monkeypatch):
    monkeypatch.setattr(stock_coverage_service, "get_collected_ids", lambda market: {"AAPL.XNAS"})
    request = DownloadCryptoRequest(scope="market", market="us", interval=["1d"], only_missing=True)
    data_api.download_data(request, BackgroundTasks(), db)
    # 只展开未采集：AAPL 已有文件被跳过
    assert captured_us["symbols"] == ["MSFT.XNYS"]


def test_scope_market_nothing_to_do(db, captured_us, monkeypatch):
    monkeypatch.setattr(stock_coverage_service, "get_collected_ids", lambda market: {"AAPL.XNAS", "MSFT.XNYS"})
    request = DownloadCryptoRequest(scope="market", market="us", interval=["1d"], only_missing=True)
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(request, BackgroundTasks(), db)
    assert exc.value.status_code == 400
    assert "us_collection_nothing_to_do" in exc.value.detail


def test_cancel_running_task(monkeypatch):
    from collector.utils import task_manager as tm_module

    class _FakeManager:
        def __init__(self):
            self.tasks = {"task-9": {"task_id": "task-9", "status": tm_module.TaskStatus.RUNNING}}
            self.cancelled: list[str] = []

        def get_task(self, task_id):
            return self.tasks.get(task_id)

        def request_cancel(self, task_id):
            self.cancelled.append(task_id)
            return True

    fake = _FakeManager()
    monkeypatch.setattr(tm_module, "task_manager", fake)
    result = data_api.cancel_task("task-9")
    assert result.code == 0
    assert fake.cancelled == ["task-9"]


def test_cancel_missing_task_404(monkeypatch):
    from collector.utils import task_manager as tm_module

    class _FakeManager:
        def get_task(self, task_id):
            return None

        def request_cancel(self, task_id):
            return False

    monkeypatch.setattr(tm_module, "task_manager", _FakeManager())
    with pytest.raises(HTTPException) as exc:
        data_api.cancel_task("missing")
    assert exc.value.status_code == 404


def test_cancel_non_running_returns_code1(monkeypatch):
    from collector.utils import task_manager as tm_module

    class _FakeManager:
        def get_task(self, task_id):
            return {"task_id": task_id, "status": tm_module.TaskStatus.COMPLETED}

        def request_cancel(self, task_id):
            raise AssertionError("非运行中任务不应登记取消")

    monkeypatch.setattr(tm_module, "task_manager", _FakeManager())
    result = data_api.cancel_task("task-done")
    assert result.code == 1
