"""crypto_symbols → crypto_instruments 转换规则单测。"""

from __future__ import annotations

import pytest

from collector.db.instrument_catalog import (
    crypto_instrument_class,
    crypto_status,
    legacy_crypto_to_row,
)


def _row(**overrides):
    base = {
        "id": 1,
        "symbol": "BTC/USDT",
        "base": "BTC",
        "quote": "USDT",
        "exchange": "binance",
        "active": True,
        "is_deleted": False,
        "precision": '{"price": 2}',
        "limits": '{"amount": {"min": 0.001}}',
        "type": "spot",
    }
    base.update(overrides)
    return base


def test_spot_id_and_venue_normalized():
    row = legacy_crypto_to_row(_row())
    assert row["instrument_id"] == "BTCUSDT.BINANCE"
    assert row["venue"] == "BINANCE"
    assert row["instrument_class"] == "spot"
    assert row["asset_class"] == "crypto"
    assert row["status"] == "active"
    assert row["name"] == "BTC/USDT"


def test_swap_strips_settlement_suffix_and_adds_perp():
    row = legacy_crypto_to_row(_row(symbol="BTC/USDT:USDT", type="swap"))
    assert row["instrument_id"] == "BTCUSDT-PERP.BINANCE"
    assert row["instrument_class"] == "swap"
    assert row["raw_symbol"] == "BTC/USDT:USDT"


def test_ccxt_future_is_treated_as_swap_for_now():
    assert crypto_instrument_class("future") == "swap"
    assert crypto_instrument_class("spot") == "spot"
    # 未知类型按 spot 兜底，不因脏 type 阻断迁移
    assert crypto_instrument_class(None) == "spot"
    assert crypto_instrument_class("margin") == "spot"


@pytest.mark.parametrize(
    ("active", "is_deleted", "expected"),
    [
        (True, False, "active"),
        (False, False, "suspended"),
        (True, True, "delisted"),
        (False, True, "delisted"),
    ],
)
def test_status_mapping(active, is_deleted, expected):
    assert crypto_status(active, is_deleted) == expected


def test_empty_exchange_or_symbol_raises():
    with pytest.raises(ValueError, match="exchange"):
        legacy_crypto_to_row(_row(exchange=""))
    with pytest.raises(ValueError, match="symbol"):
        legacy_crypto_to_row(_row(symbol=""))


def test_spot_and_swap_same_raw_do_not_collide():
    spot = legacy_crypto_to_row(_row(symbol="BTC/USDT", type="spot"))
    swap = legacy_crypto_to_row(_row(id=2, symbol="BTC/USDT:USDT", type="swap"))
    assert spot["instrument_id"] != swap["instrument_id"]


def test_migrate_legacy_crypto_is_idempotent():
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import StaticPool

    import strategy.models
    import worker.models
    from collector.db.database import Base
    from collector.db.instrument_catalog import ensure_instrument_view, migrate_legacy_crypto
    from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[CryptoInstrument.__table__, StockInstrument.__table__, FuturesInstrument.__table__],
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE crypto_symbols (id INTEGER PRIMARY KEY, symbol TEXT, base TEXT, "
                "quote TEXT, exchange TEXT, active BOOLEAN, is_deleted BOOLEAN, precision TEXT, "
                "limits TEXT, type TEXT, created_at DATETIME, updated_at DATETIME)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO crypto_symbols(symbol, base, quote, exchange, active, is_deleted, type) "
                "VALUES ('BTC/USDT', 'BTC', 'USDT', 'binance', 1, 0, 'spot')"
            )
        )

    with engine.begin() as connection:
        first = migrate_legacy_crypto(connection)
        ensure_instrument_view(connection)
    assert first == {"legacy_rows": 1, "inserted": 1, "skipped": 0, "skipped_dated": 0}

    with engine.begin() as connection:
        second = migrate_legacy_crypto(connection)
    assert second["skipped"] == 1

    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM crypto_instruments")).scalar_one() == 1
        assert connection.execute(text("SELECT COUNT(*) FROM instruments")).scalar_one() == 1


def test_dated_future_is_skipped_not_folded_into_perp():
    """交割合约（-260626）不能折叠进同名永续的 -PERP ID，否则撞 UNIQUE。"""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import StaticPool

    import strategy.models
    import worker.models
    from collector.db.database import Base
    from collector.db.instrument_catalog import is_dated_future, migrate_legacy_crypto
    from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument

    assert is_dated_future("BTC/USDT:USDT-260626")
    assert is_dated_future("BTC/USD:BTC-260925")
    assert not is_dated_future("BTC/USDT:USDT")

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[CryptoInstrument.__table__, StockInstrument.__table__, FuturesInstrument.__table__],
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE crypto_symbols (id INTEGER PRIMARY KEY, symbol TEXT, base TEXT, "
                "quote TEXT, exchange TEXT, active BOOLEAN, is_deleted BOOLEAN, precision TEXT, "
                "limits TEXT, type TEXT, created_at DATETIME, updated_at DATETIME)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO crypto_symbols(symbol, base, quote, exchange, active, is_deleted, type) VALUES "
                "('BTC/USDT:USDT', 'BTC', 'USDT', 'binance', 1, 0, 'swap'),"
                "('BTC/USDT:USDT-260626', 'BTC', 'USDT', 'binance', 0, 1, 'future'),"
                "('BTC/USDT:USDT-260925', 'BTC', 'USDT', 'binance', 0, 1, 'future')"
            )
        )

    with engine.begin() as connection:
        result = migrate_legacy_crypto(connection)
        ids = connection.execute(text("SELECT instrument_id FROM crypto_instruments")).scalars().all()

    assert result["inserted"] == 1
    assert result["skipped_dated"] == 2
    assert ids == ["BTCUSDT-PERP.BINANCE"]
