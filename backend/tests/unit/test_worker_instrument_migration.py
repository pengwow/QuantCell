"""Alembic 53 的独立 SQLite 迁移测试，不触碰开发数据库。"""

import importlib.util
import json
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


def _migration_module():
    path = Path(__file__).resolve().parents[2] / "alembic/versions/53_worker_instrument_id.py"
    spec = importlib.util.spec_from_file_location("migration_53", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def _make_db(path: Path, exchange: str = "binance", trading_config: dict | None = None):
    engine = create_engine(f"sqlite:///{path}")
    default_trading = {
        "exchange": exchange,
        "market_type": "futures",
        "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
    }
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE workers (id INTEGER PRIMARY KEY, trading_config TEXT, config TEXT)"))
        conn.execute(
            text("INSERT INTO workers VALUES (1, :trading, :config)"),
            {
                "trading": json.dumps(trading_config or default_trading),
                "config": '{"strategy_params_by_symbol":{"BTC/USDT":{"n":2}}}',
            },
        )
        conn.execute(
            text(
                "CREATE TABLE worker_trades (id INTEGER PRIMARY KEY, worker_id INTEGER, symbol TEXT, quantity REAL, fill_id TEXT)"
            )
        )
        conn.execute(text("INSERT INTO worker_trades VALUES (1, 1, 'BTCUSDT', 0.25, 'fill-1')"))
        conn.execute(text("CREATE INDEX idx_worker_trades_symbol ON worker_trades(symbol)"))
        conn.execute(text("CREATE INDEX idx_worker_trades_worker_symbol ON worker_trades(worker_id, symbol)"))
    return engine


def test_upgrade_backfills_worker_json_and_ledger(tmp_path, monkeypatch):
    monkeypatch.delenv("QUANTCELL_MIGRATION_DEFAULT_VENUE", raising=False)
    engine = _make_db(tmp_path / "okx.db", exchange="okx")
    module = _migration_module()
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            module.upgrade()
        row = conn.execute(text("SELECT instrument_id, quantity, fill_id FROM worker_trades")).mappings().one()
        assert row["instrument_id"] == "BTCUSDT-PERP.OKX"
        assert row["quantity"] == 0.25
        assert row["fill_id"] == "fill-1"
        trading = conn.execute(text("SELECT trading_config FROM workers")).scalar_one()
        assert "BTCUSDT-PERP.OKX" in trading
        config = conn.execute(text("SELECT config FROM workers")).scalar_one()
        assert "BTCUSDT-PERP.OKX" in config
        indexes = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='index'"))}
        assert "idx_worker_trades_instrument_id" in indexes
        assert "idx_worker_trades_worker_instrument" in indexes


def test_upgrade_paper_spot_default_uses_perp_semantics(tmp_path):
    config = {
        "exchange": "binance",
        "market_type": "spot",
        "trading_mode": "paper",
        "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
    }
    engine = _make_db(tmp_path / "paper-spot.db", trading_config=config)
    module = _migration_module()
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            module.upgrade()
        trading = json.loads(conn.execute(text("SELECT trading_config FROM workers")).scalar_one())
        trade_id = conn.execute(text("SELECT instrument_id FROM worker_trades")).scalar_one()
    assert trading["instruments_config"]["instrument_ids"] == ["BTCUSDT-PERP.BINANCE"]
    assert trade_id == "BTCUSDT-PERP.BINANCE"


def test_upgrade_aborts_on_conflicting_old_and_new_instruments_section(tmp_path):
    conflict = {
        "exchange": "binance",
        "market_type": "futures",
        "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
        "instruments_config": {
            "type": "instruments",
            "instrument_ids": ["ETHUSDT-PERP.BINANCE"],
        },
    }
    engine = _make_db(tmp_path / "conflict.db", trading_config=conflict)
    module = _migration_module()
    with pytest.raises(RuntimeError, match="内容不一致"):
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()
    with engine.connect() as conn:
        trading = json.loads(conn.execute(text("SELECT trading_config FROM workers")).scalar_one())
        assert trading["instruments_config"]["instrument_ids"] == ["ETHUSDT-PERP.BINANCE"]
        assert trading["symbols_config"]["symbols"] == ["BTCUSDT"]


@pytest.mark.parametrize("legacy", ["BTCUSDT-PERP", "BTCUSDT-SWAP", "BTC/USDT:SWAP"])
def test_convert_strips_legacy_derivative_suffix(legacy):
    module = _migration_module()
    assert module._convert(legacy, "binance", "spot", "test") == "BTCUSDT-PERP.BINANCE"


def test_convert_params_rejects_duplicate_and_conflicting_keys():
    module = _migration_module()
    with pytest.raises(RuntimeError, match="多个旧参数键归一为"):
        module._convert_params(
            {"BTCUSDT": {"x": 1}, "BTCUSDT-PERP": {"x": 2}},
            None,
            venue="BINANCE",
            instrument_class="swap",
            location="test.params",
        )
    with pytest.raises(RuntimeError, match="参数值冲突"):
        module._convert_params(
            {"BTCUSDT": {"x": 1}},
            {"BTCUSDT-PERP.BINANCE": {"x": 2}},
            venue="BINANCE",
            instrument_class="swap",
            location="test.params",
        )


def test_orphan_ledger_row_aborts_instead_of_defaulting_to_spot(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANTCELL_MIGRATION_DEFAULT_VENUE", "BINANCE")
    engine = _make_db(tmp_path / "orphan.db", exchange="binance")
    with engine.begin() as conn:
        conn.execute(text("UPDATE worker_trades SET worker_id=999"))
    module = _migration_module()
    with pytest.raises(RuntimeError, match=r"不存在.*拒绝按默认 spot"):
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()
    # 事务回滚，原始 symbol 保留，修复关联后可以安全重跑。
    with engine.connect() as conn:
        assert conn.execute(text("SELECT symbol FROM worker_trades")).scalar_one() == "BTCUSDT"


def test_ledger_type_mismatch_with_existing_ids_aborts(tmp_path):
    config = {
        "exchange": "binance",
        "market_type": "futures",
        "instruments_config": {"type": "instruments", "instrument_ids": ["BTCUSDT.BINANCE"]},
    }
    engine = _make_db(tmp_path / "type-conflict.db", trading_config=config)
    module = _migration_module()
    with pytest.raises(RuntimeError, match="可能切换过 spot/perp"):
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT symbol FROM worker_trades")).scalar_one() == "BTCUSDT"


def test_unknown_worker_instruments_with_unmarked_ledger_abort(tmp_path):
    config = {"exchange": "binance", "market_type": "futures"}
    engine = _make_db(tmp_path / "empty-known.db", trading_config=config)
    module = _migration_module()
    with pytest.raises(RuntimeError, match="没有可核对的 instrument_ids"):
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()


def test_removed_history_symbol_is_not_rejected_but_same_raw_type_conflict_is(tmp_path):
    config = {
        "exchange": "binance",
        "market_type": "futures",
        "instruments_config": {"type": "instruments", "instrument_ids": ["BTCUSDT-PERP.BINANCE"]},
        # ETH 已从当前列表移除，但历史 ETH 成交仍应按 worker 的 futures 上下文迁移。
        "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
    }
    engine = _make_db(tmp_path / "removed-history.db", trading_config=config)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO worker_trades (id, worker_id, symbol, quantity, fill_id) "
                "VALUES (2, 1, 'ETHUSDT', 1, 'fill-eth')"
            )
        )
    module = _migration_module()
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            module.upgrade()
        ids = set(conn.execute(text("SELECT instrument_id FROM worker_trades")).scalars())
    assert ids == {"BTCUSDT-PERP.BINANCE", "ETHUSDT-PERP.BINANCE"}


def test_missing_venue_aborts_before_column_rename(tmp_path, monkeypatch):
    monkeypatch.delenv("QUANTCELL_MIGRATION_DEFAULT_VENUE", raising=False)
    engine = _make_db(tmp_path / "unknown.db", exchange="")
    module = _migration_module()
    with pytest.raises(RuntimeError, match="venue"):
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()
    # 异常导致事务回滚；原列与原始值仍在。
    with engine.connect() as conn:
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(worker_trades)"))}
        assert "symbol" in columns
        assert "instrument_id" not in columns
        assert conn.execute(text("SELECT symbol FROM worker_trades")).scalar_one() == "BTCUSDT"
