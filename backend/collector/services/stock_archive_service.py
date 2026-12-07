"""A 股归档读路径：数据在 SQLite（`cn_a_daily_klines`），不是 parquet。

「历史行情浏览」对 crypto 读本地 parquet（`kline_browse_service`），A 股没有 parquet
归档根，但数据确实已入库，所以这里按同一套 symbols / meta / data 形状从 DB 读：

- market 固定 `cn_a`（与 `stock/{venue}/klines` 归档约定区分：读路径不按交易所拆目录）；
- symbol = `instrument_id`（`600519.XSHG`），DB 里就是按它索引；
- 只有日线（`1d`），分钟线未接入 → 返回空集而不是假装有；
- meta 的 `file_count` 为 0 且带 `storage_type=sqlite`：没有 parquet 文件，不要拿 0 冒充文件数；
- 行时间戳给毫秒（与归档行同单位），内部 ns 只用于比较。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from collector.db.models import CnADailyKline

STOCK_MARKET = "cn_a"
STOCK_INTERVAL = "1d"
MARKET_TZ = ZoneInfo("Asia/Shanghai")


def _ensure_supported(market: str, interval: str | None) -> None:
    if market != STOCK_MARKET:
        raise ValueError(f"股票归档 market 只支持 {STOCK_MARKET!r}（收到 {market!r}）")
    # 直接调用 FastAPI 路由时 interval 可能还是 Query 默认对象，非字符串一律按「未指定」处理
    if isinstance(interval, str) and interval != STOCK_INTERVAL:
        raise ValueError(f"股票归档只支持 {STOCK_INTERVAL}（收到 {interval!r}）")


def _trading_date(ns: int) -> str:
    """UTC 纳秒 → 交易日（市场时区）日期。

    落库口径是「交易日 00:00 CST」的 UTC 纳秒（前一天 16:00Z），
    直接取 UTC 日期会整体早一天，必须转市场时区。
    """
    return datetime.fromtimestamp(ns / 1_000_000_000, tz=UTC).astimezone(MARKET_TZ).date().isoformat()


def list_symbols(db: Session, market: str, interval: str | None = None) -> list[str]:
    """已有日线的 instrument_id（按字母序，与归档 symbols 同形状）。"""
    _ensure_supported(market, interval)
    rows = (
        db.query(CnADailyKline.instrument_id)
        .distinct()
        .order_by(CnADailyKline.instrument_id)
        .all()
    )
    return [row[0] for row in rows]


def get_meta(db: Session, market: str, symbol: str, interval: str | None = None) -> dict[str, Any] | None:
    """单个标的的覆盖摘要；没有数据返回 None（与 parquet 分支一致）。"""
    _ensure_supported(market, interval)
    count, earliest, latest, updated = (
        db.query(
            func.count(CnADailyKline.id),
            func.min(CnADailyKline.timestamp),
            func.max(CnADailyKline.timestamp),
            func.max(CnADailyKline.updated_at),
        )
        .filter(CnADailyKline.instrument_id == symbol)
        .one()
    )
    if not count:
        return None
    return {
        "symbol": symbol,
        "kind": "kline",
        "market": market,
        "earliest_date": _trading_date(int(earliest)),
        "latest_date": _trading_date(int(latest)),
        "total_rows": int(count),
        "file_count": 0,
        "corrupt_dates": [],
        "updated_at": updated.isoformat() if updated else "",
        "storage_type": "sqlite",
    }


def query_data(
    db: Session,
    market: str,
    symbol: str,
    start_time: int,
    end_time: int,
    limit: int = 1000,
    offset: int = 0,
    interval: str | None = None,
) -> dict[str, Any]:
    """按毫秒窗口分页读取日线；形状与 `archive_service.query_data` 一致。"""
    _ensure_supported(market, interval)
    start_ns = int(start_time) * 1_000_000
    end_ns = int(end_time) * 1_000_000
    window = (CnADailyKline.instrument_id == symbol, CnADailyKline.timestamp.between(start_ns, end_ns))
    total = db.query(func.count(CnADailyKline.id)).filter(*window).scalar() or 0
    rows = (
        db.query(CnADailyKline)
        .filter(*window)
        .order_by(CnADailyKline.timestamp)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "total": int(total),
        "rows": [
            {
                "timestamp": int(row.timestamp) // 1_000_000,
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "amount": float(row.amount),
            }
            for row in rows
        ],
        "truncated": offset + len(rows) < total,
    }


def get_watermark(db: Session) -> dict[str, Any]:
    """股票数据源水位：行数 / 标的数可见，磁盘占用不统计（SQLite 非 parquet）。

    `storage` 留空 + `storage_supported=False`：没有按 kind 分目录的字节数可读，
    不要给 0 B 让报告看起来「已统计」。
    """
    count, symbols, earliest, latest = (
        db.query(
            func.count(CnADailyKline.id),
            func.count(func.distinct(CnADailyKline.instrument_id)),
            func.min(CnADailyKline.timestamp),
            func.max(CnADailyKline.timestamp),
        ).one()
    )
    watermarks: list[dict[str, Any]] = []
    if count:
        watermarks.append(
            {
                "kind": "kline",
                "symbol_count": int(symbols),
                "total_rows": int(count),
                "storage_type": "sqlite",
                "earliest_date": _trading_date(int(earliest)),
                "latest_date": _trading_date(int(latest)),
            }
        )
    return {
        "watermarks": watermarks,
        "storage": [],
        "total_bytes": 0,
        "storage_supported": False,
    }
