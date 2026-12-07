"""A 股日线质量检查（数据源：`cn_a_daily_klines`，raw 不复权）。

与加密口径的差异，只在**连续性与一致性**两维：

- 连续性：按**交易日**校验（周一至周五），停牌/节假日天然是空档 ——
  ponytail: 没有交易日历表，这里用「工作日近似」，节假日会被算成缺口；
  升级路径是接交易所日历（`trade_cal`）后把 expected 换成真实交易日集合。
- 一致性：只有 raw 不复权一种口径，复权因子未接入 → 该维显式标 `skipped`，
  不用 0 分冒充。

其余三维（完整性 / 有效性 / 唯一性）直接复用 `KlineQualityService` 的实现，
评分权重与加密一致，避免两套口径。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from quality.kline_quality_service import KlineQualityService

STOCK_INTERVAL = "1d"


MARKET_TZ = "Asia/Shanghai"


def _to_frame(rows: list[Any]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(
            columns=["timestamp", "trading_date", "open", "high", "low", "close", "volume", "amount"]
        )
    frame = pd.DataFrame(
        [
            {
                # timestamp 保留原纳秒（唯一性维按它判重）
                "timestamp": int(row.timestamp),
                # 落库口径是「交易日 00:00 CST」的 UTC 纳秒（AKShare 原始值），
                # 直接取 UTC 日期会整体早一天、把周末算成缺口；转市场时区再取日期才对
                "trading_date": pd.to_datetime(int(row.timestamp), unit="ns", utc=True)
                .tz_convert(MARKET_TZ)
                .normalize(),
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "amount": float(row.amount),
            }
            for row in rows
        ]
    )
    return frame.sort_values("timestamp").reset_index(drop=True)


def _check_trading_day_continuity(frame: pd.DataFrame) -> dict[str, Any]:
    """工作日近似口径的连续性：实际日期 vs 区间内工作日。"""
    result: dict[str, Any] = {
        "status": "pass",
        "expected_records": 0,
        "actual_records": len(frame),
        "missing_records": 0,
        "missing_dates": [],
        "calendar": "weekday_approx",
        "holidays_excluded": False,
    }
    if frame.empty:
        result["status"] = "empty"
        return result

    dates = pd.to_datetime(frame["trading_date"]).dt.date
    present = set(dates)
    start = min(present)
    end = max(present)
    expected = {
        day.date()
        for day in pd.bdate_range(start=start, end=end)
    }
    missing = sorted(expected - present)
    result["expected_records"] = len(expected)
    result["missing_records"] = len(missing)
    result["missing_dates"] = [day.isoformat() for day in missing[:20]]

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
    db_session: Any,
    instrument_id: str,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """检查一只 A 股的日线质量；返回结构与加密 `/quality/kline` 对齐。"""
    from collector.db.models import CnADailyKline
    from market.cn_a.share import cn_a_share_spec

    spec = cn_a_share_spec(instrument_id)  # 非法代码 / venue 不一致在这里显式拒绝
    query = db_session.query(CnADailyKline).filter(
        CnADailyKline.instrument_id == spec.instrument_id
    )
    if start:
        query = query.filter(CnADailyKline.timestamp >= _to_ns(start))
    if end:
        query = query.filter(CnADailyKline.timestamp <= _to_ns(end, end_of_day=True))
    rows = query.order_by(CnADailyKline.timestamp).all()

    frame = _to_frame(rows)
    base = {
        "symbol": spec.instrument_id,
        "interval": STOCK_INTERVAL,
        "candle_type": "stock",
        "asset_class": "stock",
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
        "continuity": _check_trading_day_continuity(frame),
        "validity": checker.check_validity(frame),
        "uniqueness": checker.check_uniqueness(frame),
        # 复权因子/公司行动未接：一致性维如实标 skipped，不拿 0 分冒充
        "consistency": {
            "status": "skipped",
            "reason": "复权因子 / 公司行动未接入，raw 口径下没有可比对象",
        },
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


def _to_ns(value: str, *, end_of_day: bool = False) -> int:
    """交易日日期 / ISO → UTC 纳秒（与表里 timestamp 同口径）。

    纯日期按「市场时区当天 0 点」解释：落库值就是交易日 0 点 CST，
    若按 UTC 解释会把边界整体推早 8 小时，把起始日过滤掉。
    """
    text = str(value).strip()
    if len(text) == 10:
        day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=ZoneInfo(MARKET_TZ))
        if end_of_day:
            return int((day + timedelta(days=1)).timestamp() * 1_000_000_000) - 1
        return int(day.timestamp() * 1_000_000_000)
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1_000_000_000)
