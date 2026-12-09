"""IF 预检复用回测门禁，并验证路由不会落入加密行情分支。"""

from contextlib import contextmanager

import pytest

from market.cffex_if import parquet_store, provider
from market.cffex_if.profile import precheck_cffex_if
from tests.unit.market.cffex_if.test_gate import (
    CALENDAR,
    DAYS,
    EXPIRY,
    LISTED,
    _bind,
    _frame,
)


def test_precheck_passes_with_complete_bars(db, tmp_path, monkeypatch):
    parquet_store.save_bars("IF2512.CFFEX", _frame(), base_dir=tmp_path)
    _bind(db)
    monkeypatch.setattr(provider, "fetch_trade_calendar", lambda: CALENDAR)
    monkeypatch.setattr(
        "market.cffex_if.gate.parquet_store.read_bars",
        lambda instrument_id, **_kwargs: _read_from(tmp_path, instrument_id),
    )

    @contextmanager
    def session_factory():
        yield db

    result = precheck_cffex_if(
        instrument_ids=["IF2512.CFFEX"],
        intervals=["1d"],
        start_date=LISTED,
        end_date=EXPIRY,
        session_factory=session_factory,
    )
    assert result["all_available"] is True
    assert result["missing"] == []
    assert result["available"][0]["row_count"] == len(DAYS)


def _read_from(base_dir, instrument_id):
    from market.common import parquet_bars

    return parquet_bars.read_bars(instrument_id, asset_dir="futures", interval="1d", base_dir=base_dir)


def test_precheck_missing_dates_and_interval(db):
    with pytest.raises(ValueError, match="start_date/end_date"):
        precheck_cffex_if(
            instrument_ids=["IF2512.CFFEX"],
            intervals=["1d"],
            start_date=None,
            end_date=None,
            session_factory=lambda: None,
        )
    with pytest.raises(ValueError, match="仅支持"):
        precheck_cffex_if(
            instrument_ids=["IF2512.CFFEX"],
            intervals=["1h"],
            start_date=LISTED,
            end_date=EXPIRY,
            session_factory=lambda: None,
        )
