"""GET /data/futures/main 契约：列表、读取（毫秒时间戳）、refresh 重建。"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from collector.api import data as data_api
from collector.db.database import Base
from collector.db.models import FuturesInstrument
from market.cn_futures import main_series, parquet_store


def _bar(day: str, close: float, oi: float) -> dict:
    return {
        "timestamp": parquet_store.day_to_ns(day),
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 1,
        "amount": close,
        "open_interest": oi,
        "settle": close,
        "pre_settle": close,
        "turnover": 0.0,
        "source": "exchange_official",
    }


def test_futures_main_endpoint_list_and_read(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[FuturesInstrument.__table__])
    session = sessionmaker(bind=engine)()
    session.add(
        FuturesInstrument(
            instrument_id="RB2605.SHFE",
            asset_class="futures",
            instrument_class="futures",
            venue="SHFE",
            raw_symbol="rb2605",
            underlying="rb",
            status="active",
        )
    )
    session.commit()
    parquet_store.save_bars("RB2605.SHFE", pd.DataFrame([_bar("2026-12-14", 100.0, 10), _bar("2026-12-15", 101.0, 12)]))

    built = main_series.build_main_series(session, "SHFE", "rb")
    assert built["rows"] == 2

    response = data_api.get_futures_main(
        venue="SHFE", product="rb", start=None, end=None, refresh=False, db=session
    )
    assert response.code == 0
    assert response.data["total"] == 2
    assert response.data["rows"][0]["contract"] == "RB2605.SHFE"
    assert response.data["rows"][0]["roll_flag"] == 0
    # 对外时间戳是毫秒，与 /data/klines、archive/data 一致
    assert response.data["rows"][0]["timestamp"] == parquet_store.day_to_ns("2026-12-14") // 1_000_000

    listing = data_api.get_futures_main(venue=None, product=None, start=None, end=None, refresh=False, db=session)
    assert listing.data["total"] == 1
    assert listing.data["items"][0]["main_id"] == "rb.SHFE"

    refreshed = data_api.get_futures_main(
        venue="SHFE", product="rb", start="2026-12-15", end=None, refresh=True, db=session
    )
    assert refreshed.data["total"] == 1


def test_futures_main_rejects_non_commodity_venue():
    import pytest
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        data_api.get_futures_main(venue="CFFEX", product="rb", start=None, end=None, refresh=False, db=None)
    assert exc.value.status_code == 400
