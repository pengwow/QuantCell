"""商品期货日线 provider：AKShare 官方日线 + 大商所新浪兜底。

与 CFFEX 一样，网络层与标准化分离：AKShare 只在抓取函数内 import；所有异常、
缺列、空响应和非法数值都转成 ``CnFuturesDataError``，绝不把上游失败解释成
「非交易日零行成功」。
"""

from __future__ import annotations

from importlib.metadata import version
from typing import Any

import pandas as pd

from .parquet_store import day_to_ns
from .share import DATASET_SOURCE, SINA_DATASET_SOURCE, product_of_raw, provider_symbol, sina_symbol

PROVIDER = "akshare"
try:
    PROVIDER_VERSION = version("akshare")
except Exception:  # pragma: no cover - 依赖元数据缺失时只影响追溯字段
    PROVIDER_VERSION = "unknown"
#: 交易所日成交额单位：万元（SHFE/CZCE/GFEX 实测，与 CFFEX 同口径）
TURNOVER_UNIT = "CNY_10k"
SINA_COLUMNS = ("date", "open", "high", "low", "close", "volume", "hold", "settle")


class CnFuturesDataError(RuntimeError):
    """商品期货上游获取、解析或字段校验失败。"""


def source_for(venue: str) -> str:
    return SINA_DATASET_SOURCE if str(venue).strip().upper() == "DCE" else DATASET_SOURCE


def fetch_daily_frame(venue: str, start: str, end: str) -> pd.DataFrame:
    """交易所官方日线（一次调用覆盖区间；大商所不走这里）。"""
    import akshare as ak

    try:
        frame = ak.futures_daily(
            start_date=str(start).replace("-", ""),
            end_date=str(end).replace("-", ""),
            market=str(venue).strip().upper(),
        )
    except Exception as exc:
        raise CnFuturesDataError(f"{venue} 官方日线获取失败 {start}~{end}: {exc}") from exc
    if frame is None:
        raise CnFuturesDataError(f"{venue} 官方日线返回 None {start}~{end}")
    return frame


def fetch_sina_daily(venue: str, raw_symbol: str) -> pd.DataFrame:
    """新浪日线（大商所官方 412 的已验证兜底）。"""
    import akshare as ak

    symbol = sina_symbol(venue, raw_symbol)
    try:
        frame = ak.futures_zh_daily_sina(symbol=symbol)
    except Exception as exc:
        raise CnFuturesDataError(f"新浪日线获取失败 {symbol}: {exc}") from exc
    if frame is None:
        raise CnFuturesDataError(f"新浪日线返回 None {symbol}")
    return frame


def _normalize_sina(frame: pd.DataFrame, raw_symbol: str) -> pd.DataFrame:
    """新浪列名→统一列；无成交额/前结算，用结算价前值补齐。"""
    missing = set(SINA_COLUMNS) - set(frame.columns)
    if missing:
        raise CnFuturesDataError(f"新浪日线缺列: {sorted(missing)}（实际 {list(frame.columns)}）")
    normalized = frame.copy()
    normalized["symbol"] = str(raw_symbol).upper()
    normalized["open_interest"] = normalized["hold"]
    normalized["pre_settle"] = pd.to_numeric(normalized["settle"], errors="coerce").shift(1)
    # 首日没有前结算：用当日结算价占位，避免把 NaN 写进 parquet（质量检查会跳过同日比较）
    normalized["pre_settle"] = normalized["pre_settle"].fillna(pd.to_numeric(normalized["settle"], errors="coerce"))
    normalized["turnover"] = 0.0
    return normalized


