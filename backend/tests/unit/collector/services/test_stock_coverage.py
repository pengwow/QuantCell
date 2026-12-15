"""股票日线覆盖率读模型单测：footer 统计 / 目录差集 / 汇总缓存。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import StockInstrument
from collector.services import stock_coverage_service


class _FakeStore:
    """替身 parquet store：只实现覆盖率用到的三个方法。"""

    def __init__(self, metas: dict[str, dict] | None = None, storage: dict | None = None):
        self.metas = metas or {}
        self.storage = storage or {"total_bytes": 0, "watermarks": []}
        self.storage_calls = 0

    def get_meta(self, instrument_id):
        return self.metas.get(instrument_id)

    def list_instruments(self):
        return list(self.metas)

    def get_storage(self):
        self.storage_calls += 1
        return self.storage


def _meta(rows: int, first: str, last: str) -> dict:
    return {
        "earliest_date": first,
        "latest_date": last,
        "total_rows": rows,
        "bytes": rows * 100,
        "updated_at": "2026-12-14T00:00:00+00:00",
    }


@pytest.fixture(autouse=True)
def clear_cache():
    stock_coverage_service.clear_summary_cache()
    yield
    stock_coverage_service.clear_summary_cache()


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[StockInstrument.__table__])
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _seed(db, instrument_ids: list[str]) -> None:
    for instrument_id in instrument_ids:
        raw_symbol, venue = instrument_id.rsplit(".", 1)
        db.add(
            StockInstrument(
                instrument_id=instrument_id,
                asset_class="stock",
                instrument_class="equity",
                venue=venue,
                raw_symbol=raw_symbol,
                name=raw_symbol,
                status="active",
                lot_size=1,
                currency="USD",
            )
        )
    db.commit()


def test_coverage_reports_missing_and_collected(monkeypatch):
    store = _FakeStore({"AAPL.XNAS": _meta(3, "2026-12-01", "2026-12-03")})
    monkeypatch.setattr(stock_coverage_service, "_store", lambda market: store)
    items = stock_coverage_service.get_coverage("us", ["AAPL.XNAS", "NVDA.XNAS"])
    by_id = {item["instrument_id"]: item for item in items}
    assert by_id["AAPL.XNAS"]["has_data"] is True and by_id["AAPL.XNAS"]["rows"] == 3
    assert by_id["AAPL.XNAS"]["first_date"] == "2026-12-01"
    assert by_id["NVDA.XNAS"]["has_data"] is False and by_id["NVDA.XNAS"]["rows"] == 0


def test_coverage_rejects_bad_batches(monkeypatch):
    monkeypatch.setattr(stock_coverage_service, "_store", lambda market: _FakeStore())
    with pytest.raises(ValueError):
        stock_coverage_service.get_coverage("us", [])
    too_many = [f"S{i}.XNAS" for i in range(stock_coverage_service.MAX_COVERAGE_IDS + 1)]
    with pytest.raises(ValueError):
        stock_coverage_service.get_coverage("us", too_many)


def test_coverage_rejects_unknown_market():
    with pytest.raises(ValueError):
        stock_coverage_service.get_coverage("hk", ["AAPL.XNAS"])


def test_summary_uses_directory_total_and_caches(monkeypatch, db):
    _seed(db, ["AAPL.XNAS", "MSFT.XNYS", "NVDA.XNAS"])
    store = _FakeStore(
        {"AAPL.XNAS": _meta(3, "2026-12-01", "2026-12-03")},
        storage={
            "total_bytes": 300,
            "watermarks": [{"total_rows": 3, "earliest_date": "2026-12-01", "latest_date": "2026-12-03"}],
        },
    )
    monkeypatch.setattr(stock_coverage_service, "_store", lambda market: store)

    summary = stock_coverage_service.get_summary(db, "us")
    assert summary["total"] == 3 and summary["collected"] == 1 and summary["missing"] == 2
    assert summary["rows"] == 3 and summary["bytes"] == 300

    # 60s TTL：重复调用命中缓存，不再扫盘
    stock_coverage_service.get_summary(db, "us")
    assert store.storage_calls == 1

    # 清缓存后重新扫
    stock_coverage_service.clear_summary_cache()
    stock_coverage_service.get_summary(db, "us")
    assert store.storage_calls == 2
