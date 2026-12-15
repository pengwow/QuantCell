"""CFFEX IF 身份、双表注册和到期历史合约准入测试。"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import FuturesInstrument
from market.cffex_if.share import (
    cffex_if_spec,
    register_cffex_if_spec,
    require_active_cffex_if_spec,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
        session.rollback()


def _registered(db, instrument_id="IF2512.CFFEX", **overrides):
    values = {
        "listed_at": "2025-04-21",
        "last_trade_date": "2025-12-19",
    }
    values.update(overrides)
    spec = cffex_if_spec(instrument_id, **values)
    register_cffex_if_spec(db, spec)
    db.commit()
    return spec


@pytest.mark.parametrize(
    ("value", "multiplier"),
    [
        ("IF2512.CFFEX", Decimal(300)),
        ("IH2512.CFFEX", Decimal(300)),
        ("IC2512.CFFEX", Decimal(200)),
        ("IM2512.CFFEX", Decimal(200)),
    ],
)
def test_index_future_prefix_selects_multiplier(value, multiplier):
    spec = cffex_if_spec(value, listed_at="2025-01-02", last_trade_date="2025-12-19")
    assert spec.instrument_id == value
    assert spec.market == "cffex_if"
    assert spec.currency == spec.settlement_currency == "CNY"
    assert spec.multiplier == multiplier
    assert spec.price_tick == Decimal("0.2")
    assert spec.lot_size == 1
    assert spec.t_plus_one is False
    assert spec.cash_settlement is True


def test_lowercase_identity_normalized():
    assert cffex_if_spec("if2512.cffex").instrument_id == "IF2512.CFFEX"


@pytest.mark.parametrize(
    ("value", "venue"),
    [
        ("T2512.CFFEX", None),
        ("IF0.CFFEX", None),
        ("IF888.CFFEX", None),
        ("IF2512.SHFE", None),
        ("IF2512", None),
        ("IF2512", "BINANCE"),
        ("IF251.CFFEX", None),
        ("IF25120.CFFEX", None),
    ],
)
def test_invalid_or_ambiguous_identity_rejected(value, venue):
    with pytest.raises(ValueError):
        cffex_if_spec(value, venue=venue)


def test_bare_code_requires_and_accepts_explicit_cffex():
    assert cffex_if_spec("IF2512", venue="CFFEX").instrument_id == "IF2512.CFFEX"


def test_registration_updates_both_tables_and_is_idempotent(db):
    spec = _registered(db)
    register_cffex_if_spec(db, spec)
    db.commit()

    future = db.get(FuturesInstrument, spec.instrument_id)
    assert future is not None
    assert future.underlying == "IF"
    assert future.multiplier == Decimal(300)
    assert future.tick_size == Decimal("0.2")
    assert future.expiry == date(2025, 12, 19)
    assert future.listed_at == date(2025, 4, 21)
    require_active_cffex_if_spec(db, spec)


@pytest.mark.parametrize(
    ("instrument_id", "underlying", "multiplier"),
    [
        ("IH2512.CFFEX", "IH", Decimal(300)),
        ("IC2512.CFFEX", "IC", Decimal(200)),
        ("IM2512.CFFEX", "IM", Decimal(200)),
    ],
)
def test_non_if_registration_and_admission_use_own_multiplier(db, instrument_id, underlying, multiplier):
    spec = _registered(db, instrument_id)
    future = db.get(FuturesInstrument, instrument_id)
    assert future.underlying == underlying
    assert future.multiplier == multiplier
    require_active_cffex_if_spec(db, spec)

    future.multiplier = Decimal(300) if multiplier == Decimal(200) else Decimal(200)
    db.commit()
    with pytest.raises(ValueError, match="multiplier"):
        require_active_cffex_if_spec(db, spec)


def test_download_does_not_reactivate_disabled_spec_or_change_future_status(db):
    spec = _registered(db)
    from collector.db.models import InstrumentSpecRecord

    record = db.get(InstrumentSpecRecord, spec.instrument_id)
    record.active = False
    future = db.get(FuturesInstrument, spec.instrument_id)
    future.status = "delisted"
    db.commit()

    register_cffex_if_spec(db, spec)
    db.commit()
    assert record.active is False
    assert future.status == "delisted"
    with pytest.raises(ValueError, match="停用"):
        require_active_cffex_if_spec(db, spec)


def test_delisted_future_with_active_spec_can_backtest_history(db):
    spec = _registered(db)
    db.get(FuturesInstrument, spec.instrument_id).status = "delisted"
    db.commit()
    require_active_cffex_if_spec(db, spec)


def test_missing_last_trade_date_or_listed_date_rejected(db):
    spec = cffex_if_spec("IF2512.CFFEX")
    register_cffex_if_spec(db, spec)
    db.commit()
    with pytest.raises(ValueError, match="最后交易日"):
        require_active_cffex_if_spec(db, spec)

    spec = cffex_if_spec("IF2601.CFFEX", last_trade_date="2026-01-16")
    register_cffex_if_spec(db, spec)
    db.commit()
    with pytest.raises(ValueError, match="上市日"):
        require_active_cffex_if_spec(db, spec)


def test_conflicting_future_catalog_rejected(db):
    spec = _registered(db)
    future = db.get(FuturesInstrument, spec.instrument_id)
    future.multiplier = Decimal(1)
    db.commit()
    with pytest.raises(ValueError, match="multiplier"):
        require_active_cffex_if_spec(db, spec)


def test_unknown_future_is_not_backfilled_as_if(db):
    db.add(
        FuturesInstrument(
            instrument_id="UNKNOWN.CFFEX",
            asset_class="futures",
            instrument_class="futures",
            venue="CFFEX",
            raw_symbol="UNKNOWN",
            status="active",
        )
    )
    db.commit()
    future = db.get(FuturesInstrument, "UNKNOWN.CFFEX")
    assert future.underlying is None
    assert future.multiplier is None
    assert future.expiry is None
