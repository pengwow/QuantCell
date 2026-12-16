"""商品期货 provider：六所官方列归一化 + DCE 新浪兜底（全部 mock 上游）。"""

from __future__ import annotations

import pandas as pd
import pytest

from market.cn_futures import provider


def _official_frame(symbol: str, *, base: float = 1000.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "symbol": symbol,
                "date": "20261214",
                "open": base,
                "high": base + 10,
                "low": base - 10,
                "close": base + 2,
                "volume": 100,
                "open_interest": 1000,
                "turnover": 200.0,
                "settle": base + 1,
                "pre_settle": base - 1,
                "variety": symbol.rstrip("0123456789"),
            },
            {
                "symbol": symbol,
                "date": "20261215",
                "open": base + 2,
                "high": base + 12,
                "low": base - 8,
                "close": base + 4,
                "volume": 120,
                "open_interest": 1100,
                "turnover": 240.0,
                "settle": base + 3,
                "pre_settle": base + 1,
                "variety": symbol.rstrip("0123456789"),
            },
        ]
    )


@pytest.mark.parametrize(
    ("venue", "instrument_id", "symbol"),
    [
        ("SHFE", "RB2605.SHFE", "RB2605"),
        ("CZCE", "SR605.CZCE", "SR605"),
        ("INE", "SC2601.INE", "SC2601"),
        ("GFEX", "LC2607.GFEX", "LC2607"),
    ],
)
def test_official_venues_normalized(monkeypatch, venue, instrument_id, symbol):
    monkeypatch.setattr(provider, "fetch_daily_frame", lambda *args, **kwargs: _official_frame(symbol))
    frame, source = provider.contract_daily_frame(venue, instrument_id.rsplit(".", 1)[0], "2026-12-14", "2026-12-15")

    assert source == "exchange_official"
    assert len(frame) == 2
    assert list(frame.columns)[:12] == [
        "timestamp",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "open_interest",
        "settle",
        "pre_settle",
        "turnover",
        "source",
    ]
    assert frame["source"].tolist() == ["exchange_official", "exchange_official"]
    # 交易所成交额是万元 → amount 统一 CNY
    assert frame["amount"].tolist() == [200.0 * 10_000, 240.0 * 10_000]
    assert frame["timestamp"].dtype == "int64"


def _sina_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"date": "2026-12-14", "open": 2800, "high": 2820, "low": 2790, "close": 2810, "volume": 10, "hold": 900, "settle": 2805},
            {"date": "2026-12-15", "open": 2810, "high": 2830, "low": 2800, "close": 2820, "volume": 12, "hold": 950, "settle": 2815},
        ]
    )


def test_dce_uses_sina_and_derives_pre_settle(monkeypatch):
    monkeypatch.setattr(provider, "fetch_sina_daily", lambda venue, raw: _sina_frame())
    frame, source = provider.contract_daily_frame("DCE", "m2605", "2026-12-14", "2026-12-15")

    assert source == "sina"
    assert frame["source"].tolist() == ["sina", "sina"]
    assert frame["open_interest"].tolist() == [900.0, 950.0]
    # 首日前结算用当日结算价占位；第二日严格等于前一日结算价
    assert frame["pre_settle"].tolist() == [2805.0, 2805.0]
    assert frame["turnover"].tolist() == [0.0, 0.0]


def test_dce_never_uses_official_endpoint(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("DCE 不应调用官方 futures_daily")

    monkeypatch.setattr(provider, "fetch_daily_frame", _boom)
    monkeypatch.setattr(provider, "fetch_sina_daily", lambda venue, raw: _sina_frame())
    frame, source = provider.contract_daily_frame("DCE", "m2605", "2026-12-14", "2026-12-15")
    assert source == "sina" and len(frame) == 2


def test_normalize_rejects_bad_values(monkeypatch):
    frame = _official_frame("RB2605")
    frame.loc[0, "close"] = -1
    monkeypatch.setattr(provider, "fetch_daily_frame", lambda *args, **kwargs: frame)
    with pytest.raises(provider.CnFuturesDataError, match=r"非正价格|OHLC"):
        provider.contract_daily_frame("SHFE", "rb2605", "2026-12-14", "2026-12-15")


def test_normalize_filters_requested_window():
    frame = _official_frame("RB2605")
    normalized = provider.normalize_frame(
        frame, instrument_id="RB2605.SHFE", venue="SHFE", source="exchange_official", start="2026-12-15"
    )
    assert len(normalized) == 1
    assert normalized["close"].iloc[0] == 1004.0
