"""旧 `crypto_symbols` 行 → `crypto_instruments` 行的纯转换函数。

放在 db 层而不是迁移文件里，是为了让单测直接覆盖转换规则，不依赖
Alembic/SQLite；目录迁移 55（原 54）负责建表并调用这里的合并、降级逻辑。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from instrument_ids import crypto_instrument_id
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.DATABASE)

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
    """把 crypto_symbols 中缺失的数据并入 crypto_instruments，再降级旧表。

    新表已有行以新表为准，不能用整表非空作为跳过条件：上次迁移可能只写入
    一部分，或新表在迁移前已有其他标的。旧表派生 ID 若在旧表内部重复，
    无法判断保留哪一行，必须在任何写入和改名之前报错；若只与新表重复，
    记录审计日志后跳过。旧表不存在表示新库或已完成迁移，保持无操作。
    """
    inspector = sa.inspect(connection)
    if not inspector.has_table("crypto_symbols"):
        return {"legacy_rows": 0, "inserted": 0, "skipped": 1}
    if not inspector.has_table("crypto_instruments"):
        raise RuntimeError("crypto_symbols 存在但 crypto_instruments 不存在，无法迁移")
    if inspector.has_table("crypto_symbols_legacy"):
        raise RuntimeError("crypto_symbols_legacy 已存在，无法降级 crypto_symbols")

    rows = connection.execute(
        sa.text(
            "SELECT id, symbol, base, quote, exchange, active, is_deleted, "
            "precision, limits, type, created_at, updated_at FROM crypto_symbols"
        )
    ).mappings()
    legacy_rows = [dict(row) for row in rows]
    dated_count = sum(is_dated_future(row.get("symbol")) for row in legacy_rows)
    converted = [legacy_crypto_to_row(row) for row in legacy_rows if not is_dated_future(row.get("symbol"))]

    id_counts = Counter(row["instrument_id"] for row in converted)
    duplicates = sorted(instrument_id for instrument_id, count in id_counts.items() if count > 1)
    if duplicates:
        raise RuntimeError(f"crypto_symbols 迁移出现重复 instrument_id: {duplicates}")

    existing_ids = set(connection.execute(sa.text("SELECT instrument_id FROM crypto_instruments")).scalars().all())
    pending = [row for row in converted if row["instrument_id"] not in existing_ids]
    overlapping_ids = sorted({row["instrument_id"] for row in converted} & existing_ids)
    if overlapping_ids:
        logger.warning("crypto_symbols 迁移保留新表已有行，跳过旧表重复 instrument_id: " + ", ".join(overlapping_ids))

    if pending:
        connection.execute(sa.text(_INSERT_SQL), pending)

    # 校验本次需要保留的旧身份全部存在，而不是比较新表总数和本次转换数；
    # 新表在迁移前已有的无关标的不能计入本次插入，也不能造成误判。
    expected_ids = {row["instrument_id"] for row in converted}
    verified_ids = set(connection.execute(sa.text("SELECT instrument_id FROM crypto_instruments")).scalars().all())
    missing_ids = sorted(expected_ids - verified_ids)
    if missing_ids:
        raise RuntimeError(f"crypto_symbols 迁移后缺少 instrument_id: {missing_ids}")

    connection.execute(sa.text("ALTER TABLE crypto_symbols RENAME TO crypto_symbols_legacy"))
    return {
        "legacy_rows": len(legacy_rows),
        "inserted": len(pending),
        "skipped": 0,
        "skipped_dated": dated_count,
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
