"""AKShare 新浪美股日线 provider：qfq 前复权，网络/标准化分离（离线可测）。

akshare 仅在网络层函数内 import，避免拖慢启动（与 cn_a provider 同模式）。
输出统一 UsDailyBar（timestamp UTC ns + OHLCV float），qfq 价已含拆股/分红。
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from market.us.calendar import us_date_to_utc_ns

PROVIDER_VERSION = "akshare_sina_us"


class UsKlineFetchError(RuntimeError):
    """美股日线获取/标准化失败（网络、空数据、缺列、非法 OHLCV）。"""


@dataclass(frozen=True, slots=True)
class UsDailyBar:
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float


def _validate_ohlcv(o, h, low, c, v) -> None:
    vals = [o, h, low, c]
    if any(x is None or not (x > 0) for x in vals):
        raise UsKlineFetchError(f"非法 OHLC: {vals}")
    if h < low or h < o or h < c or low > o or low > c:
        raise UsKlineFetchError(f"OHLC 关系非法: o={o} h={h} l={l} c={c}")
    if v is None or v < 0:
        raise UsKlineFetchError(f"非法成交量: {v}")


def fetch_us_daily(raw_symbol: str, start_date: str, end_date: str) -> list[UsDailyBar]:
    """抓 sina qfq 日线并标准化为 [start,end] 内 UsDailyBar。失败抛 UsKlineFetchError。"""
    # 函数内 import：akshare 重依赖，仅下载分支使用，避免拖慢启动。
    import akshare as ak

    try:
        df = ak.stock_us_hist_sina(symbol=raw_symbol, period="daily", adjust="qfq")
    except Exception as exc:
        raise UsKlineFetchError(f"新浪美股日线获取失败 {raw_symbol}: {exc}") from exc
    if df is None or df.empty:
        raise UsKlineFetchError(f"{raw_symbol} 新浪返回空数据")
    return normalize_us_daily(df, start_date, end_date)


def normalize_us_daily(df: pd.DataFrame, start_date: str, end_date: str) -> list[UsDailyBar]:
    """标准化（离线可测）：列校验 → 日期过滤 → OHLCV 校验 → UsDailyBar。"""
    required = {"date", "open", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing:
        raise UsKlineFetchError(f"新浪美股缺列: {sorted(missing)}（实际 {list(df.columns)}）")
    bars: list[UsDailyBar] = []
    for row in df.itertuples(index=False):
        day = str(row.date)[:10]
        if not (start_date <= day <= end_date):
            continue
        try:
            o, h, low, c, v = (
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                float(row.volume),
            )
        except (TypeError, ValueError) as exc:
            raise UsKlineFetchError(f"{day} OHLCV 非数值: {exc}") from exc
        _validate_ohlcv(o, h, low, c, v)
        bars.append(UsDailyBar(us_date_to_utc_ns(day), o, h, low, c, v))
    if not bars:
        raise UsKlineFetchError(f"{start_date}~{end_date} 区间内无美股日线")
    bars.sort(key=lambda b: b.timestamp)
    return bars
