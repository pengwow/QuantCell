"""美股目录同步单测：mock Nasdaq Trader 目录行，不联网。"""

from __future__ import annotations

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Worker.relationship("Strategy") 是字符串引用，两个 mapper 模块都注册后 configure 才能通过
import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import StockInstrument
from collector.services import us_sync


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[StockInstrument.__table__])
    return sessionmaker(bind=engine)()


def _frame(rows: list[tuple[str, str, str, str]]) -> pd.DataFrame:
    """构造目录行：(Symbol, Security Name, Exchange, ETF)。"""
    return pd.DataFrame(
        {
            "Symbol": [r[0] for r in rows],
            "Security Name": [r[1] for r in rows],
            "Exchange": [r[2] for r in rows],
            "ETF": [r[3] for r in rows],
        }
    )


@pytest.fixture()
def tiny_floor(monkeypatch):
    """测试用小样本，绕过全市场行数下限（实测下限 3000 只）。"""
    monkeypatch.setattr(us_sync, "_MIN_US_ROWS", 1)


@pytest.fixture()
def fake_directory(monkeypatch, tiny_floor):
    """nasdaqlisted 无 Exchange 列（venue 隐含 XNAS），otherlisted 用 Exchange=N 表示 NYSE。"""
    monkeypatch.setattr(
        us_sync,
        "_fetch_nasdaq_listed",
        lambda: _frame([("AAPL", "Apple Inc. Common Stock", "", "N"), ("QQQ", "Invesco QQQ Trust", "", "Y")]),
    )
    monkeypatch.setattr(
        us_sync,
        "_fetch_other_listed",
        lambda: _frame([("MSFT", "Microsoft Corporation", "N", "N"), ("AMEX1", "AMEX Sample", "A", "N")]),
    )
    return None


def test_fetch_us_rows_maps_venue_and_filters(fake_directory):
    rows = us_sync.fetch_us_rows()
    by_symbol = {row["raw_symbol"]: row for row in rows}
    assert by_symbol["AAPL"]["venue"] == "XNAS"
    assert by_symbol["MSFT"]["venue"] == "XNYS"
    assert "QQQ" not in by_symbol  # ETF=Y 排除
    assert "AMEX1" not in by_symbol  # Exchange≠N 排除
    skipped = us_sync.last_skipped()
    assert skipped["etf"] == 1 and skipped["unsupported_exchange"] == 1


def test_fetch_us_rows_skips_name_keyword_and_invalid_ticker(monkeypatch, tiny_floor):
    monkeypatch.setattr(
        us_sync,
        "_fetch_nasdaq_listed",
        lambda: _frame(
            [
                ("AACW", "Acme Warrant Sample", "", "N"),
                ("ABR$D", "Arbor Realty Trust", "", "N"),
                ("AAPL", "Apple Inc. Common Stock", "", "N"),
            ]
        ),
    )
    monkeypatch.setattr(us_sync, "_fetch_other_listed", lambda: _frame([]))
    rows = us_sync.fetch_us_rows()
    assert [row["raw_symbol"] for row in rows] == ["AAPL"]
    assert us_sync.last_skipped()["name_keyword"] == 1
    assert us_sync.last_skipped()["invalid_ticker"] == 1
    # 跳过项带样例，不静默丢弃
    assert us_sync.skipped_samples()["invalid_ticker"] == ["ABR$D"]


def test_sync_us_upserts_and_marks_delisted(db, fake_directory):
    db.add(
        StockInstrument(
            instrument_id="OLD.XNAS",
            asset_class="stock",
            instrument_class="equity",
            venue="XNAS",
            raw_symbol="OLD",
            name="旧股",
            status="active",
            lot_size=1,
            currency="USD",
        )
    )
    db.commit()
    result = us_sync.sync_us(db)
    assert result["inserted"] == 2
    assert result["delisted"] == 1
    row = db.query(StockInstrument).filter_by(instrument_id="OLD.XNAS").one()
    assert row.status == "delisted" and row.delisted_at is None
    msft = db.query(StockInstrument).filter_by(instrument_id="MSFT.XNYS").one()
    assert (msft.currency, msft.lot_size, msft.board) == ("USD", 1, None)


def test_sync_us_rejects_empty_source(db, monkeypatch):
    empty = _frame([])
    monkeypatch.setattr(us_sync, "_fetch_nasdaq_listed", lambda: empty)
    monkeypatch.setattr(us_sync, "_fetch_other_listed", lambda: empty)
    with pytest.raises(RuntimeError, match="拒绝写库"):
        us_sync.sync_us(db)
