"""把遗留 SQLite K 线表迁到 parquet，并删除旧表。

处理的表：`crypto_spot_klines` / `crypto_future_klines` / `stock_klines` /
`cn_a_daily_klines`。K 线唯一存储从此只有 parquet（见
docs/design/2026-12-07-kline-storage-parquet-unified.md）。

用法：
    cd backend
    python -m collector.scripts.migrate_legacy_klines_and_drop --dry-run
    python -m collector.scripts.migrate_legacy_klines_and_drop

策略：
- crypto：按 (symbol, interval) 分组，时间戳逐行按量级归一为 ns，写入
  `crypto/{spot|future}/klines/{interval}/{symbol}.parquet`；已有文件优先，
  DB 只补缺失时间点（历史 DB 是缓存，不能覆盖 parquet 里更完整的数据）。
- cn_a：按 instrument_id 合并进 `stock/{venue}/klines/1d`。
- 旧 `stock_klines` 无 venue/source，无法确定落盘目录：仅当表为空时允许继续，
  有数据则中止并提示人工处理。
- 写盘后逐表回读校验，确认 DB 里每个时间点都已存在才 DROP；dry-run 不写盘。
"""

from __future__ import annotations

import argparse
import sys

import pandas as pd
from sqlalchemy import inspect, text

import strategy.models  # 补齐 Worker→Strategy 关系，否则独立脚本里 mapper 配置失败
import worker.models
from collector.db.database import SessionLocal, init_database_config
from market.cn_a import parquet_store
from utils import get_source_data_dir
from utils.parquet_utils import append_to_parquet, load_from_parquet
from utils.timestamp_utils import to_nanoseconds

LEGACY_TABLES = {
    "crypto_spot_klines": "spot",
    "crypto_future_klines": "future",
}


