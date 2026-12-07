"""A 股交易日历与回测数据准备门禁测试。

覆盖 AC-3/AC-8：日历覆盖与缺失交易日拒绝、公司行为“检测到即拒绝”、
查询失败/未覆盖即拒绝、结果元数据状态区分 none_detected 与 unverified。
全部离线：样本来自 tests/fixtures/akshare/ 冻结响应。
"""

import json
from pathlib import Path

import pandas as pd
import pytest

from market.cn_a.gate import (
    CnDataGateError,
    CorporateActionCheck,
    check_corporate_actions,
    check_trading_day_completeness,
    load_cn_trading_calendar,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "akshare"


@pytest.fixture
def calendar():
    payload = json.loads((FIXTURES / "calendar_trade_date_hist_sina.json").read_text(encoding="utf-8"))
    return load_cn_trading_calendar(payload["trade_dates"])


@pytest.fixture
def dividend_df() -> pd.DataFrame:
    payload = json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))
    return pd.DataFrame(payload["rows"])


def _rights_empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["公告日期", "配股方案", "除权日"])


def _share_changes_empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["公告日期", "变动日期", "变动原因"])


def _check(dividend_df, start="2025-12-01", end="2025-12-05", **overrides):
    """统一补齐两类外部事件表，避免每个用例重复构造无关数据。"""
    kwargs = {
        "rights_issue_records": _rights_empty(),
        "share_change_records": _share_changes_empty(),
    }
    kwargs.update(overrides)
    return check_corporate_actions(dividend_df, "600000", start, end, **kwargs)


def test_calendar_contains_weekdays_and_covers_range(calendar) -> None:
    assert "2025-12-01" in calendar
    assert "2025-12-05" in calendar
    assert calendar.covers("2025-12-01", "2025-12-05")
    assert not calendar.covers("2026-12-30", "2027-01-05")


def test_completeness_passes_when_all_trade_days_present(calendar) -> None:
    observed = {"2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"}
    check_trading_day_completeness(calendar, "2025-12-01", "2025-12-05", observed)


def test_completeness_rejects_missing_trade_day(calendar) -> None:
    observed = {"2025-12-01", "2025-12-02", "2025-12-04", "2025-12-05"}
    with pytest.raises(CnDataGateError, match="2025-12-03"):
        check_trading_day_completeness(calendar, "2025-12-01", "2025-12-05", observed)


def test_completeness_rejects_duplicate_or_out_of_range(calendar) -> None:
    with pytest.raises(CnDataGateError, match="重复"):
        check_trading_day_completeness(
            calendar,
            "2025-12-01",
            "2025-12-05",
            ["2025-12-01", "2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"],
        )
    with pytest.raises(CnDataGateError, match="覆盖"):
        check_trading_day_completeness(calendar, "2026-12-30", "2027-01-05", {"2026-12-30"})


@pytest.mark.parametrize("extra_day", ["2025-12-06", "2025-11-28"])
def test_completeness_rejects_non_trading_or_out_of_range_extra_bar(calendar, extra_day) -> None:
    observed = {"2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05", extra_day}
    with pytest.raises(CnDataGateError, match="请求区间外或非交易日"):
        check_trading_day_completeness(calendar, "2025-12-01", "2025-12-05", observed)


def test_corporate_actions_none_detected_outside_ex_dates(dividend_df) -> None:
    check = _check(dividend_df)
    assert isinstance(check, CorporateActionCheck)
    assert check.status == "none_detected"
    assert check.source == "akshare_stock_history_dividend_detail"


def test_corporate_actions_reject_when_ex_date_in_range(dividend_df) -> None:
    with pytest.raises(CnDataGateError, match="2025-07-16"):
        _check(dividend_df, "2025-07-01", "2025-07-31")


def test_corporate_actions_reject_unknown_coverage(dividend_df) -> None:
    with pytest.raises(CnDataGateError, match="无法验证"):
        _check(dividend_df, "2026-08-01", "2026-09-30")
    with pytest.raises(CnDataGateError, match="更早"):
        _check(dividend_df, "1999-12-01", "1999-12-31")


def test_corporate_actions_missing_columns_is_unverified() -> None:
    broken = pd.DataFrame(columns=["公告日期"])
    with pytest.raises(CnDataGateError, match="列"):
        _check(broken)


def test_corporate_actions_end_coverage_gap_rejected(dividend_df) -> None:
    truncated = dividend_df[dividend_df["公告日期"].astype(str).str[:10] <= "2025-01-01"]
    with pytest.raises(CnDataGateError, match="完整请求区间"):
        _check(truncated, "2024-12-01", "2025-12-05")


def test_corporate_actions_nan_event_value_rejected(dividend_df) -> None:
    broken = dividend_df.copy()
    mask = broken["除权除息日"].astype(str).str.startswith("2025-07-16")
    broken.loc[mask, "派息"] = float("nan")
    with pytest.raises(CnDataGateError, match="NaN"):
        _check(broken, "2025-07-01", "2025-07-31")


