"""标的目录查询服务单测。"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.instrument_catalog import ensure_instrument_view
from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument
from collector.services.instrument_service import get_instrument, list_futures_products, list_instruments


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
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
                raw_symbol="BTC/USDT",
                name="BTC/USDT",
                status="active",
                base="BTC",
                quote="USDT",
                precision='{"amount": 8}',
                limits="{}",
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
            StockInstrument(
                instrument_id="300750.XSHE",
                asset_class="stock",
                instrument_class="equity",
                venue="XSHE",
                raw_symbol="300750",
                name="宁德时代",
                status="active",
                board="创业板",
                lot_size=100,
                currency="CNY",
            ),
            FuturesInstrument(
                instrument_id="IF2512.CFFEX",
                asset_class="futures",
                instrument_class="futures",
                venue="CFFEX",
                raw_symbol="IF2512",
                name="IF2512",
                status="active",
                underlying="IF",
                multiplier=300,
                tick_size=0.2,
                margin_rate=0.12,
                expiry=date(2026, 12, 19),
                is_main=True,
            ),
        ]
    )
    session.commit()
    yield session
    session.close()


def test_list_crypto_has_attributes(db):
    items, total = list_instruments(db, asset_class="crypto")
    assert total == 1
    assert items[0]["instrument_id"] == "BTCUSDT.BINANCE"
    assert items[0]["attributes"]["quote"] == "USDT"
    assert items[0]["attributes"]["precision"] == {"amount": 8}


def test_list_stock_board_filter(db):
    items, total = list_instruments(db, asset_class="stock", board="创业板")
    assert total == 1
    assert items[0]["raw_symbol"] == "300750"
    assert items[0]["attributes"]["board"] == "创业板"


def test_list_stock_name_search(db):
    items, total = list_instruments(db, asset_class="stock", q="茅台")
    assert total == 1
    assert items[0]["instrument_id"] == "600519.XSHG"


def test_list_across_assets_uses_view(db):
    items, total = list_instruments(db, q="IF")
    assert total == 1
    assert items[0]["asset_class"] == "futures"
    assert items[0]["attributes"] is None


def test_list_all_assets_view_count(db):
    items, total = list_instruments(db)
    assert total == 4
    assert {item["asset_class"] for item in items} == {"crypto", "stock", "futures"}


def test_get_instrument_detail(db):
    item = get_instrument(db, "IF2512.CFFEX")
    assert item["attributes"]["underlying"] == "IF"
    assert item["attributes"]["multiplier"] == 300.0
    assert item["attributes"]["expiry"] == "2026-12-19"


def test_get_instrument_missing_returns_none(db):
    assert get_instrument(db, "999999.XSHG") is None


def test_get_instrument_invalid_id_raises(db):
    with pytest.raises(ValueError):
        get_instrument(db, "BTCUSDT")


def test_list_futures_products_groups_active_contracts(db):
    """品种选项按 (venue, underlying) 聚合在挂合约，名称取目录品种名，不带上限。"""
    db.add_all(
        [
            FuturesInstrument(
                instrument_id="rb2605.SHFE",
                asset_class="futures",
                instrument_class="futures",
                venue="SHFE",
                raw_symbol="rb2605",
                name="螺纹钢",
                status="active",
                underlying="rb",
            ),
            FuturesInstrument(
                instrument_id="rb2610.SHFE",
                asset_class="futures",
                instrument_class="futures",
                venue="SHFE",
                raw_symbol="rb2610",
                name="螺纹钢",
                status="active",
                underlying="rb",
            ),
            FuturesInstrument(
                instrument_id="l2701F.DCE",
                asset_class="futures",
                instrument_class="futures",
                venue="DCE",
                raw_symbol="l2701F",
                name="聚乙烯月均价期货",
                status="active",
                underlying="l_f",
            ),
            FuturesInstrument(
                instrument_id="au2606.SHFE",
                asset_class="futures",
                instrument_class="futures",
                venue="SHFE",
                raw_symbol="au2606",
                name="黄金",
                status="delisted",
                underlying="au",
            ),
            FuturesInstrument(
                instrument_id="xx2701.DCE",
                asset_class="futures",
                instrument_class="futures",
                venue="DCE",
                raw_symbol="xx2701",
                name="缺品种",
                status="active",
                underlying=None,
            ),
        ]
    )
    db.commit()

    items = list_futures_products(db)

    assert [(item["venue"], item["underlying"]) for item in items] == [
        ("CFFEX", "IF"),
        ("DCE", "l_f"),
        ("SHFE", "rb"),
    ]
    by_code = {item["underlying"]: item for item in items}
    assert by_code["rb"] == {"venue": "SHFE", "underlying": "rb", "name": "螺纹钢", "count": 2}
    assert by_code["l_f"]["name"] == "聚乙烯月均价期货"
    assert "au" not in by_code
