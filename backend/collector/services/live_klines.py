"""实时 K 线拉取（只给提醒评估等运行时用，不写库）。

数据管理的行情存储只有 parquet：这里走 ccxt 直连交易所拿最新 bar，
返回形状与历史读路径一致（毫秒时间戳 + OHLCV），不做任何本地持久化。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from collector.config import get_binance_proxy

logger = logging.getLogger(__name__)

_QUOTES = ("USDT", "USDC", "BUSD", "FDUSD", "BTC", "ETH", "BNB")

# Venue → ccxt 交易所类名；只列已接的（与能力矩阵一致）
_CCXT_EXCHANGES = {"BINANCE": "binance", "OKX": "okx"}


def _to_pair(symbol: str) -> str:
    """`BTCUSDT` → `BTC/USDT`；已带斜杠的原样返回。"""
    text = str(symbol or "").strip()
    if "/" in text:
        return text
    for quote in _QUOTES:
        if text.endswith(quote) and len(text) > len(quote):
            return f"{text[: -len(quote)]}/{quote}"
    return text


def _split_target(target: str) -> tuple[str | None, str, str]:
    """``BTCUSDT-PERP.OKX`` → (venue, raw, "swap")；裸 raw → (None, raw, "spot")。

    旧提醒规则只有 raw，没有 Venue 可推，保持「Binance 现货」的历史口径。
    """
    text = str(target or "").strip()
    if "." not in text:
        return None, text, "spot"
    from instrument_ids import crypto_identity

    raw, venue, instrument_class = crypto_identity(text)
    return venue, raw, instrument_class


def _market_symbol(raw: str, instrument_class: str) -> str:
    """ccxt 统一符号：现货 ``BTC/USDT``，永续 ``BTC/USDT:USDT``。"""
    pair = _to_pair(raw)
    if instrument_class != "swap" or "/" not in pair:
        return pair
    quote = pair.split("/", 1)[1]
    return f"{pair}:{quote}"


def fetch_live_klines(target: str, interval: str, limit: int = 300) -> list[dict[str, Any]]:
    """ccxt 直接拉最新 K 线（毫秒时间戳，升序）；失败返回空表并记日志。

    ``target`` 可以是完整 instrument_id（按 Venue/类别选交易所与符号），
    也可以是旧规则里的裸 raw（按 Binance 现货）。
    """
    import ccxt

    venue, raw_symbol, instrument_class = _split_target(target)
    exchange_name = "binance" if venue is None else _CCXT_EXCHANGES.get(venue)
    if exchange_name is None:
        logger.warning(f"[live_klines] 未接入的 Venue: {venue}（{target}）")
        return []

    exchange = getattr(ccxt, exchange_name)()
    # 代理只对 Binance 有系统配置；其它 Venue 走环境变量（ccxt 默认 trust_env）
    proxy = get_binance_proxy() if venue in (None, "BINANCE") else os.environ.get("https_proxy")
    if proxy:
        exchange.proxies = {"http": proxy, "https": proxy}
    symbol = _market_symbol(raw_symbol, instrument_class)
    try:
        rows = exchange.fetchOHLCV(symbol, interval, limit=limit)
    except Exception as exc:  # 网络/限频/参数错误都按「本次拉不到」处理
        logger.warning(f"[live_klines] 拉取失败 {target} {interval}: {exc}")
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
