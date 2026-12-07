"""实时 K 线拉取（只给提醒评估等运行时用，不写库）。

数据管理的行情存储只有 parquet：这里走 ccxt 直连交易所拿最新 bar，
返回形状与历史读路径一致（毫秒时间戳 + OHLCV），不做任何本地持久化。
"""

from __future__ import annotations

import logging
from typing import Any

from collector.config import get_binance_proxy

logger = logging.getLogger(__name__)

_QUOTES = ("USDT", "USDC", "BUSD", "FDUSD", "BTC", "ETH", "BNB")


def _to_pair(symbol: str) -> str:
    """`BTCUSDT` → `BTC/USDT`；已带斜杠的原样返回。"""
    text = str(symbol or "").strip()
    if "/" in text:
        return text
    for quote in _QUOTES:
        if text.endswith(quote) and len(text) > len(quote):
            return f"{text[: -len(quote)]}/{quote}"
    return text


def fetch_live_klines(symbol: str, interval: str, limit: int = 300) -> list[dict[str, Any]]:
    """ccxt 直接拉最新 K 线（毫秒时间戳，升序）；失败返回空表并记日志。"""
    import ccxt

    exchange = ccxt.binance()
    proxy = get_binance_proxy()
    if proxy:
        exchange.proxies = {"http": proxy, "https": proxy}
    try:
        rows = exchange.fetchOHLCV(_to_pair(symbol), interval, limit=limit)
    except Exception as exc:  # 网络/限频/参数错误都按「本次拉不到」处理
        logger.warning(f"[live_klines] 拉取失败 {symbol} {interval}: {exc}")
        return []
    return [
        {
            "timestamp": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "turnover": 0.0,
        }
        for row in rows
    ]
