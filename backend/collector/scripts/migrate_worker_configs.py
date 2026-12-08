"""把存量 Worker ``trading_config`` 迁到 ``asset_class + venue + instrument_class``。

默认 dry-run；``--apply`` 才写回 SQLite。歧义记录不猜：保留旧字段，写
``migration_status=unresolved`` / ``migration_error``，重复执行仍报告同一条。

用法：
    cd backend
    DB_FILE=$PWD/data/quantcell_sqlite.db \
        python -m collector.scripts.migrate_worker_configs --dry-run
    DB_FILE=$PWD/data/quantcell_sqlite.db \
        python -m collector.scripts.migrate_worker_configs --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from instrument_ids import InstrumentId
from markets.catalog import MarketSelectionError, infer_asset_class

_NEW_FIELDS = ("asset_class", "venue", "instrument_class")
_LEGACY_FIELDS = ("exchange", "market_type")


@dataclass
class MigrationReport:
    scanned: int = 0
    changed: int = 0
    unchanged: int = 0
    unresolved: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def unresolved_count(self) -> int:
        return len(self.unresolved)

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "changed": self.changed,
            "unchanged": self.unchanged,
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


def _mark_unresolved(config: dict[str, Any], reason: str) -> dict[str, Any]:
    marked = json.loads(json.dumps(config, ensure_ascii=False))
    marked["migration_status"] = "unresolved"
    marked["migration_error"] = reason
    return marked


def _has_new_fields(config: dict[str, Any]) -> bool:
    return all(config.get(key) for key in _NEW_FIELDS)


def _instrument_ids(config: dict[str, Any]) -> list[str]:
    section = config.get("instruments_config")
    if not isinstance(section, dict):
        return []
    ids = section.get("instrument_ids")
    return [str(item) for item in ids] if isinstance(ids, list) else []


def _instrument_class_from_id(instrument_id: str) -> str:
    return "swap" if instrument_id.split(".", 1)[0].upper().endswith("-PERP") else "spot"


def migrate_worker_config(
    config: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    """返回 ``(新配置, unresolved_reason)``；reason 为 None 表示成功/无需迁移。

    已有完整新字段时原样返回（幂等）。unresolved 时返回保留旧字段并带 marker 的
    配置，绝不把 market_type=margin 或股票/期货猜成可用市场。
    """
    source = json.loads(json.dumps(config, ensure_ascii=False))
    if _has_new_fields(source) and not any(field in source for field in _LEGACY_FIELDS):
        return source, None
    if any(field in source for field in _NEW_FIELDS):
        reason = "新字段不完整或与旧字段并存，拒绝自动合并"
        return _mark_unresolved(source, reason), reason

    exchange = str(source.get("exchange") or "").strip().upper()
    if not exchange:
        reason = "缺少 exchange，无法确定 venue"
        return _mark_unresolved(source, reason), reason
    try:
        asset = infer_asset_class(exchange)
    except MarketSelectionError as exc:
        reason = f"无法从 venue={exchange} 推导资产类别: {exc}"
        return _mark_unresolved(source, reason), reason
    if asset != "crypto":
        reason = f"Worker 当前不支持 {asset} 市场"
        return _mark_unresolved(source, reason), reason

    raw_market_type = str(source.get("market_type") or "").strip().lower()
    if not raw_market_type:
        reason = "缺少 market_type"
        return _mark_unresolved(source, reason), reason
    if raw_market_type == "margin":
        reason = "market_type=margin 没有等价的 Worker 执行路径"
        return _mark_unresolved(source, reason), reason
    if raw_market_type in {"future", "futures", "swap", "um", "cm"}:
        instrument_class = "swap"
    elif raw_market_type == "spot":
        instrument_class = "spot"
    else:
        reason = f"未知 market_type={raw_market_type!r}"
        return _mark_unresolved(source, reason), reason

    ids = _instrument_ids(source)
    if not ids:
        reason = "instruments_config.instrument_ids 为空"
        return _mark_unresolved(source, reason), reason
    try:
        parsed = [InstrumentId(item) for item in ids]
    except ValueError as exc:
        reason = f"instrument_id 非法: {exc}"
        return _mark_unresolved(source, reason), reason
    wrong_venue = [str(item) for item in parsed if item.venue != exchange]
    if wrong_venue:
        reason = f"标的 venue 与 exchange={exchange} 不一致: {wrong_venue}"
        return _mark_unresolved(source, reason), reason
    id_classes = {_instrument_class_from_id(str(item)) for item in parsed}
    if len(id_classes) != 1:
        reason = "同一 Worker 混合现货与永续 instrument_id"
        return _mark_unresolved(source, reason), reason
    id_class = id_classes.pop()

    trading_mode = str(source.get("trading_mode") or "paper").strip().lower()
    if trading_mode == "paper" and instrument_class == "spot" and id_class == "swap":
        # paper 行情泵一直请求 USDT-M fapi；旧 spot 默认值按实际语义转永续。
        instrument_class = "swap"
    if id_class != instrument_class:
        reason = f"instrument_class={instrument_class} 与 instrument_ids 类别 {id_class} 不一致"
        return _mark_unresolved(source, reason), reason

    migrated = dict(source)
    migrated.pop("exchange", None)
    migrated.pop("market_type", None)
    migrated.pop("migration_status", None)
    migrated.pop("migration_error", None)
    migrated["asset_class"] = asset
    migrated["venue"] = exchange
    migrated["instrument_class"] = instrument_class
    return migrated, None


def migrate_db(
    db_path: Path,
    *,
    apply: bool = False,
    report: MigrationReport | None = None,
) -> MigrationReport:
    report = report or MigrationReport()
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT id, name, trading_config FROM workers ORDER BY id").fetchall()
        updates: list[tuple[int, str]] = []
        for row in rows:
            report.scanned += 1
            worker_id = int(row["id"])
            name = str(row["name"] or "")
            raw = row["trading_config"]
            try:
                config = json.loads(raw or "{}")
            except (TypeError, json.JSONDecodeError) as exc:
                report.errors.append(f"worker {worker_id} ({name}): trading_config 不是合法 JSON: {exc}")
                continue
            if not isinstance(config, dict):
                report.errors.append(f"worker {worker_id} ({name}): trading_config 不是对象")
                continue
            migrated, reason = migrate_worker_config(config)
            if reason is not None:
                report.unresolved.append(f"worker {worker_id} ({name}): {reason}")
                if apply and migrated != config:
                    updates.append((worker_id, json.dumps(migrated, ensure_ascii=False)))
                continue
            if migrated == config:
                report.unchanged += 1
                continue
            report.changed += 1
            if apply:
                updates.append((worker_id, json.dumps(migrated, ensure_ascii=False)))
        if apply and updates:
            with connection:
                connection.executemany(
                    "UPDATE workers SET trading_config = ? WHERE id = ?",
                    [(payload, worker_id) for worker_id, payload in updates],
                )
        return report
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只报告改动（默认）")
    mode.add_argument("--apply", action="store_true", help="写回 SQLite")
    parser.add_argument("--db", help="SQLite 文件，默认 DB_FILE 或 data/quantcell_sqlite.db")
    args = parser.parse_args(argv)

    data_dir = _default_data_dir()
    db_path = Path(args.db) if args.db else _default_db_path(data_dir)
    if not db_path.exists():
        print(f"数据库不存在: {db_path}")
        return 1

    report = migrate_db(db_path, apply=bool(args.apply))
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
