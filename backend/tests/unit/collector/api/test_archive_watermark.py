"""归档端点：asset_class 契约（supported 区分「没数据」「不支持」「SQLite 读路径」）。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import strategy.models  # 补齐 Worker→Strategy 关系，否则 mapper 配置报错
import worker.models
from collector.api import archive
from collector.db.models import CnADailyKline


class _FakeService:
    def get_watermark(self) -> dict:
        return {
            "watermarks": [{"kind": "kline", "symbol_count": 1, "total_rows": 10}],
            "storage": [{"kind": "kline", "bytes": 2048}],
            "total_bytes": 2048,
        }


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    CnADailyKline.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def _add_stock_day(session, day: str, instrument: str = "600519.XSHG", close: float = 100.0) -> None:
    """落库口径：交易日 00:00 CST == 前一日 16:00 UTC。"""
    ts = int(datetime.fromisoformat(f"{day}T00:00:00+08:00").timestamp() * 1_000_000_000)
    session.add(
        CnADailyKline(
            instrument_id=instrument,
            venue=instrument.split(".")[-1],
            raw_symbol=instrument.split(".")[0],
            source="akshare_tx",
            timestamp=ts,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=1000,
            amount=1000 * close,
        )
    )


def test_futures_reports_unsupported():
    payload = archive.get_watermark("futures", db=None)
    assert payload["supported"] is False
    assert payload["asset_class"] == "futures"
    assert payload["watermarks"] == []
    assert payload["storage"] == []
    assert payload["total_bytes"] == 0


def test_crypto_still_returns_real_watermark(monkeypatch):
    monkeypatch.setattr(archive, "_get_service", lambda: _FakeService())
    payload = archive.get_watermark("crypto", db=None)
    assert payload["supported"] is True
    assert payload["asset_class"] == "crypto"
    assert payload["total_bytes"] == 2048
    assert payload["watermarks"][0]["kind"] == "kline"


def test_stock_watermark_reports_rows_but_not_bytes(db):
    _add_stock_day(db, "2026-11-02")
    _add_stock_day(db, "2026-11-03")
    db.commit()

    payload = archive.get_watermark("stock", db=db)

    assert payload["supported"] is True
    assert payload["asset_class"] == "stock"
    assert payload["watermarks"] == [
        {
            "kind": "kline",
            "symbol_count": 1,
            "total_rows": 2,
            "storage_type": "sqlite",
            "earliest_date": "2026-11-02",
            "latest_date": "2026-11-03",
        }
    ]
    # SQLite 没有按 kind 分目录的字节数：不能给 0 B 让报告看起来「已统计」
    assert payload["storage"] == []
    assert payload["storage_supported"] is False
    assert payload["total_bytes"] == 0


def test_stock_watermark_empty_db_is_supported_but_empty(db):
    payload = archive.get_watermark("stock", db=db)
    assert payload["supported"] is True
    assert payload["watermarks"] == []


def test_stock_meta_reads_db(db):
    _add_stock_day(db, "2026-11-02")
    _add_stock_day(db, "2026-11-10")
    db.commit()

    payload = archive.get_meta(kind="kline", market="cn_a", symbol="600519.XSHG", asset_class="stock", db=db)

    assert payload["supported"] is True
    meta = payload["meta"]
    assert meta["total_rows"] == 2
    assert meta["earliest_date"] == "2026-11-02"
    assert meta["latest_date"] == "2026-11-10"
    assert meta["file_count"] == 0
    assert meta["storage_type"] == "sqlite"


def test_stock_meta_missing_symbol_is_supported_null(db):
    payload = archive.get_meta(kind="kline", market="cn_a", symbol="600519.XSHG", asset_class="stock", db=db)
    assert payload["supported"] is True
    assert payload["meta"] is None


def test_stock_symbols_and_data(db):
    _add_stock_day(db, "2026-11-02")
    _add_stock_day(db, "2026-11-03", instrument="300750.XSHE")
    db.commit()

    symbols = archive.get_symbols(kind="kline", market="cn_a", interval=None, asset_class="stock", db=db)
    assert symbols["symbols"] == ["300750.XSHE", "600519.XSHG"]

    start_ms = int(datetime.fromisoformat("2026-11-01T00:00:00+08:00").timestamp() * 1000)
    end_ms = int(datetime.fromisoformat("2026-11-04T00:00:00+08:00").timestamp() * 1000)
    data = archive.get_data(
        kind="kline",
        market="cn_a",
        symbol="600519.XSHG",
        start_time=start_ms,
        end_time=end_ms,
        limit=1000,
        offset=0,
        interval=None,
        asset_class="stock",
        db=db,
    )
    assert data["total"] == 1
    row = data["rows"][0]
    assert row["close"] == 100.0
    # 出参毫秒，与归档行同单位；落库 2026-11-02 00:00 CST
    assert row["timestamp"] == start_ms + 86_400_000
    assert data["truncated"] is False


def test_stock_rejects_non_kline_kind(db):
    with pytest.raises(archive.HTTPException) as exc:
        archive.get_symbols(kind="aggTrades", market="cn_a", interval=None, asset_class="stock", db=db)
    assert exc.value.status_code == 400


def test_stock_market_must_be_cn_a(db):
    with pytest.raises(archive.HTTPException) as exc:
        archive.get_data(
            kind="kline",
            market="spot",
            symbol="600519.XSHG",
            start_time=0,
            end_time=1,
            limit=1000,
            offset=0,
            interval=None,
            asset_class="stock",
            db=db,
        )
    assert exc.value.status_code == 400
