"""存量回测任务迁移：DB + task JSON、歧义不猜、重复执行幂等。"""

import json
import sqlite3
from pathlib import Path

from collector.scripts.migrate_backtest_configs import migrate_backtest_configs


def _task(config: dict, task_id: str = "t1") -> dict:
    return {"id": task_id, "config": config, "status": "completed"}


def _seed(db: Path, tasks: dict[str, dict]) -> None:
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE backtest_tasks (id TEXT PRIMARY KEY, backtest_config TEXT)")
    for task_id, config in tasks.items():
        connection.execute(
            "INSERT INTO backtest_tasks VALUES (?, ?)", (task_id, json.dumps(config))
        )
    connection.commit()
    connection.close()


def test_migrates_equity_crypto_spot_and_swap(tmp_path):
    db, task_dir = tmp_path / "test.db", tmp_path / "tasks"
    task_dir.mkdir()
    _seed(
        db,
        {
            "eq": {"instrument_ids": ["600000.XSHG"], "trading_mode": "equity", "market": "cn_a"},
            "spot": {"instrument_ids": ["BTCUSDT.BINANCE"], "trading_mode": "spot"},
            "swap": {"instrument_ids": ["BTCUSDT-PERP.BINANCE"], "trading_mode": "futures", "market": "um"},
        },
    )
    (task_dir / "task_eq.json").write_text(
        json.dumps(_task({"instrument_ids": ["600000.XSHG"], "trading_mode": "equity", "market": "cn_a"})),
        encoding="utf-8",
    )
    report = migrate_backtest_configs(db_path=db, tasks_dir=task_dir, apply=True)
    assert report.db_changed == 3 and report.files_changed == 1

    connection = sqlite3.connect(db)
    configs = {row[0]: json.loads(row[1]) for row in connection.execute("SELECT id, backtest_config FROM backtest_tasks")}
    connection.close()
    assert configs["eq"]["asset_class"] == "stock" and configs["eq"]["venue"] == "XSHG"
    assert configs["spot"]["instrument_class"] == "spot"
    assert configs["swap"]["instrument_class"] == "swap" and configs["swap"]["settle"] == "usd_margin"
    for config in configs.values():
        assert "trading_mode" not in config and "market" not in config

    migrated_task = json.loads((task_dir / "task_eq.json").read_text(encoding="utf-8"))
    assert migrated_task["config"]["asset_class"] == "stock"
    assert migrated_task["config"]["instrument_class"] == "equity"


def test_sim_execution_venue_is_not_data_venue(tmp_path):
    db, task_dir = tmp_path / "test.db", tmp_path / "tasks"
    _seed(db, {"sim": {"instrument_ids": ["BTCUSDT.BINANCE"], "venue": "SIM", "trading_mode": "spot"}})
    report = migrate_backtest_configs(db_path=db, tasks_dir=task_dir, apply=True)
    assert report.db_changed == 1
    connection = sqlite3.connect(db)
    config = json.loads(connection.execute("SELECT backtest_config FROM backtest_tasks").fetchone()[0])
    connection.close()
    assert config["venue"] == "BINANCE"


def test_ambiguous_task_is_marked_not_guessed(tmp_path):
    db, task_dir = tmp_path / "test.db", tmp_path / "tasks"
    task_dir.mkdir()
    _seed(db, {"amb": {"symbols": ["BTCUSDT"], "trading_mode": "spot"}})
    (task_dir / "task_amb.json").write_text(
        json.dumps(_task({"symbols": ["BTCUSDT"], "trading_mode": "spot"}, "amb")), encoding="utf-8"
    )
    report = migrate_backtest_configs(db_path=db, tasks_dir=task_dir, apply=True)
    assert report.unresolved
    connection = sqlite3.connect(db)
    config = json.loads(connection.execute("SELECT backtest_config FROM backtest_tasks").fetchone()[0])
    connection.close()
    assert config["migration_status"] == "unresolved"
    assert "asset_class" not in config
    assert json.loads((task_dir / "task_amb.json").read_text(encoding="utf-8"))["migration_status"] == "unresolved"


def test_default_venue_resolves_ambiguity_and_second_apply_is_noop(tmp_path):
    db, task_dir = tmp_path / "test.db", tmp_path / "tasks"
    _seed(db, {"amb": {"symbols": ["BTCUSDT"], "trading_mode": "spot"}})
    first = migrate_backtest_configs(db_path=db, tasks_dir=task_dir, default_venue="BINANCE", apply=True)
    assert first.db_changed == 1 and not first.unresolved
    second = migrate_backtest_configs(db_path=db, tasks_dir=task_dir, default_venue="BINANCE", apply=True)
    assert second.db_changed == 0 and second.files_changed == 0
