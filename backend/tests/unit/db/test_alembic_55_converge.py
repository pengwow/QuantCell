"""54 重号后的 55 收敛迁移测试：补缺失表、合并旧标的并保留未知期货。"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

_BACKEND_ROOT = Path(__file__).resolve().parents[3]
_VERSIONS = _BACKEND_ROOT / "alembic" / "versions"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _VERSIONS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _upgrade(engine, module) -> None:
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            module.upgrade()


def _create_catalog_tables(engine, catalog) -> None:
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            catalog._create_missing_tables(sa.inspect(conn))
        conn.execute(
            sa.text(
                "INSERT INTO futures_instruments ("
                "instrument_id, asset_class, instrument_class, venue, raw_symbol, "
                "status, underlying, multiplier, tick_size, expiry"
                ") VALUES ('UNKNOWN.CFFEX', 'futures', 'futures', 'CFFEX', 'UNKNOWN', "
                "'active', NULL, NULL, NULL, NULL)"
            )
        )


def test_single_head_is_55() -> None:
    config = Config(str(_BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(_BACKEND_ROOT / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["55"]


def test_catalog_only_old_54_gets_missing_market_tables() -> None:
    catalog = _load("migration_55_catalog", "54_instrument_catalog.py")
    engine = sa.create_engine("sqlite:///:memory:")
    _create_catalog_tables(engine, catalog)

    _upgrade(engine, catalog)
    _upgrade(engine, catalog)  # 重复执行必须幂等

    inspector = sa.inspect(engine)
    assert {"instrument_specs", "market_data_datasets", "futures_instruments"} <= set(inspector.get_table_names())
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT underlying, multiplier, tick_size, expiry "
                "FROM futures_instruments WHERE instrument_id='UNKNOWN.CFFEX'"
            )
        ).one()
    assert row == (None, None, None, None)


def test_market_only_and_complete_old_54_both_converge() -> None:
    market = _load("migration_54_market", "54_add_market_data_models.py")
    catalog = _load("migration_55_catalog", "54_instrument_catalog.py")

    for catalog_already_exists in (False, True):
        engine = sa.create_engine("sqlite:///:memory:")
        _upgrade(engine, market)
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO instrument_specs ("
                    "instrument_id, venue, raw_symbol, instrument_class, market, currency, "
                    "multiplier, lot_size, price_tick, t_plus_one"
                    ") VALUES ('600000.XSHG', 'XSHG', '600000', 'equity', 'cn_a', 'CNY', "
                    "1, 100, 0.01, 1)"
                )
            )
        if catalog_already_exists:
            _create_catalog_tables(engine, catalog)

        _upgrade(engine, catalog)
        _upgrade(engine, catalog)

        inspector = sa.inspect(engine)
        assert {"crypto_instruments", "stock_instruments", "futures_instruments"} <= set(inspector.get_table_names())
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT COUNT(*) FROM instrument_specs")).scalar_one() == 1
            assert conn.execute(sa.text("SELECT COUNT(*) FROM futures_instruments")).scalar_one() == (
                1 if catalog_already_exists else 0
            )


def _engine_with_catalog(catalog) -> sa.Engine:
    engine = sa.create_engine("sqlite:///:memory:")
    _create_catalog_tables(engine, catalog)
    return engine


def _create_legacy_crypto_table(conn: sa.Connection) -> None:
    conn.execute(
        sa.text(
            "CREATE TABLE crypto_symbols ("
            "id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, base TEXT, quote TEXT, "
            "exchange TEXT NOT NULL, active BOOLEAN, is_deleted BOOLEAN, precision TEXT, "
            "limits TEXT, type TEXT, created_at DATETIME, updated_at DATETIME, "
            "UNIQUE(symbol, exchange))"
        )
    )


def _insert_legacy_crypto(
    conn: sa.Connection,
    symbol: str,
    *,
    exchange: str = "binance",
    instrument_type: str = "spot",
    active: int = 1,
    is_deleted: int = 0,
) -> None:
    base, quote = symbol.split("/", 1) if "/" in symbol else ("BTC", "USDT")
    conn.execute(
        sa.text(
            "INSERT INTO crypto_symbols "
            "(symbol, base, quote, exchange, active, is_deleted, type) "
            "VALUES (:symbol, :base, :quote, :exchange, :active, :is_deleted, :type)"
        ),
        {
            "symbol": symbol,
            "base": base,
            "quote": quote,
            "exchange": exchange,
            "active": active,
            "is_deleted": is_deleted,
            "type": instrument_type,
        },
    )


def _insert_new_crypto(
    conn: sa.Connection,
    instrument_id: str,
    raw_symbol: str,
    *,
    name: str,
    status: str = "active",
) -> None:
    venue = instrument_id.rsplit(".", 1)[1]
    instrument_class = "swap" if "-PERP." in instrument_id else "spot"
    conn.execute(
        sa.text(
            "INSERT INTO crypto_instruments ("
            "instrument_id, asset_class, instrument_class, venue, raw_symbol, name, status"
            ") VALUES ("
            ":instrument_id, 'crypto', :instrument_class, :venue, :raw_symbol, :name, :status"
            ")"
        ),
        {
            "instrument_id": instrument_id,
            "instrument_class": instrument_class,
            "venue": venue,
            "raw_symbol": raw_symbol,
            "name": name,
            "status": status,
        },
    )


def test_upgrade_merges_legacy_rows_when_new_table_not_empty() -> None:
    catalog = _load("migration_55_merge_existing", "54_instrument_catalog.py")
    engine = _engine_with_catalog(catalog)
    with engine.begin() as conn:
        _create_legacy_crypto_table(conn)
        _insert_new_crypto(conn, "NEW.BINANCE", "NEW/USDT", name="新表已有")
        _insert_legacy_crypto(conn, "BTC/USDT")

    _upgrade(engine, catalog)
    _upgrade(engine, catalog)

    inspector = sa.inspect(engine)
    assert "crypto_symbols" not in inspector.get_table_names()
    assert "crypto_symbols_legacy" in inspector.get_table_names()
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("SELECT instrument_id, name, status FROM crypto_instruments ORDER BY instrument_id")
        ).all()
        assert rows == [
            ("BTCUSDT.BINANCE", "BTC/USDT", "active"),
            ("NEW.BINANCE", "新表已有", "active"),
        ]
        assert conn.execute(sa.text("SELECT COUNT(*) FROM crypto_symbols_legacy")).scalar_one() == 1
        assert (
            conn.execute(sa.text("SELECT COUNT(*) FROM instruments WHERE instrument_id='BTCUSDT.BINANCE'")).scalar_one()
            == 1
        )
        assert (
            conn.execute(sa.text("SELECT COUNT(*) FROM instruments WHERE instrument_id='UNKNOWN.CFFEX'")).scalar_one()
            == 1
        )


def test_upgrade_skips_duplicate_id_without_overwriting_existing_row() -> None:
    catalog = _load("migration_55_merge_duplicate", "54_instrument_catalog.py")
    engine = _engine_with_catalog(catalog)
    with engine.begin() as conn:
        _create_legacy_crypto_table(conn)
        _insert_new_crypto(
            conn,
            "BTCUSDT.BINANCE",
            "BTC/USDT",
            name="新表权威名称",
            status="suspended",
        )
        _insert_legacy_crypto(conn, "BTC/USDT", active=1)
        _insert_legacy_crypto(conn, "ETH/USDT")

    _upgrade(engine, catalog)
    _upgrade(engine, catalog)

    with engine.connect() as conn:
        btc = conn.execute(
            sa.text("SELECT name, status FROM crypto_instruments WHERE instrument_id='BTCUSDT.BINANCE'")
        ).one()
        assert btc == ("新表权威名称", "suspended")
        # BTC 与新表同 ID，不重复插入；只新增 ETH。
        assert conn.execute(sa.text("SELECT COUNT(*) FROM crypto_instruments")).scalar_one() == 2
        assert (
            conn.execute(
                sa.text("SELECT status FROM crypto_instruments WHERE instrument_id='ETHUSDT.BINANCE'")
            ).scalar_one()
            == "active"
        )
        assert conn.execute(sa.text("SELECT COUNT(*) FROM crypto_symbols_legacy")).scalar_one() == 2


def test_legacy_internal_duplicate_id_aborts_before_rename() -> None:
    catalog = _load("migration_55_legacy_duplicate", "54_instrument_catalog.py")
    engine = _engine_with_catalog(catalog)
    with engine.begin() as conn:
        _create_legacy_crypto_table(conn)
        _insert_legacy_crypto(conn, "BTC/USDT")
        _insert_legacy_crypto(conn, "BTCUSDT")

    with pytest.raises(RuntimeError, match="重复 instrument_id"):
        _upgrade(engine, catalog)

    inspector = sa.inspect(engine)
    assert "crypto_symbols" in inspector.get_table_names()
    assert "crypto_symbols_legacy" not in inspector.get_table_names()
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM crypto_instruments")).scalar_one() == 0
