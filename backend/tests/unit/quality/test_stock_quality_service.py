"""A 股日线质量：交易日连续性 + 一致性维如实 skipped（读 parquet）。"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

from market.cn_a import parquet_store
from market.us import parquet_store as us_store
from market.us.calendar import us_date_to_utc_ns
from quality.stock_quality_service import check_stock_quality

INSTRUMENT = "600519.XSHG"
US_INSTRUMENT = "AAPL.XNAS"


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture()
def us_stock_store(tmp_path, monkeypatch):
    monkeypatch.setattr(us_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


def _add_day(day: str, close: float = 100.0, instrument: str = INSTRUMENT) -> None:
    """按落盘口径写入：交易日 00:00 CST == 前一日 16:00 UTC。"""
    ts = int(datetime.fromisoformat(f"{day}T00:00:00+08:00").timestamp() * 1_000_000_000)
    parquet_store.save_bars(
        instrument,
        pd.DataFrame(
            [
                {
                    "timestamp": ts,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000,
                    "amount": 1000 * close,
                    "source": "akshare_tx",
                }
            ]
        ),
    )


def test_weekday_series_has_no_gap(store):
    # 2026-11-02(一) ~ 11-06(五) + 11-09(一) 11-10(二)：工作日连续，周末不算缺口
    for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10"):
        _add_day(day)

    result = check_stock_quality(INSTRUMENT)

    assert result["supported"] is True
    assert result["asset_class"] == "stock"
    assert result["total_records"] == 7
    assert result["details"]["continuity"]["status"] == "pass"
    assert result["details"]["continuity"]["missing_records"] == 0
    assert result["time_range"] == {"start": "2026-11-02", "end": "2026-11-10"}
    # 一致性维是 skipped，不参与通过数统计
    assert result["details"]["consistency"]["status"] == "skipped"
    assert result["summary"]["checks_total"] == 4
    assert result["summary"]["checks_passed"] == 4
    assert result["summary"]["skipped"] == ["consistency"]
    assert result["summary"]["grade"] == "A"


def test_missing_weekday_is_reported_not_silently_passed(store):
    for day in ("2026-11-02", "2026-11-03", "2026-11-06"):
        _add_day(day)

    result = check_stock_quality(INSTRUMENT)

    continuity = result["details"]["continuity"]
    assert continuity["status"] == "fail"
    assert continuity["missing_dates"] == ["2026-11-04", "2026-11-05"]


def test_duplicate_rows_fail_uniqueness(store):
    """写入器会去重；这里绕过 writer 手写重复行，验证检查器能识别历史脏文件。"""
    _add_day("2026-11-02")
    path = parquet_store.instrument_path(INSTRUMENT)
    frame = pd.read_parquet(path)
    dup = pd.concat([frame, frame], ignore_index=True)
    dup.to_parquet(path, engine="pyarrow", index=False)
    parquet_store._clear_cache() if hasattr(parquet_store, "_clear_cache") else None

    result = check_stock_quality(INSTRUMENT)

    assert result["details"]["uniqueness"]["status"] == "fail"
    assert result["details"]["uniqueness"]["duplicate_count"] == 2


def test_empty_series_is_declared_empty(store):
    result = check_stock_quality(INSTRUMENT)

    assert result["status"] == "empty"
    assert result["total_records"] == 0
    assert result["message"]


def test_non_a_share_symbol_is_rejected(store):
    with pytest.raises(ValueError):
        check_stock_quality("BTCUSDT.BINANCE")


def test_date_range_filter(store):
    for day in ("2026-11-02", "2026-11-03", "2026-11-04"):
        _add_day(day)

    result = check_stock_quality(INSTRUMENT, start="2026-11-03", end="2026-11-04")

    assert result["total_records"] == 2
    assert result["time_range"] == {"start": "2026-11-03", "end": "2026-11-04"}


def test_trading_date_uses_market_timezone(store):
    """回归：16:00 UTC 的落盘值必须还原成次日（CST 交易日），而不是前一天。"""
    _add_day("2026-11-02")
    frame = parquet_store.read_bars(INSTRUMENT)
    assert parquet_store.trading_date(int(frame.iloc[0]["timestamp"])) == "2026-11-02"


def _add_us_day(day: str) -> None:
    us_store.save_bars(
        US_INSTRUMENT,
        pd.DataFrame(
            [
                {
                    "timestamp": us_date_to_utc_ns(day),
                    "open": 200.0,
                    "high": 200.0,
                    "low": 200.0,
                    "close": 200.0,
                    "volume": 1000,
                    "amount": None,
                    "source": "akshare_sina_us",
                }
            ]
        ),
    )


def test_us_quality_uses_us_holiday_calendar(store, us_stock_store):
    """美股连续性按真实交易日：周末/节假日不算缺口，返回 market=us。"""
    # 2026-12-04(五) ~ 12-07(一)：跨周末但没有缺口
    for day in ("2026-12-04", "2026-12-07"):
        _add_us_day(day)

    result = check_stock_quality(US_INSTRUMENT, market="us")

    assert result["market"] == "us"
    assert result["total_records"] == 2
    continuity = result["details"]["continuity"]
    assert continuity["status"] == "pass"
    assert continuity["calendar"] == "us_holidays"
    assert continuity["holidays_excluded"] is True
    assert result["time_range"] == {"start": "2026-12-04", "end": "2026-12-07"}
    # 一致性维仍是 skipped，理由换成 qfq 口径
    assert result["details"]["consistency"]["status"] == "skipped"
    assert "qfq" in result["details"]["consistency"]["reason"]


def test_us_quality_reports_missing_trade_day(store, us_stock_store):
    for day in ("2026-12-07", "2026-12-09"):
        _add_us_day(day)

    result = check_stock_quality(US_INSTRUMENT, market="us")

    assert result["details"]["continuity"]["status"] == "fail"
    assert result["details"]["continuity"]["missing_dates"] == ["2026-12-08"]


def test_us_quality_rejects_cn_a_symbol(store, us_stock_store):
    with pytest.raises(ValueError):
        check_stock_quality(INSTRUMENT, market="us")


def test_unknown_quality_market_rejected():
    with pytest.raises(ValueError):
        check_stock_quality(US_INSTRUMENT, market="hk")
