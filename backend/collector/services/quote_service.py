"""数据管理「行情标的」页的报价补充（A 股 / 期货）。

- A 股：akshare ``stock_zh_a_spot_sina`` 全市场快照（代码形如 ``sh600519``），
  字段 最新价 / 涨跌额 / 涨跌幅 / 成交量(股) / 成交额(元) / 时间戳(HH:MM:SS)。
- 期货：复用目录同步的 akshare ``futures_fee_ctp``（六所全部挂牌合约，自带
  最新价 / 上日结算价 / 成交量 / 持仓量 / 更新时间）；涨跌幅按
  ``(最新价 - 上日结算价) / 上日结算价`` 计算。
- 两者都是全市场快照：进程内缓存 60s（并发单飞），抓取失败降级为空快照并缓存
  10s；报价只是列表辅助列，失败不阻塞目录，也不补 0 / 不伪造。
- 美股暂无稳定批量免费源（东财 push2 被限流，us_sync 已记录否决），不做。
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from typing import Any

from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

_TTL_SECONDS = 60.0
_RETRY_SECONDS = 10.0
_STOCK_VENUE_PREFIX = {"XSHG": "sh", "XSHE": "sz", "BJSE": "bj"}

# kind -> (单调时钟抓取时刻, 行情 map, 行情时间)
_cache: dict[str, tuple[float, dict[str, dict[str, Any]], str | None]] = {}
_cache_lock = threading.Lock()


def clear_quote_cache() -> None:
    """清空快照缓存（单测用）。"""
    with _cache_lock:
        _cache.clear()


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return None if math.isnan(number) or math.isinf(number) else number


def _clean_time(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text.lower() in {"nan", "nat", "none"} else text


def _fetch_stock_spot() -> tuple[dict[str, dict[str, Any]], str | None]:
    import akshare as ak

    frame = ak.stock_zh_a_spot_sina()
    quotes: dict[str, dict[str, Any]] = {}
    latest_time = ""
    for record in frame.to_dict("records"):
        code = str(record.get("代码") or "").strip().lower()
        price = _number(record.get("最新价"))
        if not code or price is None or price <= 0:
            continue
        quote_time = _clean_time(record.get("时间戳"))
        if quote_time and quote_time > latest_time:
            latest_time = quote_time
        quotes[code] = {
            "price": price,
            "change": _number(record.get("涨跌额")),
            "change_percent": _number(record.get("涨跌幅")),
            "volume": _number(record.get("成交量")),
            "amount": _number(record.get("成交额")),
            "open_interest": None,
        }
    return quotes, latest_time or None


def _fetch_futures_spot() -> tuple[dict[str, dict[str, Any]], str | None]:
    import akshare as ak

    frame = ak.futures_fee_ctp()
    quotes: dict[str, dict[str, Any]] = {}
    latest_time = ""
    for record in frame.to_dict("records"):
        venue = str(record.get("交易所") or "").strip().upper()
        symbol = str(record.get("合约代码") or "").strip().upper()
        price = _number(record.get("最新价"))
        if not venue or not symbol or price is None or price <= 0:
            continue
        prev_settle = _number(record.get("上日结算价"))
        change = change_percent = None
        if prev_settle is not None and prev_settle > 0:
            change = price - prev_settle
            change_percent = change / prev_settle * 100
        quote_time = _clean_time(record.get("更新时间"))
        if quote_time and quote_time > latest_time:
            latest_time = quote_time
        quotes[f"{venue}:{symbol}"] = {
            "price": price,
            "change": change,
            "change_percent": change_percent,
            "volume": _number(record.get("成交量")),
            "amount": None,
            "open_interest": _number(record.get("持仓量")),
        }
    return quotes, latest_time or None


def _snapshot(
    kind: str, fetcher: Callable[[], tuple[dict[str, dict[str, Any]], str | None]]
) -> tuple[dict[str, dict[str, Any]], str | None]:
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(kind)
        if cached is not None:
            fetched_at, quotes, as_of = cached
            if now - fetched_at < (_TTL_SECONDS if quotes else _RETRY_SECONDS):
                return quotes, as_of
        try:
            quotes, as_of = fetcher()
        except Exception as exc:
            logger.warning(f"获取行情快照失败（{kind}）: {exc}")
            quotes, as_of = {}, None
        _cache[kind] = (time.monotonic(), quotes, as_of)
        return quotes, as_of


def _split_instrument_id(value: str) -> tuple[str, str]:
    symbol, separator, venue = str(value or "").strip().rpartition(".")
    if not separator or not symbol or not venue:
        return "", ""
    return symbol, venue.upper()


def get_stock_quotes(market: str, instrument_ids: list[str]) -> dict[str, Any]:
    normalized_market = (market or "cn_a").strip().lower()
    if normalized_market != "cn_a":
        return {"market": normalized_market, "as_of": None, "items": []}
    quotes, as_of = _snapshot("stock", _fetch_stock_spot)
    items: list[dict[str, Any]] = []
    for instrument_id in instrument_ids:
        symbol, venue = _split_instrument_id(instrument_id)
        prefix = _STOCK_VENUE_PREFIX.get(venue)
        quote = quotes.get(f"{prefix}{symbol}") if prefix and symbol else None
        if quote:
            items.append({"instrument_id": instrument_id, **quote})
    return {"market": normalized_market, "as_of": as_of, "items": items}


def get_futures_quotes(instrument_ids: list[str]) -> dict[str, Any]:
    quotes, as_of = _snapshot("futures", _fetch_futures_spot)
    items: list[dict[str, Any]] = []
    for instrument_id in instrument_ids:
        symbol, venue = _split_instrument_id(instrument_id)
        quote = quotes.get(f"{venue}:{symbol.upper()}") if symbol and venue else None
        if quote:
            items.append({"instrument_id": instrument_id, **quote})
    return {"as_of": as_of, "items": items}
