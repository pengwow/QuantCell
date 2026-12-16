"""主力连续：每日 OI 最大选合约、换月 roll_flag、价差法复权。"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from collector.db.database import Base
from collector.db.models import FuturesInstrument
from market.cn_futures import main_series, parquet_store


def _row(day: str, close: float, oi: float) -> dict:
    return {
        "timestamp": parquet_store.day_to_ns(day),
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 10,
        "amount": 1000.0,
        "open_interest": oi,
        "settle": close,
        "pre_settle": close,
        "turnover": 0.1,
        "source": "exchange_official",
    }


def _write(instrument_id: str, rows: list[dict]) -> None:
    parquet_store.save_bars(instrument_id, pd.DataFrame(rows))


def test_main_series_roll_and_difference_adjustment(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[FuturesInstrument.__table__])
    session = sessionmaker(bind=engine)()
    session.add_all(
        [
            FuturesInstrument(
                instrument_id="RB2605.SHFE",
                asset_class="futures",
                instrument_class="futures",
                venue="SHFE",
                raw_symbol="rb2605",
                underlying="rb",
                status="active",
            ),
            FuturesInstrument(
                instrument_id="RB2609.SHFE",
                asset_class="futures",
                instrument_class="futures",
                venue="SHFE",
                raw_symbol="rb2609",
                underlying="rb",
                status="active",
            ),
        ]
    )
    session.commit()

    _write(
        "RB2605.SHFE",
        [
            _row("2026-05-01", 100.0, 1000),
            _row("2026-05-02", 110.0, 1000),
            _row("2026-05-03", 111.0, 100),
        ],
    )
    _write(
        "RB2609.SHFE",
        [
            _row("2026-05-02", 200.0, 50),
            _row("2026-05-03", 202.0, 5000),
            _row("2026-05-04", 204.0, 6000),
        ],
    )

    result = main_series.build_main_series(session, "SHFE", "rb")
    assert result["rows"] == 4 and result["roll_count"] == 1

    frame = parquet_store.read_main_series("SHFE", "rb")
    assert frame["contract"].tolist() == [
        "RB2605.SHFE",
        "RB2605.SHFE",
        "RB2609.SHFE",
        "RB2609.SHFE",
    ]
    assert frame["roll_flag"].tolist() == [0, 0, 1, 0]
    # 价差法：换月日旧合约收盘 110 - 新合约收盘 202 = -92，之后统一下移
    assert frame["close"].tolist() == [100.0, 110.0, 110.0, 112.0]
    # 原始持仓量/成交量不参与复权
    assert frame["open_interest"].tolist() == [1000.0, 1000.0, 5000.0, 6000.0]

    listed = main_series.list_main_series("SHFE")
    assert listed == [{"venue": "SHFE", "product": "rb", "main_id": "rb.SHFE"}]

    payload = main_series.read_main_series("SHFE", "rb", start="2026-05-03")
    assert payload["total"] == 2 and payload["roll_count"] == 1
    assert payload["rows"][0]["contract"] == "RB2609.SHFE"


def test_build_main_series_requires_contract_data(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[FuturesInstrument.__table__])
    session = sessionmaker(bind=engine)()
    import pytest

    with pytest.raises(ValueError):
        main_series.build_main_series(session, "SHFE", "rb")
