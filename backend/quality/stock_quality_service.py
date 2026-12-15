"""股票日线质量检查（parquet `stock/{venue}/klines/1d/{symbol}.parquet`）。

两个市场的差异：

- 复权口径：cn_a 是 raw 不复权，us 是 qfq 前复权；一致性维都只有一种口径 → 显式 `skipped`，
  不用 0 分冒充。
- 连续性：cn_a 用「工作日近似」（节假日算缺口，ponytail: 未接 A 股交易日历）；
  us 用真实美股交易日 `us_trade_days_between`（节假日不计缺口），`calendar=us_holidays`。

其余三维（完整性 / 有效性 / 唯一性）直接复用 `KlineQualityService`，评分权重与加密一致。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from zoneinfo import ZoneInfo

from market.cn_a import parquet_store as cn_a_store
from market.us import parquet_store as us_store
from market.us.calendar import US_TZ, us_trade_days_between
from quality.kline_quality_service import KlineQualityService

STOCK_INTERVAL = "1d"
STOCK_MARKETS: tuple[str, ...] = ("cn_a", "us")
MARKET_TZ = ZoneInfo("Asia/Shanghai")

#: 一致性维的口径说明（按市场区分，避免把 qfq 说成 raw）
_CONSISTENCY_REASON = {
    "cn_a": "复权因子 / 公司行动未接入，raw 口径下没有可比对象",
    "us": "美股只有 qfq 前复权一种口径，没有可比对象",
}


def _store(market: str):
    """市场 → parquet store；测试 patch 这个分派点。"""
    if market == "us":
        return us_store
    if market == "cn_a":
        return cn_a_store
    raise ValueError(f"未知股票市场: {market!r}（可选 {', '.join(STOCK_MARKETS)}）")


def _tz(market: str) -> ZoneInfo:
    return US_TZ if market == "us" else MARKET_TZ


def _prepare(frame: pd.DataFrame, start: str | None, end: str | None, tz: ZoneInfo) -> pd.DataFrame:
    """时间戳保留纳秒（唯一性判重用），另加市场时区的交易日列（连续性/区间用）。"""
    df = frame.copy()
    df["timestamp"] = pd.to_numeric(df["timestamp"], errors="coerce").astype("int64")
    # 落盘口径是「交易日 0 点市场时区」的 UTC 纳秒，直接取 UTC 日期会整体偏一天
    df["trading_date"] = pd.to_datetime(df["timestamp"], unit="ns", utc=True).dt.tz_convert(tz).dt.normalize()
    if start:
        df = df[df["timestamp"] >= _to_ns(start, tz)]
    if end:
        df = df[df["timestamp"] <= _to_ns(end, tz, end_of_day=True)]
    return df.sort_values("timestamp").reset_index(drop=True)


def _expected_dates(present: set, market: str) -> tuple[set, str]:
    """区间内应有的交易日集合 + 日历口径标识。"""
    start = min(present)
    end = max(present)
    if market == "us":
        # 真实美股交易日（含节假日排除），不再拿工作日近似
        return {
            datetime.fromisoformat(day).date() for day in us_trade_days_between(start.isoformat(), end.isoformat())
        }, "us_holidays"
    return {day.date() for day in pd.bdate_range(start=start, end=end)}, "weekday_approx"


def _check_trading_day_continuity(frame: pd.DataFrame, market: str) -> dict[str, Any]:
    """交易日连续性：实际日期 vs 区间内应有交易日。"""
    result: dict[str, Any] = {
        "status": "pass",
        "expected_records": 0,
        "actual_records": len(frame),
        "missing_records": 0,
        "missing_dates": [],
        "calendar": "us_holidays" if market == "us" else "weekday_approx",
        "holidays_excluded": market == "us",
    }
    if frame.empty:
        result["status"] = "empty"
        return result

    present = set(pd.to_datetime(frame["trading_date"]).dt.date)
    expected, calendar = _expected_dates(present, market)
    missing = sorted(expected - present)
    result["expected_records"] = len(expected)
    result["missing_records"] = len(missing)
    result["missing_dates"] = [day.isoformat() for day in missing[:20]]
    result["calendar"] = calendar

    # 与加密口径一致：缺一天就算 fail，`missing_dates` 给出具体日期供排查
    if missing:
        result["status"] = "fail"
    return result


def _get_time_range(frame: pd.DataFrame) -> dict[str, Any]:
    """按交易日（市场时区）给出区间，与采集表单的日期口径一致。"""
    if frame.empty:
        return {"start": None, "end": None}
    dates = pd.to_datetime(frame["trading_date"]).dt.date
    return {"start": dates.min().isoformat(), "end": dates.max().isoformat()}


def check_stock_quality(
    instrument_id: str,
    start: str | None = None,
    end: str | None = None,
    market: str = "cn_a",
) -> dict[str, Any]:
    """检查一只股票（cn_a / us）的日线质量；返回结构与加密 `/quality/kline` 对齐。"""
    store = _store(market)  # 非法市场在这里显式拒绝

    if market == "us":
        from market.us.share import us_share_spec

        spec = us_share_spec(instrument_id)
    else:
        from market.cn_a.share import cn_a_share_spec

        spec = cn_a_share_spec(instrument_id)  # 非法代码 / venue 不一致在这里显式拒绝

    tz = _tz(market)
    frame = _prepare(store.read_bars(spec.instrument_id), start, end, tz)

    base = {
        "symbol": spec.instrument_id,
        "interval": STOCK_INTERVAL,
        "candle_type": "stock",
        "asset_class": "stock",
        "market": market,
        "supported": True,
    }
    if frame.empty:
        return {
            **base,
            "status": "empty",
            "message": f"未找到 {spec.instrument_id} 的日线数据（先跑一次股票采集）",
            "total_records": 0,
            "time_range": {"start": None, "end": None},
            "summary": {},
            "details": {},
        }

    checker = KlineQualityService(None)  # 四个 check_* 都不依赖 provider
    details: dict[str, Any] = {
        "integrity": checker.check_integrity(frame),
        "continuity": _check_trading_day_continuity(frame, market),
        "validity": checker.check_validity(frame),
        "uniqueness": checker.check_uniqueness(frame),
        # 复权因子/公司行动未接：一致性维如实标 skipped，不拿 0 分冒充
        "consistency": {"status": "skipped", "reason": _CONSISTENCY_REASON[market]},
    }
    summary = checker._calculate_summary(details)
    # 一致性维是 skipped，不计入「通过/总数」，否则 4/5 会被读成有一维不合格
    weighted = ("integrity", "continuity", "validity", "uniqueness")
    summary["checks_total"] = len(weighted)
    summary["checks_passed"] = sum(1 for name in weighted if details[name].get("status") == "pass")
    summary["skipped"] = ["consistency"]

    return {
        **base,
        "status": "ok",
        "total_records": len(frame),
        "time_range": _get_time_range(frame),
        "summary": summary,
        "details": details,
    }


def _to_ns(value: str, tz: ZoneInfo, *, end_of_day: bool = False) -> int:
    """交易日日期 / ISO → UTC 纳秒（与文件里 timestamp 同口径）。

    纯日期按「市场时区当天 0 点」解释：落盘值就是交易日 0 点该时区，
    若按 UTC 解释会把边界整体推早，把起始日过滤掉。
    """
    text = str(value).strip()
    if len(text) == 10:
        day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=tz)
        if end_of_day:
            return int((day + timedelta(days=1)).timestamp() * 1_000_000_000) - 1
        return int(day.timestamp() * 1_000_000_000)
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1_000_000_000)
