"""CFFEX 股指期货日线质量：结算价一致性 / 到期完整性 / 复用三维检查。"""

from __future__ import annotations

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import strategy.models  # noqa: F401  create_all 前必须注册 ORM 模型
import worker.models  # noqa: F401
from collector.db.database import Base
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
