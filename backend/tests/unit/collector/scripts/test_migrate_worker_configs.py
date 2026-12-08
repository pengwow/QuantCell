"""Worker 存量配置迁移脚本测试。"""

import json
import sqlite3

from collector.scripts.migrate_worker_configs import migrate_db, migrate_worker_config


def _config(**overrides):
    payload = {
        "exchange": "binance",
        "instruments_config": {"type": "instruments", "instrument_ids": ["BTCUSDT.BINANCE"]},
        "interval": "1h",
        "market_type": "spot",
        "trading_mode": "paper",
    }
    payload.update(overrides)
    return payload


def _db(tmp_path, rows):
    db_path = tmp_path / "workers.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE workers (id INTEGER PRIMARY KEY, name TEXT, trading_config TEXT)")
    connection.executemany(
        "INSERT INTO workers (id, name, trading_config) VALUES (?, ?, ?)",
        [(row_id, name, json.dumps(config)) for row_id, name, config in rows],
    )
    connection.commit()
    connection.close()
    return db_path


def _read(db_path, worker_id):
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute("SELECT trading_config FROM workers WHERE id = ?", (worker_id,)).fetchone()
        return json.loads(row[0])
    finally:
        connection.close()


def test_migrates_crypto_spot():
    config, reason = migrate_worker_config(_config())
    assert reason is None
    assert config["asset_class"] == "crypto"
    assert config["venue"] == "BINANCE"
    assert config["instrument_class"] == "spot"
    assert "exchange" not in config
    assert "market_type" not in config
    assert config["trading_mode"] == "paper"


def test_migrates_crypto_swap_and_okx():
    config, reason = migrate_worker_config(
        _config(
            exchange="okx",
            market_type="futures",
            instruments_config={"type": "instruments", "instrument_ids": ["ETHUSDT-PERP.OKX"]},
        )
    )
    assert reason is None
    assert config["venue"] == "OKX"
    assert config["instrument_class"] == "swap"


def test_paper_spot_with_perp_ids_becomes_swap():
    config, reason = migrate_worker_config(
        _config(
            instruments_config={"type": "instruments", "instrument_ids": ["BTCUSDT-PERP.BINANCE"]},
            trading_mode="paper",
        )
    )
    assert reason is None
    assert config["instrument_class"] == "swap"


def test_live_spot_with_perp_ids_is_unresolved():
    config, reason = migrate_worker_config(
        _config(
            instruments_config={"type": "instruments", "instrument_ids": ["BTCUSDT-PERP.BINANCE"]},
            trading_mode="live",
        )
    )
    assert reason is not None
    assert config["migration_status"] == "unresolved"
    assert config["exchange"] == "binance"


def test_margin_is_unresolved_and_keeps_old_fields():
    config, reason = migrate_worker_config(_config(market_type="margin"))
    assert reason == "market_type=margin 没有等价的 Worker 执行路径"
    assert config["migration_status"] == "unresolved"
    assert config["exchange"] == "binance"
    assert config["market_type"] == "margin"
    assert "asset_class" not in config


def test_stock_venue_is_unresolved():
    config, reason = migrate_worker_config(_config(exchange="XSHG", market_type="spot"))
    assert reason is not None
    assert "不支持 stock" in reason
    assert config["migration_status"] == "unresolved"


def test_unknown_venue_is_unresolved():
    config, reason = migrate_worker_config(_config(exchange="SIM"))
    assert reason is not None
    assert "无法从 venue" in reason
    assert config["migration_status"] == "unresolved"


def test_mixed_ids_is_unresolved():
    _config_payload, reason = migrate_worker_config(
        _config(
            instruments_config={
                "type": "instruments",
                "instrument_ids": ["BTCUSDT.BINANCE", "ETHUSDT-PERP.BINANCE"],
            }
        )
    )
    assert reason is not None
    assert "混合" in reason


def test_already_new_is_idempotent():
    config = {
        "asset_class": "crypto",
        "venue": "BINANCE",
        "instrument_class": "swap",
        "instruments_config": {"type": "instruments", "instrument_ids": ["BTCUSDT-PERP.BINANCE"]},
        "interval": "1h",
        "trading_mode": "paper",
    }
    migrated, reason = migrate_worker_config(config)
    assert reason is None
    assert migrated == config


def test_dry_run_does_not_write_and_apply_is_idempotent(tmp_path):
    db_path = _db(
        tmp_path,
        [
            (1, "spot", _config()),
            (2, "margin", _config(market_type="margin")),
        ],
    )
    dry = migrate_db(db_path, apply=False)
    assert (dry.scanned, dry.changed, dry.unresolved_count) == (2, 1, 1)
    assert _read(db_path, 1)["exchange"] == "binance"

    applied = migrate_db(db_path, apply=True)
    assert (applied.scanned, applied.changed, applied.unresolved_count) == (2, 1, 1)
    migrated = _read(db_path, 1)
    assert migrated["instrument_class"] == "spot"
    assert "exchange" not in migrated
    unresolved = _read(db_path, 2)
    assert unresolved["migration_status"] == "unresolved"

    again = migrate_db(db_path, apply=True)
    assert again.changed == 0
    assert again.unchanged == 1
