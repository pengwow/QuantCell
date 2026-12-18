"""K 线读取统一入口：图表 / 行情回放读 parquet（不再读 SQLite）。

- crypto：`data/source/crypto/{spot|future}/klines/{interval}/{SYMBOL}.parquet`
  （`ParquetDataProvider`，落盘时间单位不统一，按量级归一到毫秒出参）；
- stock：`data/source/stock/{venue}/klines/1d/{code}.parquet`（`parquet_store`）；
- futures：`data/source/futures/{venue}/klines/1d/{raw}.parquet`（CFFEX 股指 + 六所商品）。

返回形状与旧 DB 读路径一致：`{success, message, kline_data:[{timestamp(ms), open, close, high, low, volume, turnover}]}`，
升序；`order=asc|desc` 决定窗口内从哪一端取 `limit` 条。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from market.cffex_if import parquet_store as cffex_store
from market.cn_a import parquet_store
from quality.parquet_provider import ParquetDataProvider
from utils import normalize_symbol
from utils.parquet_layout import canonical_venue, crypto_kline_path, legacy_crypto_kline_path

_MARKET_MESSAGE = {
    "crypto": "查询 K 线数据成功",
    "stock": "查询 K 线数据成功",
    "futures": "查询 K 线数据成功",
}


def _to_ns_series(values: pd.Series) -> pd.Series:
    """落盘时间单位可能是 s/ms/us/ns，按量级归一到纳秒。"""
    ts = pd.to_numeric(values, errors="coerce")
    vmax = float(ts.max()) if len(ts) else 0.0
    if vmax and vmax < 1e11:
        ts = ts * 1_000_000_000
    elif vmax and vmax < 1e14:
        ts = ts * 1_000_000
    elif vmax and vmax < 1e17:
        ts = ts * 1_000
    return ts.round().astype("int64")


def _parse_bound_ns(value: str | int | None) -> int | None:
    if value is None or value == "":
        return None
    from utils.timestamp_utils import parse_kline_time_bound_ns

    return int(parse_kline_time_bound_ns(value, "时间"))


def _frame_to_rows(frame: pd.DataFrame) -> list[dict[str, Any]]:
    if frame is None or frame.empty:
        return []
    normalized = frame.copy()
    normalized["timestamp"] = _to_ns_series(normalized["timestamp"])
    normalized = normalized.sort_values("timestamp")
    rows: list[dict[str, Any]] = []
    for record in normalized.to_dict("records"):
        amount = record.get("amount")
        turnover = record.get("turnover")
        # 美股只给量、期货只给万元成交额：空值/NaN 回退到 turnover，再回退 0，
        # 不能把 NaN 透传到 JSON（allow_nan=False 会直接 500）。
        if amount is not None and not pd.isna(amount):
            quote_volume = float(amount)
        elif turnover is not None and not pd.isna(turnover):
            quote_volume = float(turnover)
        else:
            quote_volume = 0.0
        rows.append(
            {
                "timestamp": int(record["timestamp"]) // 1_000_000,
                "open": float(record["open"]),
                "close": float(record["close"]),
                "high": float(record["high"]),
                "low": float(record["low"]),
                "volume": float(record["volume"]),
                "turnover": quote_volume,
            }
        )
    return rows


def get_kline_data(
    symbol: str,
    interval: str,
    market_type: str = "crypto",
    crypto_type: str | None = "spot",
    start_time: str | int | None = None,
    end_time: str | int | None = None,
    limit: int | None = 5000,
    order: str = "desc",
    venue: str | None = None,
) -> dict[str, Any]:
    """按市场读 parquet；没有文件时返回空集（不报错、不造数）。"""
    interval = (interval or "").lower()
    if market_type == "futures":
        if interval != "1d":
            return {"success": True, "message": "期货目前只支持日线（interval=1d）", "kline_data": []}
        frame = cffex_store.read_bars(symbol, interval="1d")
        message = "查询 K 线数据成功" if len(frame) else "本地还没有该合约的日线（先去数据采集）"
    elif market_type == "stock":
        frame = parquet_store.read_bars(symbol, interval="1d")
        message = "查询 K 线数据成功" if len(frame) else "本地还没有该标的的日线（先去数据采集）"
    elif market_type == "crypto":
        candle_type = "spot" if (crypto_type or "spot") == "spot" else "future"
        provider = ParquetDataProvider()
        requested_venue = (venue or "").strip().upper() or None
        if requested_venue:
            requested_venue = canonical_venue(requested_venue)
            if not requested_venue:
                return {"success": False, "message": "交易所不能为空", "kline_data": []}
            raw_symbol = normalize_symbol(symbol)
            venue_file = crypto_kline_path(provider.base_dir, requested_venue, candle_type, interval, raw_symbol)
            legacy_file = legacy_crypto_kline_path(provider.base_dir, candle_type, interval, raw_symbol)
            # 旧布局没有 Venue 段，历史上只由 Binance 写入；显式请求其他交易所时不能把旧文件当作它的数据
            if requested_venue != "BINANCE" and not venue_file.is_file() and legacy_file.is_file():
                return {
                    "success": True,
                    "message": f"本地还没有 {requested_venue} 的 {raw_symbol} {interval} K 线（旧布局仅作 Binance 兼容）",
                    "kline_data": [],
                }
        try:
            frame = provider.get_kline_data(symbol, interval, candle_type, venue=requested_venue)
        except FileNotFoundError:
            return {
                "success": True,
                "message": f"本地还没有 {normalize_symbol(symbol)} {interval} 的 K 线（先去数据采集）",
                "kline_data": [],
            }
        message = "查询 K 线数据成功" if len(frame) else "本地该周期没有 K 线"
    else:
        return {"success": False, "message": f"不支持的市场类型: {market_type}", "kline_data": []}

    if frame.empty:
        return {"success": True, "message": message, "kline_data": []}

    frame = frame.copy()
    frame["timestamp"] = _to_ns_series(frame["timestamp"])
    start_ns = _parse_bound_ns(start_time)
    end_ns = _parse_bound_ns(end_time)
    if start_ns is not None:
        frame = frame[frame["timestamp"] >= start_ns]
    if end_ns is not None:
        frame = frame[frame["timestamp"] <= end_ns]
    frame = frame.sort_values("timestamp")

    size = int(limit or 5000)
    if order == "asc":
        window = frame.head(size)
    else:
        window = frame.tail(size)

    return {"success": True, "message": message, "kline_data": _frame_to_rows(window)}
