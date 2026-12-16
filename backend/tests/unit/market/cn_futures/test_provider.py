"""商品期货 provider：六所官方列归一化 + DCE 新浪兜底（全部 mock 上游）。"""

from __future__ import annotations

from datetime import date

import numpy as np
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


def test_normalize_drops_bad_rows_instead_of_rejecting_contract(monkeypatch):
    frame = _official_frame("RB2605")
    frame.loc[0, "close"] = -1
    monkeypatch.setattr(provider, "fetch_daily_frame", lambda *args, **kwargs: frame)
    normalized, _source = provider.contract_daily_frame("SHFE", "rb2605", "2026-12-14", "2026-12-15")

    assert len(normalized) == 1
    assert normalized["close"].tolist() == [1004.0]
    assert normalized.attrs["dropped_rows"] == 1
    assert normalized.attrs["dropped"][0]["reason"] == "非正价格/结算价"


def test_czce_integer_dates_are_yyyymmdd_not_1970():
    """郑商所 date 列是 int64（20260316），不能当纳秒时间戳解析成 1970-01-01。"""
    frame = pd.DataFrame(
        [
            {
                "symbol": "TA703",
                "date": 20260316,
                "open": 5000,
                "high": 5010,
                "low": 4990,
                "close": 5005,
                "volume": 100,
                "open_interest": 1000,
                "turnover": 200.0,
                "settle": 5002,
                "pre_settle": 4998,
            },
            {
                "symbol": "TA703",
                "date": "20260317",
                "open": 5005,
                "high": 5015,
                "low": 4995,
                "close": 5010,
                "volume": 110,
                "open_interest": 1010,
                "turnover": 220.0,
                "settle": 5008,
                "pre_settle": 5002,
            },
            {
                "symbol": "TA703",
                "date": np.int64(20260318),
                "open": 5010,
                "high": 5020,
                "low": 5000,
                "close": 5015,
                "volume": 120,
                "open_interest": 1020,
                "turnover": 240.0,
                "settle": 5012,
                "pre_settle": 5008,
            },
        ]
    )
    normalized = provider.normalize_frame(
        frame, instrument_id="TA703.CZCE", venue="CZCE", source="exchange_official"
    )

    assert len(normalized) == 3
    from market.cn_futures import parquet_store

    dates = [parquet_store.ns_to_trade_date(int(ts)) for ts in normalized["timestamp"]]
    assert dates == ["2026-03-16", "2026-03-17", "2026-03-18"]
    assert normalized.attrs["dropped_rows"] == 0


def _row(symbol: str, day: Any, **overrides) -> dict:
    row = {
        "symbol": symbol,
        "date": day,
        "open": 100.0,
        "high": 110.0,
        "low": 90.0,
        "close": 105.0,
        "volume": 10,
        "open_interest": 100,
        "turnover": 1.0,
        "settle": 104.0,
        "pre_settle": 103.0,
    }
    row.update(overrides)
    return row


def test_ine_no_trade_day_dropped_and_marked_no_trade():
    """SC2702 2026-02-02/03 无成交：OHLC 空串、volume=0、settle 有值。"""
    frame = pd.DataFrame(
        [
            _row("SC2702", "20260202", open="", high="", low="", volume=0, settle=500.0),
            _row("SC2702", "20260203", open="", high="", low="", volume=0, settle=500.0),
            _row("SC2702", "20260204"),
        ]
    )
    normalized = provider.normalize_frame(
        frame, instrument_id="SC2702.INE", venue="INE", source="exchange_official"
    )

    assert len(normalized) == 1
    assert normalized.attrs["dropped_rows"] == 2
    assert {item["reason"] for item in normalized.attrs["dropped"]} == {"无成交"}
    assert normalized.attrs["no_trade_dates"] == ["2026-02-02", "2026-02-03"]


def test_gfex_zero_ohlc_at_listing_dropped():
    """LC2705 挂牌初期 open/high/low=0 的行不能当有效 bar。"""
    frame = pd.DataFrame(
        [
            _row("LC2705", "20260521", open=0, high=0, low=0, close=0, volume=0, settle=80000.0),
            _row("LC2705", "20260526", open=0, high=0, low=0, close=0, volume=0, settle=80000.0),
            _row("LC2705", "20260527", open=80000.0, high=81000.0, low=79000.0, close=80500.0, settle=80400.0),
        ]
    )
    normalized = provider.normalize_frame(
        frame, instrument_id="LC2705.GFEX", venue="GFEX", source="exchange_official"
    )

    assert len(normalized) == 1
    assert normalized.attrs["dropped_rows"] == 2
    assert normalized.attrs["no_trade_dates"] == ["2026-05-21", "2026-05-26"]


def test_shfe_today_unclosed_bar_dropped_without_marking_no_trade(monkeypatch):
    """以当天为 end 时收盘/结算价为空：丢弃该行，但当天不是无成交日。"""
    monkeypatch.setattr(provider, "_today", lambda: date(2026, 12, 15))
    frame = pd.DataFrame(
        [
            _row("RB2705", "20261214"),
            _row("RB2705", "20261215", close=None, settle=None, volume=50),
        ]
    )
    normalized = provider.normalize_frame(
        frame, instrument_id="RB2705.SHFE", venue="SHFE", source="exchange_official"
    )

    assert len(normalized) == 1
    assert normalized.attrs["dropped_rows"] == 1
    assert normalized.attrs["dropped"][0]["reason"].startswith("当日未收盘")
    assert normalized.attrs["no_trade_dates"] == []



def test_normalize_filters_requested_window():
    frame = _official_frame("RB2605")
    normalized = provider.normalize_frame(
        frame, instrument_id="RB2605.SHFE", venue="SHFE", source="exchange_official", start="2026-12-15"
    )
    assert len(normalized) == 1
    assert normalized["close"].iloc[0] == 1004.0
