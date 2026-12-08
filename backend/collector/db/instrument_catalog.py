"""旧 `crypto_symbols` 行 → `crypto_instruments` 行的纯转换函数。

放在 db 层而不是迁移文件里，是为了让单测直接覆盖转换规则，不依赖
Alembic/SQLite；迁移 54 只负责建表、批量写入和 legacy 降级。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from instrument_ids import crypto_instrument_id

CRYPTO_INSTRUMENT_CLASSES = frozenset({"spot", "swap"})
INSTRUMENT_STATUSES = frozenset({"active", "suspended", "delisted"})


def crypto_instrument_class(legacy_type: Any) -> str:
    """ccxt market type → catalog instrument_class。

    ccxt 的 future（交割）暂时并入 swap；需要区分时再扩 instrument_class，
    不在本次迁移里猜。
    """
    value = str(legacy_type or "").strip().lower()
    return "swap" if value in {"swap", "future"} else "spot"


def is_dated_future(raw_symbol: Any) -> bool:
    """ccxt 交割合约（`BTC/USDT:USDT-260626`）—— raw 尾部带 6 位到期日。

    catalog 的 instrument_class 只有 spot/swap（交割暂并入 swap，见
    `crypto_instrument_class`），交割合约剥掉结算后缀后会和同名永续折叠成
    同一个 `-PERP` ID。本系统不采交割合约，故迁移 / 同步都跳过它们，而不是
    让它们覆盖永续行（曾经因此撞 UNIQUE(instrument_id) 起不来）。
    """
    return bool(re.search(r"-\d{6}$", str(raw_symbol or "").strip()))


def crypto_status(active: Any, is_deleted: Any) -> str:
    """旧双布尔 → 单状态；is_deleted 优先于 active。"""
    if bool(is_deleted):
        return "delisted"
    if not bool(active):
        return "suspended"
    return "active"


def legacy_crypto_to_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """把一行旧 crypto_symbols 转成 crypto_instruments 的插入字典。

    - venue 统一大写；
    - instrument_id 由 InstrumentId 生成，不手拼；
    - spot/swap 同 raw symbol 时靠 instrument_class 区分，ID 分别是
      BTCUSDT.BINANCE / BTCUSDT-PERP.BINANCE。
    """
    venue = str(row.get("exchange") or "").strip().upper()
    raw_symbol = str(row.get("symbol") or "").strip()
    if not venue:
        raise ValueError(f"crypto_symbols.id={row.get('id')}: exchange 为空，无法生成 instrument_id")
    if not raw_symbol:
        raise ValueError(f"crypto_symbols.id={row.get('id')}: symbol 为空，无法生成 instrument_id")

    instrument_class = crypto_instrument_class(row.get("type"))
    # ccxt swap 的 raw 形如 BTC/USDT:USDT；结算后缀不属于身份，先剥掉。
    identity_symbol = raw_symbol.split(":", 1)[0]
    instrument_id = str(crypto_instrument_id(identity_symbol, venue, instrument_class))

    now = datetime.now(UTC)
    created_at = row.get("created_at") or now
    updated_at = row.get("updated_at") or created_at

    return {
        "instrument_id": instrument_id,
        "asset_class": "crypto",
        "instrument_class": instrument_class,
        "venue": venue,
        "raw_symbol": raw_symbol,
        "name": raw_symbol,
        "status": crypto_status(row.get("active", True), row.get("is_deleted", False)),
        "listed_at": None,
        "delisted_at": None,
        "base": row.get("base"),
        "quote": row.get("quote"),
        "precision": row.get("precision"),
        "limits": row.get("limits"),
        "created_at": created_at,
        "updated_at": updated_at,
    }


_INSERT_SQL = """
INSERT INTO crypto_instruments (
    instrument_id, asset_class, instrument_class, venue, raw_symbol, name,
    status, listed_at, delisted_at, base, quote, precision, limits,
    created_at, updated_at
) VALUES (
    :instrument_id, :asset_class, :instrument_class, :venue, :raw_symbol, :name,
    :status, :listed_at, :delisted_at, :base, :quote, :precision, :limits,
    :created_at, :updated_at
)
"""


def migrate_legacy_crypto(connection: sa.Connection) -> dict[str, int]:
    """把 crypto_symbols 数据搬进 crypto_instruments，并降级旧表。

    幂等：新表已有数据时跳过（启动时 create_all 可能已建空表）；
    旧表不存在时也跳过（新库 / 已迁移）。仅供启动流程和迁移 54 调用。
    """
    inspector = sa.inspect(connection)
    if not inspector.has_table("crypto_symbols"):
        return {"legacy_rows": 0, "inserted": 0, "skipped": 1}
    if not inspector.has_table("crypto_instruments"):
        raise RuntimeError("crypto_symbols 存在但 crypto_instruments 不存在，无法迁移")

    existing = connection.execute(sa.text("SELECT COUNT(*) FROM crypto_instruments")).scalar_one()
    if existing:
        return {"legacy_rows": existing, "inserted": 0, "skipped": 1}
    if inspector.has_table("crypto_symbols_legacy"):
        raise RuntimeError("crypto_symbols_legacy 已存在，无法降级 crypto_symbols")

    rows = connection.execute(
        sa.text(
            "SELECT symbol, base, quote, exchange, active, is_deleted, "
            "precision, limits, type, created_at, updated_at FROM crypto_symbols"
        )
    ).mappings()
    legacy_rows = [dict(row) for row in rows]
    dated = [row for row in legacy_rows if is_dated_future(row.get("symbol"))]
    converted = [legacy_crypto_to_row(row) for row in legacy_rows if not is_dated_future(row.get("symbol"))]

    duplicates = sorted(
        value for value, count in Counter(row["instrument_id"] for row in converted).items() if count > 1
    )
    if duplicates:
        raise RuntimeError(f"crypto_symbols 迁移出现重复 instrument_id: {duplicates}")

    if converted:
        connection.execute(sa.text(_INSERT_SQL), converted)

    old_count = connection.execute(sa.text("SELECT COUNT(*) FROM crypto_symbols")).scalar_one()
    new_count = connection.execute(sa.text("SELECT COUNT(*) FROM crypto_instruments")).scalar_one()
    if new_count != len(converted):
        raise RuntimeError(f"crypto_symbols 迁移行数不一致: 应插入 {len(converted)}，实际 {new_count}")

    connection.execute(sa.text("ALTER TABLE crypto_symbols RENAME TO crypto_symbols_legacy"))
    return {
        "legacy_rows": old_count,
        "inserted": new_count,
        "skipped": 0,
        "skipped_dated": len(dated),
    }


INSTRUMENT_VIEW_SQL = """
CREATE VIEW instruments AS
SELECT instrument_id, asset_class, instrument_class, venue, raw_symbol,
       name, status, listed_at, delisted_at
FROM crypto_instruments
UNION ALL
SELECT instrument_id, asset_class, instrument_class, venue, raw_symbol,
       name, status, listed_at, delisted_at
FROM stock_instruments
UNION ALL
SELECT instrument_id, asset_class, instrument_class, venue, raw_symbol,
       name, status, listed_at, delisted_at
FROM futures_instruments
"""


def ensure_instrument_view(connection: sa.Connection) -> None:
    """建/重建跨资产只读视图。

    新库由 `create_all` 建表、不经过迁移 54，所以启动时也要补视图；
    DROP + CREATE 而不是 IF NOT EXISTS，保证视图列随代码更新。
    """
    connection.execute(sa.text("DROP VIEW IF EXISTS instruments"))
    connection.execute(sa.text(INSTRUMENT_VIEW_SQL))