@pytest.mark.parametrize("bad_date", ["2025/07/16", "20250716", "not-a-date", "2025-02-30"])
def test_corporate_action_malformed_ex_date_rejected(dividend_df, bad_date) -> None:
    broken = dividend_df.copy()
    broken.loc[0, "除权除息日"] = bad_date
    with pytest.raises(CnDataGateError, match="ISO 日期"):
        _check(broken)


def test_rights_issue_event_and_missing_query_rejected(dividend_df) -> None:
    rights = pd.DataFrame([{"公告日期": "2025-11-01", "配股方案": 3.0, "除权日": "2025-12-03"}])
    with pytest.raises(CnDataGateError, match="配股"):
        _check(dividend_df, rights_issue_records=rights)
    with pytest.raises(CnDataGateError, match="未提供配股"):
        check_corporate_actions(dividend_df, "600000", "2025-12-01", "2025-12-05")


def test_share_change_split_and_missing_query_rejected(dividend_df) -> None:
    changes = pd.DataFrame([{"公告日期": "2025-11-01", "变动日期": "2025-12-03", "变动原因": "送股,转增"}])
    with pytest.raises(CnDataGateError, match="送转/拆并股"):
        _check(dividend_df, share_change_records=changes)
    with pytest.raises(CnDataGateError, match="未提供股本变动"):
        _check(dividend_df, share_change_records=None)


def test_share_change_transfer_in_2016_window_rejected() -> None:
    # 用区间外的零事件分红行隔离“股本变动”通道；覆盖终点显式给到查询日，
    # 避免分红表最后公告日早于 2016 而先触发覆盖不足。
    dividends = pd.DataFrame(
        [
            {
                "公告日期": "2010-03-01",
                "除权除息日": "2010-06-01",
                "送股": 0,
                "转增": 0,
                "派息": 0,
            }
        ]
    )
    changes = pd.DataFrame([{"公告日期": "2016-06-23", "变动日期": "2016-06-23", "变动原因": "转增"}])
    with pytest.raises(CnDataGateError, match="送转/拆并股"):
        _check(
            dividends,
            "2016-06-20",
            "2016-06-24",
            share_change_records=changes,
            queried_through="2025-12-05",
        )


@pytest.mark.parametrize("reason", [float("nan"), pd.NA, None, ""])
def test_share_change_missing_reason_rejected(dividend_df, reason) -> None:
    changes = pd.DataFrame([{"公告日期": "2025-11-01", "变动日期": "2025-12-03", "变动原因": reason}])
    with pytest.raises(CnDataGateError, match="变动原因缺失"):
        _check(dividend_df, share_change_records=changes)


def test_share_change_source_coverage_start_blocks_pre_2000_request() -> None:
    dividends = pd.DataFrame(
        [
            {
                "公告日期": "1991-04-01",
                "除权除息日": "1991-06-01",
                "送股": 0,
                "转增": 0,
                "派息": 0,
            }
        ]
    )
    with pytest.raises(CnDataGateError, match="股本变动来源覆盖起点"):
        _check(
            dividends,
            "1995-01-01",
            "1995-12-29",
            queried_through="2026-12-06",
        )

    # 2000-01-01 起属于来源可证明范围；无事件时应正常通过。
    _check(
        dividends,
        "2000-01-04",
        "2000-01-07",
        queried_through="2026-12-06",
    )


def test_completeness_rejects_reversed_range(calendar) -> None:
    with pytest.raises(CnDataGateError, match="不能晚于结束日"):
        check_trading_day_completeness(calendar, "2025-12-05", "2025-12-01", [])


def test_corporate_action_missing_ex_date_rejected_even_outside_window(dividend_df) -> None:
    broken = dividend_df.copy()
    broken.loc[0, "除权除息日"] = None
    with pytest.raises(CnDataGateError, match="缺少除权除息日"):
        _check(broken)


@pytest.mark.parametrize("bad_value", [-1.0, float("-inf")])
def test_corporate_action_negative_or_infinite_value_rejected(dividend_df, bad_value) -> None:
    broken = dividend_df.copy()
    mask = broken["除权除息日"].astype(str).str.startswith("2025-07-16")
    broken.loc[mask, "派息"] = bad_value
    with pytest.raises(CnDataGateError, match=r"负数|-Inf"):
        _check(broken, "2025-07-01", "2025-07-31")


def test_corporate_action_coverage_uses_query_date_not_last_announcement(dividend_df) -> None:
    check = _check(dividend_df, queried_through="2026-12-06")
    assert check.status == "none_detected"
    assert check.coverage_end == "2026-12-06"


def test_rights_missing_ex_date_rejected(dividend_df) -> None:
    rights = pd.DataFrame([{"公告日期": "2025-12-05", "配股方案": 3.0, "除权日": None}])
    with pytest.raises(CnDataGateError, match=r"缺少.*除权日"):
        _check(dividend_df, rights_issue_records=rights)
