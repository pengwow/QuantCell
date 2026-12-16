"""CFFEX 股指期货日线质量：结算价一致性 / 到期完整性 / 复用三维检查。"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import FuturesInstrument
from market.cffex_if import parquet_store, provider
from market.cffex_if.share import cffex_if_spec, register_cffex_if_spec
from quality.futures_quality_service import check_futures_quality

INSTRUMENT = "IF2512.CFFEX"


@pytest.fixture()
def env(monkeypatch, tmp_path):
    """内存库注册 IF2512（到期 2025-12-05）+ parquet 根指向 tmp。"""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        register_cffex_if_spec(
            session, cffex_if_spec(INSTRUMENT, listed_at="2025-12-01", last_trade_date="2025-12-05")
        )
        session.commit()
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return lambda: Session(engine)


def _row(day: str, settle: float, pre_settle: float) -> dict:
    return {
        "timestamp": provider.day_to_ns(day),
        "open": settle - 1,
        "high": settle + 5,
        "low": settle - 5,
        "close": settle,
        "volume": 1000,
        "amount": 1000 * settle,
        "source": "cffex_official",
        "open_interest": 100,
        "settle": settle,
        "pre_settle": pre_settle,
        "turnover": 1000 * settle / 10_000,
    }


def _write(days, instrument: str = INSTRUMENT, violation_day: str | None = None) -> None:
    rows = []
    for index, day in enumerate(days):
        settle = 4500.0 + index * 2
        pre_settle = 4498.0 if index == 0 else 4500.0 + (index - 1) * 2
        if day == violation_day:
            pre_settle += 10  # 远超最小跳动 0.2
        rows.append(_row(day, settle, pre_settle))
    parquet_store.save_bars(instrument, pd.DataFrame(rows))


DAYS = ("2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05")


def test_all_dimensions_pass_for_clean_series(env):
    _write(DAYS)

    result = check_futures_quality(INSTRUMENT, session_factory=env)

    assert result["supported"] is True
    assert result["asset_class"] == "futures"
    assert result["venue"] == "CFFEX"
    assert result["total_records"] == 5
    assert result["time_range"] == {"start": "2025-12-01", "end": "2025-12-05"}
    for name in ("integrity", "validity", "uniqueness", "settle_consistency", "expiry_completeness"):
        assert result["details"][name]["status"] == "pass", name
    assert result["details"]["settle_consistency"]["checked_records"] == 4
    assert result["details"]["expiry_completeness"]["complete"] is True
    assert result["summary"]["checks_total"] == 5
    assert result["summary"]["checks_passed"] == 5
    assert result["summary"]["grade"] == "A"


def test_pre_settle_mismatch_beyond_tick_fails(env):
    _write(DAYS, violation_day="2025-12-03")

    result = check_futures_quality(INSTRUMENT, session_factory=env)

    consistency = result["details"]["settle_consistency"]
    assert consistency["status"] == "fail"
    assert consistency["violations"] == 1
    assert consistency["violation_dates"] == ["2025-12-03"]
    assert consistency["tolerance"] == 0.2
    assert result["summary"]["checks_passed"] < result["summary"]["checks_total"]


def test_expiry_completeness_skipped_before_last_trade_date(env):
    """数据只到 12-05、合约 12-19 才到期：如实 skipped，不判失败。"""
    _write(("2025-12-01", "2025-12-02"), instrument="IC2512.CFFEX")
    late = cffex_if_spec("IC2512.CFFEX", listed_at="2025-12-01", last_trade_date="2025-12-19")
    with env() as session:
        register_cffex_if_spec(session, late)
        session.commit()

    result = check_futures_quality("IC2512.CFFEX", session_factory=env)

    expiry = result["details"]["expiry_completeness"]
    assert expiry["status"] == "skipped"
    assert expiry["reason"] and "尚未到期" in expiry["reason"]
    assert result["summary"]["skipped"] == ["expiry_completeness"]
    assert result["summary"]["checks_total"] == 4


def test_bars_after_expiry_fail(env):
    _write(("2025-12-01", "2025-12-08"))

    result = check_futures_quality(INSTRUMENT, session_factory=env)

    expiry = result["details"]["expiry_completeness"]
    assert expiry["status"] == "fail"
    assert expiry["data_last_date"] == "2025-12-08"


def test_empty_series_is_declared_empty(env):
    result = check_futures_quality(INSTRUMENT, session_factory=env)

    assert result["status"] == "empty"
    assert result["total_records"] == 0
    assert result["message"]


def test_unregistered_or_non_cffex_symbol_rejected(env):
    with pytest.raises(ValueError, match="尚未注册"):
        check_futures_quality("IF2601.CFFEX", session_factory=env)
    with pytest.raises(ValueError):
        check_futures_quality("BTCUSDT.BINANCE", session_factory=env)


def test_date_range_filter(env):
    _write(DAYS)

    result = check_futures_quality(INSTRUMENT, "2025-12-02", "2025-12-04", session_factory=env)

    assert result["total_records"] == 3
    assert result["time_range"] == {"start": "2025-12-02", "end": "2025-12-04"}


def test_settle_gap_after_no_trade_day_is_tolerated(monkeypatch, tmp_path):
    """无成交日被丢弃后，缺口后第一根 bar 的 pre_settle 不参与一致性判定。"""
    from market.cn_futures import parquet_store as cn_store

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            FuturesInstrument(
                instrument_id="CU2705.SHFE",
                asset_class="futures",
                instrument_class="futures",
                venue="SHFE",
                raw_symbol="cu2705",
                underlying="cu",
                status="active",
                multiplier=5,
                tick_size=1,
                expiry=date(2027, 5, 17),
                listed_at=date(2025, 1, 1),
            )
        )
        session.commit()
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cn_store, "get_source_data_dir", lambda: tmp_path)

    rows = [
        {
            "timestamp": provider.day_to_ns("2025-12-02"),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 10,
            "amount": 50000.0,
            "source": "exchange_official",
            "open_interest": 100,
            "settle": 100.0,
            "pre_settle": 99.0,
            "turnover": 5.0,
        },
        {
            "timestamp": provider.day_to_ns("2025-12-04"),
            "open": 105.0,
            "high": 106.0,
            "low": 104.0,
            "close": 105.0,
            "volume": 10,
            "amount": 52500.0,
            "source": "exchange_official",
            "open_interest": 100,
            "settle": 105.0,
            # 2025-12-03 无成交被丢弃，它的结算价 105 才是当日 pre_settle
            "pre_settle": 105.0,
            "turnover": 6.0,
        },
    ]
    cn_store.save_bars("CU2705.SHFE", pd.DataFrame(rows))
    cn_store.save_no_trade_dates("CU2705.SHFE", {"2025-12-03"})

    result = check_futures_quality("CU2705.SHFE", session_factory=lambda: Session(engine))

    assert result["details"]["settle_consistency"]["status"] == "pass"
    assert result["details"]["settle_consistency"]["skipped_after_no_trade"] == ["2025-12-04"]
    assert result["summary"]["grade"] == "A"


def test_dce_turnover_zero_is_warning_not_failure(monkeypatch, tmp_path):
    """DCE 新浪源没有成交额：turnover 恒 0 记为 warning，不是数据损坏。"""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            FuturesInstrument(
                instrument_id="M2705.DCE",
                asset_class="futures",
                instrument_class="futures",
                venue="DCE",
                raw_symbol="m2705",
                underlying="m",
                status="active",
                multiplier=10,
                tick_size=1,
                expiry=date(2027, 5, 14),
                listed_at=date(2025, 1, 1),
            )
        )
        session.commit()
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)

    rows = []
    for index, day in enumerate(DAYS):
        settle = 2800.0 + index
        rows.append(
            {
                "timestamp": provider.day_to_ns(day),
                "open": settle - 1,
                "high": settle + 5,
                "low": settle - 5,
                "close": settle,
                "volume": 100,
                "amount": 0.0,
                "source": "sina",
                "open_interest": 100,
                "settle": settle,
                "pre_settle": 2798.0 if index == 0 else 2800.0 + (index - 1),
                "turnover": 0.0,
            }
        )
    parquet_store.save_bars("M2705.DCE", pd.DataFrame(rows))

    result = check_futures_quality("M2705.DCE", session_factory=lambda: Session(engine))

    assert result["details"]["turnover"]["status"] == "warning"
    assert result["details"]["settle_consistency"]["status"] == "pass"
    assert result["pre_settle_source"] == "derived_previous_settle"
    assert result["turnover_source"] == "sina_unavailable"
    assert result["summary"]["status"] == "warning"
    assert result["summary"]["grade"] == "B"
    assert result["details"]["expiry_completeness"]["status"] == "skipped"