def _crypto_frame(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    frame = pd.DataFrame(
        [
            {
                "symbol": str(row.symbol).replace("/", ""),
                "interval": str(row.interval),
                "timestamp": to_nanoseconds(int(row.timestamp)),
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
            }
            for row in rows
        ]
    )
    return frame


def _existing_timestamps_ns(path) -> set[int]:
    existing = load_from_parquet(path)
    if existing is None or existing.empty or "timestamp" not in existing.columns:
        return set()
    return {to_nanoseconds(int(value)) for value in existing["timestamp"].tolist()}


def _merge_crypto(frame: pd.DataFrame, market: str, dry_run: bool = False) -> tuple[int, int]:
    """返回 (目标文件数, 新增行数)。已有 parquet 优先，DB 只补缺口。"""
    root = get_source_data_dir() / "crypto" / market / "klines"
    files = 0
    added = 0
    for (symbol, interval), part in frame.groupby(["symbol", "interval"], sort=True):
        path = root / str(interval) / f"{symbol}.parquet"
        files += 1
        known = _existing_timestamps_ns(path)
        missing = part[~part["timestamp"].isin(known)]
        if missing.empty:
            continue
        added += len(missing)
        if not dry_run:
            append_to_parquet(missing, path)
    return files, added


def _merge_cn_a(rows: list) -> tuple[int, int]:
    if not rows:
        return 0, 0
    frame = pd.DataFrame(
        [
            {
                "instrument_id": row.instrument_id,
                "timestamp": int(row.timestamp),
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "amount": float(row.amount),
                "source": row.source,
            }
            for row in rows
        ]
    )
    added = 0
    for instrument_id, part in frame.groupby("instrument_id", sort=True):
        bars = part.drop(columns=["instrument_id"])
        added += parquet_store.save_bars(str(instrument_id), bars)
    return int(frame["instrument_id"].nunique()), added


def _verify_crypto(rows: list, market: str) -> int:
    """回读校验：DB 里每个 (symbol, interval, timestamp) 都必须能在 parquet 找到（每个文件只读一次）。"""
    frame = _crypto_frame(rows)
    root = get_source_data_dir() / "crypto" / market / "klines"
    missing = 0
    for (symbol, interval), part in frame.groupby(["symbol", "interval"], sort=True):
        path = root / str(interval) / f"{symbol}.parquet"
        known = _existing_timestamps_ns(path)
        missing += int((~part["timestamp"].isin(known)).sum())
    return missing


def _verify_cn_a(rows: list) -> int:
    missing = 0
    by_instrument: dict[str, set[int]] = {}
    for row in rows:
        by_instrument.setdefault(str(row.instrument_id), set()).add(int(row.timestamp))
    for instrument_id, stamps in by_instrument.items():
        existing = parquet_store.read_bars(instrument_id)
        known = set(existing["timestamp"].tolist()) if len(existing) else set()
        missing += len(stamps - known)
    return missing


def migrate(dry_run: bool = False) -> dict[str, int]:
    init_database_config()
    db = SessionLocal()
    stats = {"tables": 0, "rows": 0, "added": 0, "files": 0, "missing": 0}
    try:
        inspector = inspect(db.get_bind())
        existing_tables = set(inspector.get_table_names())
        legacy = {name: market for name, market in LEGACY_TABLES.items() if name in existing_tables}
        has_stock = "stock_klines" in existing_tables
        has_cn_a = "cn_a_daily_klines" in existing_tables

        if has_stock:
            stock_count = db.execute(text("SELECT COUNT(*) FROM stock_klines")).scalar_one()
            if stock_count:
                raise RuntimeError(
                    f"stock_klines 有 {stock_count} 行但缺 venue/source，无法确定 parquet 目录；"
                    "请先人工导出或确认可丢弃后再迁移"
                )
            stats["tables"] += 1

        for table, market in legacy.items():
            rows = db.execute(
                text(f"SELECT symbol, interval, timestamp, open, high, low, close, volume FROM {table}")
            ).all()
            stats["tables"] += 1
            stats["rows"] += len(rows)
            if not rows:
                continue
            files, added = _merge_crypto(_crypto_frame(rows), market, dry_run=dry_run)
            stats["files"] += files
            stats["added"] += added
            if not dry_run:
                stats["missing"] += _verify_crypto(rows, market)
            print(f"{table}: {len(rows)} 行 → {files} 个文件，将新增 {added} 行")

        cn_a_rows: list = []
        if has_cn_a:
            cn_a_rows = db.execute(
                text(
                    "SELECT instrument_id, timestamp, open, high, low, close, volume, amount, source "
                    "FROM cn_a_daily_klines"
                )
            ).all()
            stats["tables"] += 1
            stats["rows"] += len(cn_a_rows)
            if cn_a_rows:
                if dry_run:
                    added = sum(len(row) for row in [cn_a_rows])
                    print(f"cn_a_daily_klines: {len(cn_a_rows)} 行（dry-run 不核对缺口）")
                else:
                    symbols, added = _merge_cn_a(cn_a_rows)
                    stats["files"] += symbols
                    stats["added"] += added
                    stats["missing"] += _verify_cn_a(cn_a_rows)
                    print(f"cn_a_daily_klines: {len(cn_a_rows)} 行 → {symbols} 个标的，新增 {added} 行")

        if stats["missing"]:
            raise RuntimeError(f"回读校验发现 {stats['missing']} 行未落盘，已中止，未删除任何表")

        if not dry_run:
            for table in [*legacy, "stock_klines", "cn_a_daily_klines"]:
                if table in existing_tables:
                    db.execute(text(f"DROP TABLE {table}"))
                    print(f"已删除旧表 {table}")
            db.commit()
    finally:
        db.close()
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="遗留 SQLite K 线 → parquet，并删除旧表")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写盘也不删表")
    args = parser.parse_args()
    try:
        result = migrate(dry_run=args.dry_run)
    except RuntimeError as exc:
        print(f"中止：{exc}", file=sys.stderr)
        return 1
    prefix = "将迁移" if args.dry_run else "已迁移"
    print(
        f"{prefix}: {result['tables']} 张表 / {result['rows']} 行，"
        f"新增 {result['added']} 行到 {result['files']} 个文件"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
