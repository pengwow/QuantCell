"""期货读侧：/data/klines、归档四端点、质量路由、覆盖率端点（全部读 parquet）。"""

from __future__ import annotations

import asyncio

import pandas as pd
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import strategy.models  # noqa: F401  create_all 前必须注册 ORM 模型
import worker.models  # noqa: F401
from collector.api import archive
from collector.api import data as data_api
from collector.db.database import Base
from collector.db.models import FuturesInstrument
from collector.services import futures_archive_service, kline_parquet_service
from market.cffex_if import parquet_store, provider

INSTRUMENT = "IF2512.CFFEX"


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all(
        [
            FuturesInstrument(
                instrument_id="IF2512.CFFEX",
                asset_class="futures",
                instrument_class="futures",
                venue="CFFEX",
                raw_symbol="IF2512",
                name="沪深300 2512",
                status="active",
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


def _add_day(day: str, instrument: str = INSTRUMENT, settle: float = 4500.0) -> None:
    parquet_store.save_bars(
        instrument,
        pd.DataFrame(
            [
                {
                    "timestamp": provider.day_to_ns(day),
                    "open": settle - 1,
                    "high": settle + 5,
                    "low": settle - 5,
                    "close": settle,
                    "volume": 1000,
                    "amount": 1000 * settle,
                    "source": "cffex_official",
                    "open_interest": 100,
                    "settle": settle,
                    "pre_settle": settle - 2,
                    "turnover": 1000 * settle / 10_000,
                }
            ]
        ),
    )


def _ms(day: str) -> int:
    return provider.day_to_ns(day) // 1_000_000


def test_archive_four_endpoints_read_futures(store):
    _add_day("2025-12-01", settle=4500.0)
    _add_day("2025-12-02", settle=4502.0)

    symbols = archive.get_symbols(kind="kline", market="CFFEX", interval="1d", asset_class="futures")
    assert symbols["supported"] is True
    assert symbols["symbols"] == [INSTRUMENT]

    data = archive.get_data(
        kind="kline",
        market="CFFEX",
        symbol=INSTRUMENT,
        start_time=_ms("2025-12-01"),
        end_time=_ms("2025-12-03"),
        limit=1000,
        offset=0,
        interval="1d",
        asset_class="futures",
    )
    assert data["supported"] is True
    assert data["total"] == 2
    row = data["rows"][-1]
    assert row["settle"] == 4502.0
    assert row["pre_settle"] == 4500.0
    assert row["open_interest"] == 100
    assert row["timestamp"] == _ms("2025-12-02")

    meta = archive.get_meta(kind="kline", market="CFFEX", symbol=INSTRUMENT, interval="1d", asset_class="futures")
    assert meta["supported"] is True
    assert meta["meta"]["total_rows"] == 2
    assert meta["meta"]["earliest_date"] == "2025-12-01"

    watermark = archive.get_watermark("futures")
    assert watermark["supported"] is True
    assert watermark["watermarks"][0]["symbol_count"] == 1
    assert watermark["watermarks"][0]["total_rows"] == 2
    assert watermark["total_bytes"] > 0


def test_archive_futures_rejects_non_kline_kind(store):
    with pytest.raises(HTTPException) as exc:
        archive.get_symbols(kind="aggTrades", market="CFFEX", interval=None, asset_class="futures")
    assert exc.value.status_code == 400


def test_klines_endpoint_reads_cffex_parquet(store):
    _add_day("2025-12-01", settle=4500.0)
    _add_day("2025-12-02", settle=4502.0)

    result = kline_parquet_service.get_kline_data(
        symbol=INSTRUMENT,
        interval="1d",
        market_type="futures",
        start_time=_ms("2025-12-01"),
        end_time=_ms("2025-12-03"),
        limit=100,
        order="asc",
    )
    assert result["success"] is True
    assert [row["close"] for row in result["kline_data"]] == [4500.0, 4502.0]
    assert result["kline_data"][0]["timestamp"] == _ms("2025-12-01")
    # amount 是 CNY 口径成交额，前端沿用 turnover 字段
    assert result["kline_data"][0]["turnover"] == 1000 * 4500


def test_klines_endpoint_futures_rejects_non_daily(store):
    result = kline_parquet_service.get_kline_data(symbol=INSTRUMENT, interval="5m", market_type="futures")
    assert result["success"] is True
    assert result["kline_data"] == []
    assert "日线" in result["message"]


def test_coverage_endpoints(store, db):
    _add_day("2025-12-01")
    _add_day("2025-12-02")

    response = data_api.get_futures_coverage("IF2512.CFFEX,IF2601.CFFEX")
    items = {item["instrument_id"]: item for item in response.data["items"]}
    assert items[INSTRUMENT]["has_data"] is True
    assert items[INSTRUMENT]["rows"] == 2
    assert items["IF2601.CFFEX"]["has_data"] is False

    summary = data_api.get_futures_coverage_summary(db).data
    assert summary["instrument_count"] == 2
    assert summary["collected_count"] == 1
    assert summary["missing_count"] == 1
    assert summary["total_rows"] == 2
    assert summary["earliest_date"] == "2025-12-01"


def test_coverage_rejects_non_cffex(store):
    with pytest.raises(HTTPException) as exc:
        data_api.get_futures_coverage("BTCUSDT.BINANCE")
    assert exc.value.status_code == 400


def test_futures_archive_service_rejects_non_daily(store):
    with pytest.raises(ValueError):
        futures_archive_service.get_meta(INSTRUMENT, "5m")


def test_quality_route_no_longer_returns_unsupported(monkeypatch):
    from quality import futures_quality_service

    monkeypatch.setattr(
        futures_quality_service,
        "check_futures_quality",
        lambda symbol, start, end: {"supported": True, "symbol": symbol, "asset_class": "futures"},
    )

    response = asyncio.run(
        data_api.check_kline_quality(
            symbol=INSTRUMENT,
            interval="1d",
            start=None,
            end=None,
            market_type="futures",
            market="cn_a",
            crypto_type="spot",
        )
    )
    assert response.code == 0
    assert response.data["supported"] is True
    assert response.data["symbol"] == INSTRUMENT


def test_quality_route_rejects_non_daily():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            data_api.check_kline_quality(
                symbol=INSTRUMENT,
                interval="5m",
                start=None,
                end=None,
                market_type="futures",
                market="cn_a",
                crypto_type="spot",
            )
        )
    assert exc.value.status_code == 400


def test_quality_route_maps_missing_lifecycle_to_400():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            data_api.check_kline_quality(
                symbol="BTCUSDT.BINANCE",
                interval="1d",
                start=None,
                end=None,
                market_type="futures",
                market="cn_a",
                crypto_type="spot",
            )
        )
    assert exc.value.status_code == 400
