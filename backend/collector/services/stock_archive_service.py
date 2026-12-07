"""A 股归档读路径：直接读 parquet（`stock/{venue}/klines/1d/{code}.parquet`）。

与加密 K 线池同一套形状（symbols / meta / data / watermark），区别只有布局：

- market 固定 `cn_a`，symbol = `instrument_id`（`600519.XSHG`）；
- 只有日线（`1d`），分钟线未接入 → 空集；
- meta 现算（行数 / 交易日区间 / 文件数 1 / 字节数），没有 `_meta.json`；
- watermark 的 `storage` 是真实 parquet 文件体积，`storage_supported=True`——
  股票已经是 parquet 存储，不再有「SQLite 不统计字节」的特例。
"""

from __future__ import annotations

from typing import Any

from market.cn_a import parquet_store

STOCK_MARKET = "cn_a"
STOCK_INTERVAL = "1d"


def _ensure_supported(market: str, interval: Any) -> None:
    if market != STOCK_MARKET:
        raise ValueError(f"股票归档 market 只支持 {STOCK_MARKET!r}（收到 {market!r}）")
    # 直接调用 FastAPI 路由时 interval 可能还是 Query 默认对象，非字符串按「未指定」
    if isinstance(interval, str) and interval != STOCK_INTERVAL:
        raise ValueError(f"股票归档只支持 {STOCK_INTERVAL}（收到 {interval!r}）")


def list_symbols(market: str, interval: str | None = None) -> list[str]:
    _ensure_supported(market, interval)
    return parquet_store.list_instruments(interval=STOCK_INTERVAL)


def get_meta(market: str, symbol: str, interval: str | None = None) -> dict[str, Any] | None:
    _ensure_supported(market, interval)
    return parquet_store.get_meta(symbol, interval=STOCK_INTERVAL)


def query_data(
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
    frame = parquet_store.read_bars(symbol, interval=STOCK_INTERVAL)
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
                "amount": float(row.amount),
            }
            for row in page.itertuples(index=False)
        ],
        "truncated": offset + len(page) < total,
    }


def get_watermark() -> dict[str, Any]:
    """股票数据源水位 + 真实 parquet 体积。"""
    payload = parquet_store.get_storage(interval=STOCK_INTERVAL)
    return {
        "watermarks": payload["watermarks"],
        "storage": payload["storage"],
        "total_bytes": payload["total_bytes"],
        "storage_supported": True,
    }
