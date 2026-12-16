"""统一采集入口 POST /data/download：按标的目录反解 asset_class 后路由。"""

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


@pytest.fixture()
def db():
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
            CryptoInstrument(
                instrument_id="BTCUSDT.BINANCE",
                asset_class="crypto",
                instrument_class="spot",
                venue="BINANCE",
                raw_symbol="BTCUSDT",
                name="BTC/USDT",
                status="active",
            ),
            CryptoInstrument(
                instrument_id="BTCUSDT.OKX",
                asset_class="crypto",
                instrument_class="spot",
                venue="OKX",
                raw_symbol="BTCUSDT",
                name="BTC/USDT",
                status="active",
            ),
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
            FuturesInstrument(
                instrument_id="IF2601.CFFEX",
                asset_class="futures",
                instrument_class="futures",
                venue="CFFEX",
                raw_symbol="IF2601",
                name="沪深300 2601",
                status="active",
            ),
        ]
    )
    session.commit()
    yield session
    session.close()


def _request(**overrides) -> DownloadCryptoRequest:
    payload = {"instrument_ids": ["BTCUSDT.BINANCE"], "interval": ["15m"], **overrides}
    return DownloadCryptoRequest(**payload)


def test_futures_delegates_to_futures_adapter(db, monkeypatch):
    """CFFEX 期货采集走 futures_collection：任务参数带资产/市场口径，区间必填。"""
    called = {"crypto": 0}

    def _boom(*_args, **_kwargs):
        called["crypto"] += 1
        raise AssertionError("期货标的不能落到加密下载路径")

    monkeypatch.setattr(data_api, "_start_crypto_download", _boom)

    from collector.services import futures_collection

    captured = {}

    def _fake_create(*, symbols, start, end):
        captured["symbols"] = symbols
        return "task-futures"

    def _fake_run(task_id, symbols, start, end):
        captured["run"] = (task_id, symbols, start, end)

    monkeypatch.setattr(futures_collection, "create_futures_collection_task", _fake_create)
    monkeypatch.setattr(futures_collection, "run_futures_daily_collection", _fake_run)

    background = BackgroundTasks()
    result = data_api.download_data(
        _request(instrument_ids=["IF2601.CFFEX"], interval=["1d"], start="2025-12-01", end="2025-12-19"),
        background,
        db,
    )
    assert result.data == {"task_id": "task-futures", "asset_class": "futures", "market": "cffex_if"}
    assert captured["symbols"] == ["IF2601.CFFEX"]
    task = background.tasks[0]
    assert task.func is _fake_run
    assert task.args == ("task-futures", ["IF2601.CFFEX"], "2025-12-01", "2025-12-19")
    assert called["crypto"] == 0


def test_futures_rejects_unsupported_interval_and_kind(db):
    for overrides in ({"interval": ["1m"]}, {"data_type": "aggTrades", "interval": []}):
        with pytest.raises(HTTPException) as exc:
            data_api.download_data(
                _request(
                    instrument_ids=["IF2601.CFFEX"],
                    start="2025-12-01",
                    end="2025-12-19",
                    **overrides,
                ),
                BackgroundTasks(),
                db,
            )
        assert exc.value.status_code == 400


def test_futures_requires_date_range(db):
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_request(instrument_ids=["IF2601.CFFEX"], interval=["1d"]), BackgroundTasks(), db)
    assert exc.value.status_code == 400
    assert "start" in exc.value.detail


def test_unknown_instrument_returns_422(db):
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_request(instrument_ids=["NOPE.BINANCE"]), BackgroundTasks(), db)
    assert exc.value.status_code == 422
    assert "instrument_not_found" in exc.value.detail


def test_legacy_field_rejected_before_routing(db):
    with pytest.raises(ValueError):
        DownloadCryptoRequest(symbols=["BTCUSDT"], exchange="binance", interval=["15m"])


def test_crypto_delegates_to_crypto_path(db, monkeypatch):
    seen = {}

    def _fake(request, items, background_tasks):
        seen["instrument_ids"] = [item.instrument_id for item in items]
        seen["background"] = isinstance(background_tasks, BackgroundTasks)
        return {"code": 0, "message": "ok", "data": {"task_id": "t-1"}}

    monkeypatch.setattr(data_api, "_start_crypto_download", _fake)
    result = data_api.download_data(_request(), BackgroundTasks(), db)
    assert result["data"]["task_id"] == "t-1"
    assert seen == {"instrument_ids": ["BTCUSDT.BINANCE"], "background": True}


def test_stock_branch_receives_instrument_ids(db, monkeypatch):
    from collector.services import stock_collection

    captured = {}

    def _fake_create(*, symbols, start, end):
        captured["symbols"] = symbols
        return "task-stock"

    def _fake_run(task_id, symbols, start, end):
        captured["run"] = (task_id, symbols)

    monkeypatch.setattr(stock_collection, "create_stock_collection_task", _fake_create)
    monkeypatch.setattr(stock_collection, "run_stock_daily_collection", _fake_run)

    background = BackgroundTasks()
    result = data_api.download_data(
        _request(instrument_ids=["600519.XSHG"], interval=["1d"], start="2025-01-01", end="2025-01-31"),
        background,
        db,
    )
    assert result.data == {"task_id": "task-stock", "asset_class": "stock"}
    assert captured["symbols"] == ["600519.XSHG"]
    # 后台任务只在响应后执行；这里只断言已登记、参数是完整 ID
    task = background.tasks[0]
    assert task.func is _fake_run
    assert task.args == ("task-stock", ["600519.XSHG"], "2025-01-01", "2025-01-31")


def test_task_params_carry_identity(db, monkeypatch):
    """任务落库参数：身份是 instrument_ids，symbols 只作展示，exchange 不再写。"""
    from collector.services import data_service as svc_mod
    from collector.services.instrument_resolver import resolve_collection_instruments

    captured = {}

    class _FakeTaskManager:
        def create_task(self, task_type, **kwargs):
            captured["task_type"] = task_type
            captured["kwargs"] = kwargs
            return "task-1"

    monkeypatch.setattr(svc_mod, "task_manager", _FakeTaskManager())
    service = svc_mod.DataService.__new__(svc_mod.DataService)
    items = resolve_collection_instruments(db, ["BTCUSDT.BINANCE", "BTCUSDT.OKX"])
    service.create_download_task(_request(instrument_ids=["BTCUSDT.BINANCE", "BTCUSDT.OKX"]), items)

    params = captured["kwargs"]
    assert params["asset_class"] == "crypto"
    assert params["data_type"] == "kline"
    assert params["instrument_ids"] == ["BTCUSDT.BINANCE", "BTCUSDT.OKX"]
    assert params["venues"] == ["BINANCE", "OKX"]
    assert "exchange" not in params
    assert "candle_type" not in params


def test_stock_rejects_unsupported_interval_and_kind(db):
    for overrides in ({"interval": ["1m"]}, {"data_type": "aggTrades", "interval": []}):
        with pytest.raises(HTTPException) as exc:
            data_api.download_data(
                _request(
                    instrument_ids=["600519.XSHG"],
                    start="2025-01-01",
                    end="2025-01-31",
                    **overrides,
                ),
                BackgroundTasks(),
                db,
            )
        assert exc.value.status_code == 400


def test_stock_requires_date_range(db):
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_request(instrument_ids=["600519.XSHG"], interval=["1d"]), BackgroundTasks(), db)
    assert exc.value.status_code == 400
    assert "start" in exc.value.detail
