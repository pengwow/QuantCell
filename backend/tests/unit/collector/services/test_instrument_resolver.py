"""采集身份解析测试：instrument_id → Venue/raw/类别 + 能力矩阵校验。"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.instrument_catalog import ensure_instrument_view
from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument
from collector.services.instrument_resolver import (
    CollectionInstrumentError,
    resolve_collection_instruments,
    validate_collection_data_type,
)


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    tables = [CryptoInstrument.__table__, StockInstrument.__table__, FuturesInstrument.__table__]
    Base.metadata.create_all(engine, tables=tables)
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
                instrument_id="BTCUSDT-PERP.OKX",
                asset_class="crypto",
                instrument_class="swap",
                venue="OKX",
                raw_symbol="BTC-USDT-SWAP",
                name="BTC/USDT 永续",
                status="active",
            ),
            CryptoInstrument(
                instrument_id="BTCUSDT-PERP.BINANCE",
                asset_class="crypto",
                instrument_class="swap",
                venue="BINANCE",
                raw_symbol="BTCUSDT",
                name="BTC/USDT 永续",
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
            CryptoInstrument(
                instrument_id="ETHUSDT.BINANCE",
                asset_class="crypto",
                instrument_class="spot",
                venue="BINANCE",
                raw_symbol="ETHUSDT",
                name="ETH/USDT",
                status="suspended",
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


def test_resolves_crypto_spot_and_swap(db):
    items = resolve_collection_instruments(db, ["BTCUSDT.BINANCE", "BTCUSDT-PERP.OKX"])
    spot, swap = items
    assert (spot.instrument_class, spot.venue, spot.raw_symbol) == ("spot", "BINANCE", "BTCUSDT")
    assert spot.candle_type == "spot"
    assert (swap.instrument_class, swap.venue) == ("swap", "OKX")
    # 采集器只认 raw：swap 的 raw 是交易所原生代码，不参与身份
    assert swap.raw_symbol == "BTC-USDT-SWAP"
    assert swap.candle_type == "future"
    assert swap.deriv_market == "um"


def test_resolves_stock_equity(db):
    items = resolve_collection_instruments(db, ["600519.XSHG"])
    assert items[0].asset_class == "stock"
    assert items[0].raw_symbol == "600519"


def test_duplicates_collapse_preserving_order(db):
    items = resolve_collection_instruments(db, ["BTCUSDT.OKX", "BTCUSDT.BINANCE", "BTCUSDT.OKX"])
    assert [item.instrument_id for item in items] == ["BTCUSDT.OKX", "BTCUSDT.BINANCE"]


def test_missing_instrument_rejected(db):
    with pytest.raises(CollectionInstrumentError) as excinfo:
        resolve_collection_instruments(db, ["NOPE.BINANCE"])
    assert excinfo.value.code == "instrument_not_found"


def test_malformed_instrument_rejected(db):
    with pytest.raises(CollectionInstrumentError) as excinfo:
        resolve_collection_instruments(db, ["BTCUSDT"])
    assert excinfo.value.code == "instrument_id_malformed"


def test_inactive_instrument_rejected(db):
    with pytest.raises(CollectionInstrumentError) as excinfo:
        resolve_collection_instruments(db, ["ETHUSDT.BINANCE"])
    assert excinfo.value.code == "instrument_not_active"


def test_mixed_asset_class_rejected(db):
    with pytest.raises(CollectionInstrumentError) as excinfo:
        resolve_collection_instruments(db, ["BTCUSDT.BINANCE", "600519.XSHG"])
    assert excinfo.value.code == "mixed_asset_class"


def test_cffex_futures_collection_is_ready(db):
    """CFFEX 股指期货采集已放行：解析成功，身份为 futures/CFFEX。"""
    items = resolve_collection_instruments(db, ["IF2601.CFFEX"])
    assert items[0].asset_class == "futures"
    assert items[0].instrument_class == "futures"
    assert items[0].venue == "CFFEX"
    assert items[0].raw_symbol == "IF2601"


def test_empty_list_rejected(db):
    with pytest.raises(CollectionInstrumentError) as excinfo:
        resolve_collection_instruments(db, [])
    assert excinfo.value.code == "instrument_ids_empty"


def test_futures_only_data_type_rejects_spot(db):
    items = resolve_collection_instruments(db, ["BTCUSDT.BINANCE"])
    with pytest.raises(CollectionInstrumentError) as excinfo:
        validate_collection_data_type("fundingRate", items)
    assert excinfo.value.code == "data_type_market_mismatch"


def test_futures_only_data_type_accepts_swap(db):
    items = resolve_collection_instruments(db, ["BTCUSDT-PERP.BINANCE"])
    validate_collection_data_type("fundingRate", items)


def test_multi_venue_allowed_for_kline(db):
    items = resolve_collection_instruments(db, ["BTCUSDT.BINANCE", "BTCUSDT.OKX"])
    validate_collection_data_type("kline", items)


def test_deriv_rejects_non_binance_venue(db):
    """衍生/归档只有 Binance 适配器；选 OKX 会拿 OKX 符号去请求 Binance。"""
    items = resolve_collection_instruments(db, ["BTCUSDT.OKX"])
    with pytest.raises(CollectionInstrumentError) as excinfo:
        validate_collection_data_type("aggTrades", items)
    assert excinfo.value.code == "data_type_venue_not_supported"


def test_deriv_accepts_binance(db):
    items = resolve_collection_instruments(db, ["BTCUSDT.BINANCE"])
    validate_collection_data_type("aggTrades", items)
