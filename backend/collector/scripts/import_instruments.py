"""标的目录 CSV 导入：写 `stock_instruments` / `futures_instruments`。

用法：
    cd backend
    python -m collector.scripts.import_instruments \
        --asset-class stock --csv ../data/stock_instruments.csv --dry-run
    python -m collector.scripts.import_instruments \
        --asset-class futures --csv ../data/futures_instruments.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from collector.db.models import FuturesInstrument, StockInstrument
from instrument_ids import InstrumentId

HEADER = ["symbol", "venue", "name", "board", "listed_at", "status"]
FUTURES_HEADER = [
    "symbol",
    "venue",
    "name",
    "underlying",
    "multiplier",
    "tick_size",
    "expiry",
    "status",
]
VENUES = {"XSHG", "XSHE", "BJSE"}
FUTURES_VENUES = {"CFFEX", "SHFE", "DCE", "CZCE", "INE", "GFEX"}
BOARDS = {"主板", "创业板", "科创板", "北交所"}
STATUSES = {"active", "suspended", "delisted"}


def _parse_date(value: str, line: int, field: str = "listed_at") -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"第 {line} 行 {field} 不是 YYYY-MM-DD: {text}") from exc


def parse_rows(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """校验并转换 CSV 行；任一行失败整批拒绝。"""
    errors: list[str] = []
    parsed: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for index, raw in enumerate(rows, start=2):  # 第 1 行是表头
        symbol = (raw.get("symbol") or "").strip()
        venue = (raw.get("venue") or "").strip().upper()
        name = (raw.get("name") or "").strip()
        board = (raw.get("board") or "").strip()
        status = (raw.get("status") or "active").strip().lower()

        if not symbol.isdigit() or len(symbol) != 6:
            errors.append(f"第 {index} 行 symbol 必须是 6 位数字: {symbol!r}")
            continue
        if venue not in VENUES:
            errors.append(f"第 {index} 行 venue 必须是 {sorted(VENUES)}: {venue!r}")
            continue
        if not name:
            errors.append(f"第 {index} 行 name 不能为空")
            continue
        if board and board not in BOARDS:
            errors.append(f"第 {index} 行 board 必须是 {sorted(BOARDS)} 或空: {board!r}")
            continue
        if status not in STATUSES:
            errors.append(f"第 {index} 行 status 必须是 {sorted(STATUSES)}: {status!r}")
            continue
        try:
            listed_at = _parse_date(raw.get("listed_at") or "", index)
        except ValueError as exc:
            errors.append(str(exc))
            continue

        key = (symbol, venue)
        if key in seen:
            errors.append(f"第 {index} 行重复的 symbol+venue: {symbol}.{venue}")
            continue
        seen.add(key)

        parsed.append(
            {
                "instrument_id": str(InstrumentId.from_parts(symbol, venue)),
                "symbol": symbol,
                "venue": venue,
                "name": name,
                "board": board or None,
                "listed_at": listed_at,
                "status": status,
            }
        )

    if errors:
        raise ValueError("\n".join(errors))
    return parsed


def upsert(db: Any, rows: list[dict[str, Any]]) -> tuple[int, int]:
    """按 instrument_id upsert；返回 (inserted, updated)。"""
    inserted = 0
    updated = 0
    for row in rows:
        item = db.get(StockInstrument, row["instrument_id"])
        if item is None:
            item = StockInstrument(
                instrument_id=row["instrument_id"],
                asset_class="stock",
                instrument_class="equity",
                venue=row["venue"],
                raw_symbol=row["symbol"],
                name=row["name"],
                status=row["status"],
                listed_at=row["listed_at"],
                board=row["board"],
                lot_size=100,
                currency="CNY",
            )
            db.add(item)
            inserted += 1
        else:
            item.name = row["name"]
            item.status = row["status"]
            item.listed_at = row["listed_at"]
            item.board = row["board"]
            updated += 1
    db.commit()
    return inserted, updated


def _parse_decimal(value: str, field: str, line: int) -> Decimal | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"第 {line} 行 {field} 不是数字: {text}") from exc


def parse_futures_rows(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """校验并转换期货合约 CSV 行；任一行失败整批拒绝。"""
    errors: list[str] = []
    parsed: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for index, raw in enumerate(rows, start=2):
        # 合约代码保留原始大小写：CFFEX 是 IF2603，上期所/大商所是 rb2605，
        # 统一大写会让 raw_symbol 和行情文件名对不上。
        symbol = (raw.get("symbol") or "").strip()
        venue = (raw.get("venue") or "").strip().upper()
        name = (raw.get("name") or "").strip()
        underlying = (raw.get("underlying") or "").strip()
        status = (raw.get("status") or "active").strip().lower()

        if not symbol or len(symbol) > 16 or not symbol.replace("-", "").isalnum():
            errors.append(f"第 {index} 行 symbol 必须是字母数字合约代码: {symbol!r}")
            continue
        if venue not in FUTURES_VENUES:
            errors.append(f"第 {index} 行 venue 必须是 {sorted(FUTURES_VENUES)}: {venue!r}")
            continue
        if not name:
            errors.append(f"第 {index} 行 name 不能为空")
            continue
        if status not in STATUSES:
            errors.append(f"第 {index} 行 status 必须是 {sorted(STATUSES)}: {status!r}")
            continue
        try:
            multiplier = _parse_decimal(raw.get("multiplier") or "", "multiplier", index)
            tick_size = _parse_decimal(raw.get("tick_size") or "", "tick_size", index)
            expiry = _parse_date(raw.get("expiry") or "", index, "expiry")
        except ValueError as exc:
            errors.append(str(exc))
            continue

        key = (symbol, venue)
        if key in seen:
            errors.append(f"第 {index} 行重复的 symbol+venue: {symbol}.{venue}")
            continue
        seen.add(key)

        parsed.append(
            {
                "instrument_id": str(InstrumentId.from_parts(symbol, venue)),
                "symbol": symbol,
                "venue": venue,
                "name": name,
                "underlying": underlying or None,
                "multiplier": multiplier,
                "tick_size": tick_size,
                "expiry": expiry,
                "status": status,
            }
        )

    if errors:
        raise ValueError("\n".join(errors))
    return parsed


def upsert_futures(db: Any, rows: list[dict[str, Any]]) -> tuple[int, int]:
    """按 instrument_id upsert 期货合约；返回 (inserted, updated)。"""
    inserted = 0
    updated = 0
    for row in rows:
        item = db.get(FuturesInstrument, row["instrument_id"])
        if item is None:
            item = FuturesInstrument(
                instrument_id=row["instrument_id"],
                asset_class="futures",
                instrument_class="futures",
                venue=row["venue"],
                raw_symbol=row["symbol"],
                name=row["name"],
                status=row["status"],
                underlying=row["underlying"],
                multiplier=row["multiplier"],
                tick_size=row["tick_size"],
                expiry=row["expiry"],
            )
            db.add(item)
            inserted += 1
        else:
            item.name = row["name"]
            item.status = row["status"]
            item.underlying = row["underlying"]
            item.multiplier = row["multiplier"]
            item.tick_size = row["tick_size"]
            item.expiry = row["expiry"]
            updated += 1
    db.commit()
    return inserted, updated


def _read_csv(path: Path, header: list[str] = HEADER) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != header:
            raise ValueError(f"CSV 表头必须为 {header}，实际为 {reader.fieldnames}")
        return list(reader)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导入标的目录（股票 / 期货）")
    parser.add_argument("--asset-class", required=True, choices=["stock", "futures"])
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    is_futures = args.asset_class == "futures"
    try:
        raw_rows = _read_csv(args.csv, FUTURES_HEADER if is_futures else HEADER)
        rows = parse_futures_rows(raw_rows) if is_futures else parse_rows(raw_rows)
    except (OSError, ValueError) as exc:
        print(f"导入失败:\n{exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"校验通过：{len(rows)} 行（dry-run，不写库）")
        return 0

    from collector.db.connection import init_db
    from collector.db.database import SessionLocal

    # CLI 可能在空库/旧库上首次执行：走与启动一致的建表 + 迁移 + 目录搬迁。
    init_db()
    with SessionLocal() as db:
        inserted, updated = upsert_futures(db, rows) if is_futures else upsert(db, rows)
    print(f"导入完成：新增 {inserted} 行，更新 {updated} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
