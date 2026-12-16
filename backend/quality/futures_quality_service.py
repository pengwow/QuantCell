"""CFFEX 股指期货日线质量检查（parquet `futures/CFFEX/klines/1d/{raw}.parquet`）。

维度口径：

- 完整性 / 有效性 / 唯一性：直接复用 `KlineQualityService`（与加密、股票同一实现）；
- 结算价一致性：仅在同一合约内比较 `pre_settle[t] ≈ settle[t-1]`，容差取该合约
  最小跳动（CFFEX 0.2 点；商品期货用目录 tick_size）；跨合约比较没有意义；
- 到期完整性：合约已到期时，最后一条 bar 必须落在官方最后交易日（不多不少）；
  尚未到期（数据截至日早于最后交易日）如实 skipped，不拿 0 分冒充。

连续性维不在这里做：期货是合约制，到期后无行情，按自然时间生成期望序列会把
换月当成缺口，缺口判定交给回测门禁的交易所交易日历。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select

from collector.db.models import FuturesInstrument, InstrumentSpecRecord
from market.cffex_if import parquet_store
from market.cffex_if.share import PRICE_TICK, _spec_lifecycle
from market.cn_futures.share import futures_spec
from quality.kline_quality_service import KlineQualityService

FUTURES_INTERVAL = "1d"
MARKET_TZ = ZoneInfo("Asia/Shanghai")
#: 计入评分的维度（到期完整性在未到期时 skipped，不计入）
_WEIGHTED = ("integrity", "settle_consistency", "validity", "uniqueness")


def _bound_ns(value: str, *, end_of_day: bool = False) -> int:
    """交易日日期 → UTC 纳秒（与落盘口径一致：交易日 0 点 Asia/Shanghai）。"""
    day = datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").replace(tzinfo=MARKET_TZ)
    if end_of_day:
        return int((day + timedelta(days=1)).timestamp() * 1_000_000_000) - 1
    return int(day.timestamp() * 1_000_000_000)


def _prepare(frame: pd.DataFrame, start: str | None, end: str | None) -> pd.DataFrame:
    """时间戳保留纳秒（唯一性判重用），另加市场时区交易日列（结算/到期用）。"""
    df = frame.copy()
    df["timestamp"] = pd.to_numeric(df["timestamp"], errors="coerce").astype("int64")
    df["trading_date"] = pd.to_datetime(df["timestamp"], unit="ns", utc=True).dt.tz_convert(MARKET_TZ).dt.normalize()
    if start:
        df = df[df["timestamp"] >= _bound_ns(start)]
    if end:
        df = df[df["timestamp"] <= _bound_ns(end, end_of_day=True)]
    return df.sort_values("timestamp").reset_index(drop=True)


def _load_lifecycle(instrument_id: str, venue: str, session_factory) -> tuple[str | None, str, Decimal]:
    """读取官方生命周期与最小跳动；缺失时拒绝出报告。"""
    if session_factory is None:
        from utils.db_session import get_db_session as session_factory
    if venue != "CFFEX":
        with session_factory() as db:
            row = db.get(FuturesInstrument, instrument_id)
        if row is None:
            raise ValueError(f"{instrument_id} 不在 futures_instruments 目录；请先同步期货标的目录")
        if not row.expiry:
            raise ValueError(f"{instrument_id} 缺少最后交易日；请重新同步/采集期货目录")
        return (
            (row.listed_at.isoformat() if row.listed_at else None),
            row.expiry.isoformat(),
            (row.tick_size or Decimal("0.01")),
        )
    with session_factory() as db:
        record = db.scalar(select(InstrumentSpecRecord).where(InstrumentSpecRecord.instrument_id == instrument_id))
    if record is None:
        raise ValueError(f"{instrument_id} 尚未注册合约规格；请先下载 CFFEX 官方日线/交易参数")
    listed, expiry, _payload = _spec_lifecycle(record)
    if not listed or not expiry:
        raise ValueError(f"{instrument_id} 缺少官方上市日/最后交易日；请重新下载 CFFEX 交易参数")
    return listed, expiry, Decimal(str(PRICE_TICK))


def _check_settle_consistency(frame: pd.DataFrame, tolerance: float) -> dict[str, Any]:
    """同合约内 ``pre_settle[t] ≈ settle[t-1]``；容差按最小跳动。"""
    result: dict[str, Any] = {
        "status": "pass",
        "checked_records": 0,
        "violations": 0,
        "tolerance": tolerance,
        "max_deviation": 0.0,
        "violation_dates": [],
    }
    if len(frame) < 2:
        return result

    ordered = frame.sort_values("timestamp")
    previous_settle = ordered["settle"].astype(float).shift(1)
    deviation = (ordered["pre_settle"].astype(float) - previous_settle).abs()
    checked = deviation.iloc[1:]
    result["checked_records"] = int(checked.notna().sum())
    if checked.empty:
        return result
    result["max_deviation"] = round(float(checked.max()), 4)
    violations = ordered.loc[deviation > tolerance + 1e-9]
    if not violations.empty:
        result["status"] = "fail"
        result["violations"] = len(violations)
        result["violation_dates"] = [
            pd.Timestamp(value).date().isoformat() for value in violations["trading_date"].head(20)
        ]
    return result


def _check_expiry_completeness(frame: pd.DataFrame, expiry: str) -> dict[str, Any]:
    """到期合约的最后一条 bar 必须正好落在官方最后交易日。"""
    latest = pd.Timestamp(frame["trading_date"].max()).date().isoformat()
    result: dict[str, Any] = {
        "status": "pass",
        "last_trade_date": expiry,
        "data_last_date": latest,
        "complete": latest == expiry,
        "reason": None,
    }
    if latest > expiry:
        result["status"] = "fail"
        result["reason"] = f"最后交易日 {expiry} 之后仍有 bar（{latest}）"
    elif latest < expiry:
        # 合约尚未到期：数据只覆盖到 latest，不能据此判定"缺到期日"
        result["status"] = "skipped"
        result["reason"] = f"合约尚未到期（最后交易日 {expiry}），数据覆盖至 {latest}"
    return result


def _summary(details: dict[str, Any]) -> dict[str, Any]:
    weighted = list(_WEIGHTED)
    skipped: list[str] = []
    if details["expiry_completeness"]["status"] == "skipped":
        skipped.append("expiry_completeness")
    else:
        weighted.append("expiry_completeness")
    passed = sum(1 for name in weighted if details[name].get("status") == "pass")
    score = round(100 * passed / len(weighted), 1) if weighted else 0.0
    if score >= 90:
        grade, status = "A", "good"
    elif score >= 70:
        grade, status = "B", "warning"
    else:
        grade, status = "C", "bad"
    return {
        "score": score,
        "grade": grade,
        "status": status,
        "checks_passed": passed,
        "checks_total": len(weighted),
        "skipped": skipped,
    }


def check_futures_quality(
    instrument_id: str,
    start: str | None = None,
    end: str | None = None,
    *,
    session_factory=None,
) -> dict[str, Any]:
    """检查一个期货合约（CFFEX 股指 / 六所商品）的日线质量。"""
    spec = futures_spec(instrument_id)  # 非期货代码在这里显式拒绝
    listed, expiry, tick = _load_lifecycle(spec.instrument_id, spec.venue, session_factory)

    frame = _prepare(parquet_store.read_bars(spec.instrument_id), start, end)
    base = {
        "symbol": spec.instrument_id,
        "interval": FUTURES_INTERVAL,
        "candle_type": "futures",
        "asset_class": "futures",
        "market": "cffex_if" if spec.venue == "CFFEX" else "cn_futures",
        "venue": spec.venue,
        "listed_at": listed,
        "last_trade_date": expiry,
        "supported": True,
    }
    if frame.empty:
        return {
            **base,
            "status": "empty",
            "message": f"未找到 {spec.instrument_id} 的日线数据（先跑一次期货采集）",
            "total_records": 0,
            "time_range": {"start": None, "end": None},
            "summary": {},
            "details": {},
        }

    checker = KlineQualityService(None)  # 四个 check_* 都不依赖 provider
    details: dict[str, Any] = {
        "integrity": checker.check_integrity(frame),
        "validity": checker.check_validity(frame),
        "uniqueness": checker.check_uniqueness(frame),
        "settle_consistency": _check_settle_consistency(frame, float(tick)),
        "expiry_completeness": _check_expiry_completeness(frame, expiry),
    }
    dates = pd.to_datetime(frame["trading_date"]).dt.date
    return {
        **base,
        "status": "ok",
        "total_records": len(frame),
        "time_range": {"start": dates.min().isoformat(), "end": dates.max().isoformat()},
        "summary": _summary(details),
        "details": details,
    }