def _date_text(value: Any) -> str:
    try:
        return pd.Timestamp(value).strftime("%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise CnFuturesDataError(f"日期无法解析: {value!r}") from exc


def normalize_frame(
    frame: pd.DataFrame,
    *,
    instrument_id: str,
    venue: str,
    source: str,
    start: str | None = None,
    end: str | None = None,
) -> pd.DataFrame:
    """从全市场/单合约 frame 提取目标合约并统一为 parquet 列。"""
    if frame is None or frame.empty:
        raise CnFuturesDataError(f"{instrument_id} 上游返回空表")
    required = {
        "symbol",
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "open_interest",
        "settle",
        "pre_settle",
        "turnover",
    }
    missing = required - set(frame.columns)
    if missing:
        raise CnFuturesDataError(f"{instrument_id} 日线缺列: {sorted(missing)}（实际 {list(frame.columns)}）")

    raw = instrument_id.rsplit(".", 1)[0]
    expected = provider_symbol(venue, raw)
    symbols = frame["symbol"].astype(str).str.strip().str.upper()
    rows = frame.loc[symbols == expected.upper()].copy()
    if rows.empty:
        return pd.DataFrame()
    if len(rows) != len({_date_text(value) for value in rows["date"]}):
        raise CnFuturesDataError(f"{instrument_id} 上游同日出现多行，拒绝选择其中一行")

    rows["trading_date"] = rows["date"].map(_date_text)
    if start:
        rows = rows[rows["trading_date"] >= str(start)[:10]]
    if end:
        rows = rows[rows["trading_date"] <= str(end)[:10]]
    if rows.empty:
        return pd.DataFrame()

    numeric = ("open", "high", "low", "close", "volume", "open_interest", "settle", "pre_settle", "turnover")
    for field in numeric:
        rows[field] = pd.to_numeric(rows[field], errors="coerce")
    # 信任边界：请求到的合约只要有非法值就整段拒绝，不写半套日线
    bad = rows[list(numeric)].isna().any(axis=1)
    if bad.any():
        day = rows.loc[bad, "trading_date"].iloc[0]
        raise CnFuturesDataError(f"{instrument_id} {day} 存在非数值字段")
    if (rows[["open", "high", "low", "close", "settle", "pre_settle"]] <= 0).any(axis=None):
        raise CnFuturesDataError(f"{instrument_id} 存在非正价格/结算价")
    if (
        (rows["high"] < rows[["open", "close", "low"]].max(axis=1))
        | (rows["low"] > rows[["open", "close", "high"]].min(axis=1))
    ).any():
        raise CnFuturesDataError(f"{instrument_id} OHLC 关系非法")
    if (rows[["volume", "open_interest", "turnover"]] < 0).any(axis=None):
        raise CnFuturesDataError(f"{instrument_id} 成交量/持仓量/成交额不能为负")

    rows = rows.sort_values("trading_date").reset_index(drop=True)
    return pd.DataFrame(
        {
            "timestamp": [day_to_ns(day) for day in rows["trading_date"]],
            "open": rows["open"].astype(float),
            "high": rows["high"].astype(float),
            "low": rows["low"].astype(float),
            "close": rows["close"].astype(float),
            "volume": rows["volume"].astype(float),
            # 交易所成交额是万元，amount 统一按 CNY（与 CFFEX 口径一致）
            "amount": rows["turnover"].astype(float) * 10_000,
            "open_interest": rows["open_interest"].astype(float),
            "settle": rows["settle"].astype(float),
            "pre_settle": rows["pre_settle"].astype(float),
            "turnover": rows["turnover"].astype(float),
            "source": source,
            "_product": product_of_raw(raw),
        }
    )


def contract_daily_frame(venue: str, raw_symbol: str, start: str, end: str) -> tuple[pd.DataFrame, str]:
    """单合约日线（DCE 强制走新浪）；返回 ``(frame, source)``。"""
    normalized_venue = str(venue).strip().upper()
    source = source_for(normalized_venue)
    if normalized_venue == "DCE":
        raw_frame = _normalize_sina(fetch_sina_daily(normalized_venue, raw_symbol), raw_symbol)
    else:
        raw_frame = fetch_daily_frame(normalized_venue, start, end)
    instrument_id = f"{str(raw_symbol).upper()}.{normalized_venue}"
    return (
        normalize_frame(
            raw_frame, instrument_id=instrument_id, venue=normalized_venue, source=source, start=start, end=end
        ),
        source,
    )
