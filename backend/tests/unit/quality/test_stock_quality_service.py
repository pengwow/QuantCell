"""A 股日线质量：交易日连续性 + 一致性维如实 skipped。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import strategy.models  # 补齐 Worker→Strategy 关系，否则 mapper 配置报错
import worker.models
from collector.db.models import CnADailyKline
from quality.stock_quality_service import check_stock_quality

INSTRUMENT = "600519.XSHG"
SOURCE = "akshare_tx"


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    CnADailyKline.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def _add_day(db, day: str, close: float = 100.0, source: str = SOURCE) -> None:
    """按落库口径写入：交易日 00:00 CST == 前一日 16:00 UTC 的纳秒。"""
    midnight_cst = datetime.fromisoformat(f"{day}T00:00:00+08:00")
    ts = int(midnight_cst.timestamp() * 1_000_000_000)
    db.add(
        CnADailyKline(
            instrument_id=INSTRUMENT,
            venue="XSHG",
            raw_symbol="600519",
            source=source,
            timestamp=ts,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=1000,
            amount=1000 * close,
        )
    )


def test_weekday_series_has_no_gap(db):
    # 2026-11-02(一) ~ 11-06(五) + 11-09(一) 11-10(二)：工作日连续，周末不算缺口
    for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10"):
        _add_day(db, day)
    db.commit()

    result = check_stock_quality(db, INSTRUMENT)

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


def test_missing_weekday_is_reported_not_silently_passed(db):
    for day in ("2026-11-02", "2026-11-03", "2026-11-06"):
        _add_day(db, day)
    db.commit()

    result = check_stock_quality(db, INSTRUMENT)

    continuity = result["details"]["continuity"]
    assert continuity["status"] == "fail"
    assert continuity["missing_dates"] == ["2026-11-04", "2026-11-05"]


def test_duplicate_rows_fail_uniqueness(db):
    # 同 venue/日期不同 source 才插得进去（唯一键含 source），质量检查要能识别同日重复
    _add_day(db, "2026-11-02", source="akshare_tx")
    _add_day(db, "2026-11-02", source="akshare_em")
    db.commit()

    result = check_stock_quality(db, INSTRUMENT)

    assert result["details"]["uniqueness"]["status"] == "fail"
    assert result["details"]["uniqueness"]["duplicate_count"] == 2


def test_empty_series_is_declared_empty(db):
    result = check_stock_quality(db, INSTRUMENT)

    assert result["status"] == "empty"
    assert result["total_records"] == 0
    assert result["message"]


def test_non_a_share_symbol_is_rejected(db):
    with pytest.raises(ValueError):
        check_stock_quality(db, "BTCUSDT.BINANCE")


def test_date_range_filter(db):
    for day in ("2026-11-02", "2026-11-03", "2026-11-04"):
        _add_day(db, day)
    db.commit()

    result = check_stock_quality(db, INSTRUMENT, start="2026-11-03", end="2026-11-04")

    assert result["total_records"] == 2
    assert result["time_range"] == {"start": "2026-11-03", "end": "2026-11-04"}


def test_trading_date_uses_market_timezone():
    """回归：16:00 UTC 的落库值必须还原成次日（CST 交易日），而不是前一天。"""
    from quality.stock_quality_service import _to_frame

    class _Row:
        timestamp = int(
            (datetime(2026, 11, 1, 16, 0, tzinfo=UTC) - datetime(1970, 1, 1, tzinfo=UTC))
            / timedelta(seconds=1)
            * 1_000_000_000
        )
        open = high = low = close = 1.0
        volume = 1.0
        amount = 1.0

    frame = _to_frame([_Row()])
    assert str(frame.iloc[0]["trading_date"].date()) == "2026-11-02"
