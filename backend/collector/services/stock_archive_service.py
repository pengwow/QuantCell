"""股票归档读路径：直接读 parquet（`stock/{venue}/klines/1d/{symbol}.parquet`）。

与加密 K 线池同一套形状（symbols / meta / data / watermark），区别只有布局：

- market ∈ {cn_a, us}：按市场分派 parquet store（CNY 沪深京 vs USD 纽交所/纳斯达克）；
- symbol = `instrument_id`（`600519.XSHG` / `AAPL.XNAS`）；
- 只有日线（`1d`），分钟线未接入 → 空集；
- meta 现算（行数 / 交易日区间 / 文件数 1 / 字节数），没有 `_meta.json`；
- 交易日还原时区随市场走（us 用 ET，跨日边界才对得上）；
- watermark 的 `storage` 是真实 parquet 文件体积，`storage_supported=True`。
"""

from __future__ import annotations

from typing import Any

from market.cn_a import parquet_store as cn_a_store
from market.us import parquet_store as us_store

STOCK_MARKETS: tuple[str, ...] = ("cn_a", "us")
STOCK_INTERVAL = "1d"


def _store(market: str):
    """市场 → parquet store；测试 patch 这个分派点。

    直接调用路由函数时 market 可能还是 FastAPI 的 Query 默认对象，非字符串按缺省 cn_a。
    """
    key = market if isinstance(market, str) else "cn_a"
    if key == "us":
        return us_store
    if key == "cn_a":
        return cn_a_store
    raise ValueError(f"股票归档 market 只支持 {', '.join(STOCK_MARKETS)}（收到 {market!r}）")


def _ensure_supported(market: str, interval: Any):
    store = _store(market)
    # 直接调用 FastAPI 路由时 interval 可能还是 Query 默认对象，非字符串按「未指定」
    if isinstance(interval, str) and interval != STOCK_INTERVAL:
        raise ValueError(f"股票归档只支持 {STOCK_INTERVAL}（收到 {interval!r}）")
    return store


def list_symbols(market: str, interval: str | None = None) -> list[str]:
    store = _ensure_supported(market, interval)
    return store.list_instruments(interval=STOCK_INTERVAL)


def get_meta(market: str, symbol: str, interval: str | None = None) -> dict[str, Any] | None:
    store = _ensure_supported(market, interval)
    return store.get_meta(symbol, interval=STOCK_INTERVAL)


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
    store = _ensure_supported(market, interval)
    frame = store.read_bars(symbol, interval=STOCK_INTERVAL)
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
                # 美股没有成交额字段（新浪只给量），空值原样返回，前端显示「—」
                "amount": float(row.amount) if row.amount is not None else None,
            }
            for row in page.itertuples(index=False)
        ],
        "truncated": offset + len(page) < total,
    }


def get_watermark(market: str) -> dict[str, Any]:
    """股票数据源水位 + 真实 parquet 体积（按市场分开统计，不混算）。"""
    store = _store(market)
    payload = store.get_storage(interval=STOCK_INTERVAL)
    return {
        "watermarks": payload["watermarks"],
        "storage": payload["storage"],
        "total_bytes": payload["total_bytes"],
        "storage_supported": True,
    }
