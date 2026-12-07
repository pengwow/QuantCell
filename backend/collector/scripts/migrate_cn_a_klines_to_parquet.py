"""把存量 `cn_a_daily_klines`（SQLite）迁移到 parquet，K 线存储从此只有 parquet。

用法：
    cd backend
    python -m collector.scripts.migrate_cn_a_klines_to_parquet --dry-run
    python -m collector.scripts.migrate_cn_a_klines_to_parquet

幂等：按 `(instrument_id, timestamp)` 合并去重，重复执行新增 0 行。
迁移后旧表不再被读写（可随后手工 DROP）；脚本不会删除数据库文件。
"""

from __future__ import annotations

import argparse
import sys

import pandas as pd

import strategy.models  # 补齐 Worker→Strategy 关系，否则独立脚本里 mapper 配置失败
import worker.models
from collector.db.database import SessionLocal, init_database_config
from collector.db.models import CnADailyKline
from market.cn_a import parquet_store


def migrate(dry_run: bool = False) -> dict[str, int]:
    init_database_config()  # 独立脚本没有 app 启动流程，需自行绑定数据库
    db = SessionLocal()
    try:
        rows = db.query(CnADailyKline).order_by(CnADailyKline.instrument_id, CnADailyKline.timestamp).all()
        if not rows:
            return {"symbols": 0, "rows": 0, "added": 0}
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
        symbols = frame["instrument_id"].nunique()
        added = 0
        for instrument_id, part in frame.groupby("instrument_id"):
            bars = part.drop(columns=["instrument_id"])
            if dry_run:
                existing = parquet_store.read_bars(str(instrument_id))
                before = set(existing["timestamp"].tolist()) if len(existing) else set()
                added += len(set(bars["timestamp"].tolist()) - before)
            else:
                added += parquet_store.save_bars(str(instrument_id), bars)
        return {"symbols": int(symbols), "rows": len(frame), "added": added}
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="cn_a_daily_klines → parquet 迁移")
    parser.add_argument("--dry-run", action="store_true", help="只统计将写入的行数，不落盘")
    args = parser.parse_args()
    result = migrate(dry_run=args.dry_run)
    prefix = "将迁移" if args.dry_run else "已迁移"
    print(f"{prefix}: {result['symbols']} 个标的 / {result['rows']} 行，新增 {result['added']} 行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
