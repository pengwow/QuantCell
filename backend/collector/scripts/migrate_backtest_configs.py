"""把存量回测任务从 ``trading_mode`` 迁到 ``asset_class + venue`` 契约。

默认 dry-run，只报告将要改动的记录；``--apply`` 才写回 SQLite 与
``data/backtest_tasks/task_*.json``。歧义记录不猜 Venue：原字段保留，另写
``migration_status=unresolved``，重复执行仍会报告同一条歧义而不是悄悄改坏。

用法：
    cd backend
    DB_FILE=$PWD/data/quantcell_sqlite.db \
        python -m collector.scripts.migrate_backtest_configs --dry-run
    DB_FILE=$PWD/data/quantcell_sqlite.db \
        python -m collector.scripts.migrate_backtest_configs --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from instrument_migration import (
    MigrationResolutionError,
    load_overrides,
    migrate_backtest_config,
    migrate_backtest_task_file,
)


@dataclass
class MigrationReport:
    db_scanned: int = 0
    db_changed: int = 0
    files_scanned: int = 0
    files_changed: int = 0
    unresolved: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> int:
        return self.db_changed + self.files_changed

    def as_dict(self) -> dict[str, Any]:
        return {
            "db_scanned": self.db_scanned,
            "db_changed": self.db_changed,
            "files_scanned": self.files_scanned,
            "files_changed": self.files_changed,
            "unresolved": self.unresolved,
            "errors": self.errors,
        }


def _default_data_dir() -> Path:
    override = os.environ.get("QUANTCELL_DATA_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent.parent / "data"


def _default_db_path(data_dir: Path) -> Path:
    override = os.environ.get("DB_FILE")
    if override:
        return Path(override)
    return data_dir / "quantcell_sqlite.db"


def _has_market_fields(config: dict[str, Any]) -> bool:
    return bool(config.get("asset_class") and config.get("venue"))


def _mark_unresolved(config: dict[str, Any], reason: str) -> dict[str, Any]:
    marked = json.loads(json.dumps(config, ensure_ascii=False))
    marked["migration_status"] = "unresolved"
    marked["migration_error"] = reason
    return marked


def _migrate_config(
    config: dict[str, Any],
    *,
    location: str,
    default_venue: str | None,
    overrides: dict[str, str] | None,
) -> tuple[dict[str, Any], bool, str | None]:
    """返回 (新配置, 是否 unresolved, 原因)；已有新字段时为幂等空操作。"""
    if _has_market_fields(config):
        return config, False, None
    try:
        migrated = migrate_backtest_config(
            config,
            location=location,
            default_venue=default_venue,
            overrides=overrides,
        )
    except MigrationResolutionError as exc:
        return _mark_unresolved(config, str(exc)), True, str(exc)
    if not _has_market_fields(migrated):
        reason = "无法从任务记录确定 asset_class/venue；请提供 --default-venue 或 --overrides"
        return _mark_unresolved(config, reason), True, reason
    migrated.pop("migration_status", None)
    migrated.pop("migration_error", None)
    return migrated, False, None


def _migrate_task(
    task: dict[str, Any],
    *,
    location: str,
    default_venue: str | None,
    overrides: dict[str, str] | None,
) -> tuple[dict[str, Any], bool, str | None]:
    config = task.get("config")
    if isinstance(config, dict) and _has_market_fields(config):
        return task, False, None
    if not isinstance(config, dict) or not config:
        if isinstance(task.get("config"), dict):
            reason = "任务没有 config，无法迁移"
            return _mark_unresolved(task, reason), True, reason
        return task, False, None
    try:
        migrated, _ = migrate_backtest_task_file(
            task,
            location=location,
            default_venue=default_venue,
            overrides=overrides,
        )
    except MigrationResolutionError as exc:
        return _mark_unresolved(task, str(exc)), True, str(exc)
    migrated_config = migrated.get("config") or {}
    if not _has_market_fields(migrated_config):
        reason = "无法从任务记录确定 asset_class/venue；请提供 --default-venue 或 --overrides"
        return _mark_unresolved(task, reason), True, reason
    migrated.pop("migration_status", None)
    migrated.pop("migration_error", None)
    return migrated, False, None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


def migrate_backtest_configs(
    *,
    db_path: str | Path,
    tasks_dir: str | Path,
    default_venue: str | None = None,
    overrides: dict[str, str] | None = None,
    apply: bool = False,
) -> MigrationReport:
    report = MigrationReport()
    db_file = Path(db_path)
    if db_file.exists():
        connection = sqlite3.connect(db_file)
        try:
            rows = connection.execute("SELECT id, backtest_config FROM backtest_tasks").fetchall()
            report.db_scanned = len(rows)
            for task_id, raw_config in rows:
                try:
                    config = json.loads(raw_config or "{}")
                except json.JSONDecodeError as exc:
                    report.errors.append(f"db:{task_id}: JSON 解析失败: {exc}")
                    continue
                if not isinstance(config, dict):
                    report.errors.append(f"db:{task_id}: backtest_config 不是对象")
                    continue
                migrated, unresolved, reason = _migrate_config(
                    config,
                    location=f"db:{task_id}",
                    default_venue=default_venue,
                    overrides=overrides,
                )
                if unresolved:
                    report.unresolved.append(f"db:{task_id}: {reason}")
                if migrated == config:
                    continue
                report.db_changed += 1
                if apply:
                    connection.execute(
                        "UPDATE backtest_tasks SET backtest_config = ? WHERE id = ?",
                        (json.dumps(migrated, ensure_ascii=False, default=str), task_id),
                    )
            if apply:
                connection.commit()
        finally:
            connection.close()
    else:
        report.errors.append(f"数据库不存在，跳过 DB: {db_file}")

    task_root = Path(tasks_dir)
    if task_root.exists():
        for task_file in sorted(task_root.glob("task_*.json")):
            report.files_scanned += 1
            try:
                task = json.loads(task_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                report.errors.append(f"{task_file.name}: 读取失败: {exc}")
                continue
            if not isinstance(task, dict):
                report.errors.append(f"{task_file.name}: 任务不是对象")
                continue
            migrated, unresolved, reason = _migrate_task(
                task,
                location=task_file.stem,
                default_venue=default_venue,
                overrides=overrides,
            )
            if unresolved:
                report.unresolved.append(f"{task_file.name}: {reason}")
            if migrated == task:
                continue
            report.files_changed += 1
            if apply:
                _write_json_atomic(task_file, migrated)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只报告改动（默认）")
    mode.add_argument("--apply", action="store_true", help="写回 DB 与任务 JSON")
    parser.add_argument("--default-venue", help="记录完全没有 venue 时使用的数据交易所")
    parser.add_argument("--overrides", help="{旧 raw: SYMBOL.VENUE} 映射 JSON 文件")
    parser.add_argument("--db", help="SQLite 文件，默认 DB_FILE 或 data/quantcell_sqlite.db")
    parser.add_argument("--tasks-dir", help="任务 JSON 目录，默认 data/backtest_tasks")
    args = parser.parse_args(argv)

    data_dir = _default_data_dir()
    report = migrate_backtest_configs(
        db_path=args.db or _default_db_path(data_dir),
        tasks_dir=args.tasks_dir or data_dir / "backtest_tasks",
        default_venue=args.default_venue,
        overrides=load_overrides(args.overrides),
        apply=args.apply,
    )
    print(json.dumps({"apply": args.apply, **report.as_dict()}, ensure_ascii=False, indent=2))
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
