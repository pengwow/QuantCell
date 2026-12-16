"""期货归档读路径：直接读 parquet（`futures/{venue}/klines/1d/{raw}.parquet`）。

与股票归档同一套形状（symbols / meta / data / watermark / coverage），区别只有布局：

- symbol = `instrument_id`（`IF2512.CFFEX` / `rb2605.SHFE`）；
- 只有日线（`1d`），分钟线未接入 → 空集；
- meta 现算（行数 / 交易日区间 / 文件数 1 / 字节数），没有 `_meta.json`；
- 交易日还原时区固定 Asia/Shanghai；
- 行内保留结算价 / 前结算价 / 持仓量 / 成交额（万元）等期货扩展列；
- 主力连续在 `futures/{venue}/main/{product}.parquet`，只列不混进合约 symbols。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from collector.db.models import FuturesInstrument
from market.cffex_if import parquet_store
from market.cn_futures.main_series import list_main_series as _list_main_series
from market.cn_futures.share import ALL_FUTURES_VENUES, futures_spec

FUTURES_INTERVAL = "1d"
FUTURES_VENUES = ALL_FUTURES_VENUES


def _check_interval(interval: Any) -> None:
    # 直接调用 FastAPI 路由时 interval 可能还是 Query 默认对象，非字符串按「未指定」
    if isinstance(interval, str) and interval != FUTURES_INTERVAL:
        raise ValueError(f"期货归档只支持 {FUTURES_INTERVAL}（收到 {interval!r}）")


def _number(value: Any) -> float | None:
    """NaN/None → None，避免 NaN 透传到 JSON（allow_nan=False 会 500）。"""
    if value is None or pd.isna(value):
        return None
    return float(value)


def list_symbols(interval: str | None = None) -> list[str]:
    _check_interval(interval)
    return parquet_store.list_instruments(interval=FUTURES_INTERVAL, venues=FUTURES_VENUES)


def list_main_series(venue: str | None = None) -> list[dict[str, str]]:
    """已生成的主力连续序列（不伪装成具体合约，单独列出）。"""
    return _list_main_series(venue)


def get_meta(symbol: str, interval: str | None = None) -> dict[str, Any] | None:
    _check_interval(interval)
    return parquet_store.get_meta(symbol, interval=FUTURES_INTERVAL)


def query_data(
    symbol: str,
    start_time: int,
    end_time: int,
    limit: int = 1000,
    offset: int = 0,
    interval: str | None = None,
) -> dict[str, Any]:
    """按毫秒窗口分页读取日线；形状与 `archive_service.query_data` 一致。"""
    _check_interval(interval)
    frame = parquet_store.read_bars(symbol, interval=FUTURES_INTERVAL)
    start_ns = int(start_time) * 1_000_000
    end_ns = int(end_time) * 1_000_000
    frame = frame[(frame["timestamp"] >= start_ns) & (frame["timestamp"] <= end_ns)]
    total = len(frame)
    page = frame.iloc[offset : offset + limit]
    return {
        "total": total,
        "rows": [
            {
                "timestamp": int(row.timestamp) // 1_000_000,
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "amount": _number(row.amount),
                "open_interest": _number(row.open_interest),
                "settle": _number(row.settle),
                "pre_settle": _number(row.pre_settle),
                "turnover": _number(row.turnover),
            }
            for row in page.itertuples(index=False)
        ],
        "truncated": offset + len(page) < total,
    }


def get_watermark() -> dict[str, Any]:
    """期货数据源水位 + 真实 parquet 体积（六所合并）。"""
    payload = parquet_store.get_storage(interval=FUTURES_INTERVAL, venues=FUTURES_VENUES)
    return {
        "watermarks": payload["watermarks"],
        "storage": payload["storage"],
        "total_bytes": payload["total_bytes"],
        "storage_supported": True,
    }


def get_coverage(instrument_ids: list[str]) -> list[dict[str, Any]]:
    """按合约批量查询日线覆盖；目录里有但没文件 → has_data=false（不造 0 行）。"""
    items: list[dict[str, Any]] = []
    for instrument_id in instrument_ids:
        spec = futures_spec(instrument_id)  # 非期货代码在这里显式拒绝
        meta = parquet_store.get_meta(spec.instrument_id, interval=FUTURES_INTERVAL)
        items.append(
            {
                "instrument_id": spec.instrument_id,
                "raw_symbol": spec.raw_symbol,
                "has_data": meta is not None,
                "rows": (meta or {}).get("total_rows", 0),
                "earliest_date": (meta or {}).get("earliest_date"),
                "latest_date": (meta or {}).get("latest_date"),
                "bytes": (meta or {}).get("bytes", 0),
            }
        )
    return items


def get_coverage_summary(db, venue: str | None = None) -> dict[str, Any]:
    """全市场覆盖率汇总：目录 active 数 / 已采集数 / 行数 / 日期区间 / 磁盘体积。"""
    normalized_venue = str(venue).strip().upper() if isinstance(venue, str) and venue else None
    query = db.query(FuturesInstrument.instrument_id).filter(FuturesInstrument.status == "active")
    if normalized_venue:
        query = query.filter(FuturesInstrument.venue == normalized_venue)
    active = {row[0] for row in query.all()}
    collected = set(parquet_store.list_instruments(interval=FUTURES_INTERVAL, venues=FUTURES_VENUES))
    if normalized_venue:
        collected = {value for value in collected if value.endswith(f".{normalized_venue}")}
    payload = parquet_store.get_storage(interval=FUTURES_INTERVAL, venues=FUTURES_VENUES)
    watermark = payload["watermarks"][0] if payload["watermarks"] else {}
    return {
        "asset_class": "futures",
        "venue": normalized_venue,
        "market": "cffex_if" if normalized_venue == "CFFEX" else "cn_futures",
        "interval": FUTURES_INTERVAL,
        "instrument_count": len(active),
        "collected_count": len(collected),
        "missing_count": len(active - collected),
        "total_rows": watermark.get("total_rows", 0),
        "earliest_date": watermark.get("earliest_date"),
        "latest_date": watermark.get("latest_date"),
        "total_bytes": payload["total_bytes"],
    }
