"""六所日线采集 → parquet 列齐全 → 质量检查 → 归档读取（mock 上游）。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pandas as pd
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import FuturesInstrument, MarketDataDataset
from collector.services import futures_archive_service, futures_collection
from market.cffex_if import parquet_store as cffex_store
from market.cn_futures import parquet_store
from quality.futures_quality_service import check_futures_quality


class _FakeManager:
    def __init__(self):
        self.completed = None
        self.failed = None
        self.progress: list[dict] = []

    def create_task(self, task_type, **kwargs):
        return "task-cn"

    def start_task(self, task_id):
        return True

    def update_progress(self, task_id, **kwargs):
        self.progress.append(kwargs)

    def complete_task(self, task_id):
        self.completed = task_id

    def fail_task(self, task_id, message):
        self.failed = message


def _official_frame(symbol: str, base: float) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "symbol": symbol,
                "date": "20261214",
                "open": base,
                "high": base + 10,
                "low": base - 10,
                "close": base + 2,
                "volume": 100,
                "open_interest": 1000,
                "turnover": 200.0,
                "settle": base + 1,
                "pre_settle": base - 1,
                "variety": symbol.rstrip("0123456789"),
            },
            {
                "symbol": symbol,
                "date": "20261215",
                "open": base + 2,
                "high": base + 12,
                "low": base - 8,
                "close": base + 4,
                "volume": 120,
                "open_interest": 1100,
                "turnover": 240.0,
                "settle": base + 3,
                "pre_settle": base + 1,
                "variety": symbol.rstrip("0123456789"),
            },
        ]
    )


def _sina_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"date": "2026-12-14", "open": 2800, "high": 2820, "low": 2790, "close": 2810, "volume": 10, "hold": 900, "settle": 2805},
            {"date": "2026-12-15", "open": 2810, "high": 2830, "low": 2800, "close": 2820, "volume": 12, "hold": 950, "settle": 2815},
        ]
    )


INSTRUMENTS = [
    ("RB2605.SHFE", "rb2605", "rb", "SHFE"),
    ("SR605.CZCE", "SR605", "sr", "CZCE"),
    ("SC2601.INE", "sc2601", "sc", "INE"),
    ("LC2607.GFEX", "lc2607", "lc", "GFEX"),
    ("M2605.DCE", "m2605", "m", "DCE"),
]


def test_six_venue_collection_quality_and_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cffex_store, "get_source_data_dir", lambda: tmp_path)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [
                FuturesInstrument(
                    instrument_id=instrument_id,
                    asset_class="futures",
                    instrument_class="futures",
                    venue=venue,
                    raw_symbol=raw,
                    underlying=product,
                    status="active",
                    multiplier=10,
                    tick_size=0.5,
                    expiry=date(2026, 12, 31),
                    listed_at=date(2026, 1, 1),
                )
                for instrument_id, raw, product, venue in INSTRUMENTS
            ]
        )
        session.commit()

    frames = {
        "SHFE": _official_frame("RB2605", 1000.0),
        "CZCE": _official_frame("SR605", 5000.0),
        "INE": _official_frame("SC2601", 600.0),
        "GFEX": _official_frame("LC2607", 80000.0),
    }
    monkeypatch.setattr(
        "market.cn_futures.provider.fetch_daily_frame", lambda venue, start, end: frames[venue]
    )
    monkeypatch.setattr("market.cn_futures.provider.fetch_sina_daily", lambda venue, raw: _sina_frame())

    @contextmanager
    def _session():
        with Session(engine) as session:
            yield session

    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    monkeypatch.setattr(futures_collection, "SessionLocal", _session)

    summary = futures_collection.run_futures_daily_collection(
        "task-cn",
        [item[0] for item in INSTRUMENTS],
        "2026-12-14",
        "2026-12-15",
    )
    assert summary["succeeded"] == 5 and summary["failed"] == 0, summary["errors"]
    assert summary["rows_added"] == 10
    assert manager.completed == "task-cn"

    required = {
        "timestamp",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "open_interest",
        "settle",
        "pre_settle",
        "turnover",
        "source",
    }
    for instrument_id, _raw, _product, venue in INSTRUMENTS:
        frame = parquet_store.read_bars(instrument_id)
        assert required <= set(frame.columns), instrument_id
        expected_source = "sina" if venue == "DCE" else "exchange_official"
        assert frame["source"].tolist() == [expected_source, expected_source]
        assert len(frame) == 2

    with Session(engine) as session:
        datasets = session.scalars(select(MarketDataDataset)).all()
        by_id = {item.instrument_id: item for item in datasets}
        assert len(by_id) == 5
        assert by_id["M2605.DCE"].source == "sina"
        assert by_id["RB2605.SHFE"].source == "exchange_official"

        # 质量检查走同一 parquet：结算价一致性 pass，未到期不伪造到期完整性
        for instrument_id, *_ in INSTRUMENTS:
            report = check_futures_quality(instrument_id, session_factory=lambda: Session(engine))
            assert report["status"] == "ok", instrument_id
            assert report["details"]["settle_consistency"]["status"] == "pass", instrument_id
            assert report["details"]["expiry_completeness"]["status"] == "skipped", instrument_id

    symbols = futures_archive_service.list_symbols()
    assert set(symbols) == {item[0] for item in INSTRUMENTS}
    data = futures_archive_service.query_data(
        "RB2605.SHFE",
        parquet_store.day_to_ns("2026-12-14") // 1_000_000,
        parquet_store.day_to_ns("2026-12-15") // 1_000_000,
    )
    assert data["total"] == 2
    assert data["rows"][0]["settle"] == 1001.0
    watermark = futures_archive_service.get_watermark()
    assert watermark["watermarks"][0]["total_rows"] == 10
    assert watermark["watermarks"][0]["symbol_count"] == 5

    # 采集后逐品种生成主力连续（单合约也生成），归档侧能列出
    main_items = futures_archive_service.list_main_series()
    assert {item["product"] for item in main_items} == {"rb", "sr", "sc", "lc", "m"}


def test_prepare_excludes_no_trade_days_and_unclosed_session(tmp_path, monkeypatch):
    """无成交日与当天未收盘 bar 都不参与完整性判断，其余数据正常通过门禁。"""
    from market.cn_futures.service import prepare_cn_futures_data
    from market.cn_futures.share import cn_futures_spec

    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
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
                listed_at=date(2026, 11, 30),
            )
        )
        session.commit()

    rows = []
    for day, settle in (("2026-12-02", 70000.0), ("2026-12-04", 70200.0)):
        rows.append(
            {
                "timestamp": parquet_store.day_to_ns(day),
                "open": settle - 100,
                "high": settle + 100,
                "low": settle - 200,
                "close": settle,
                "volume": 100,
                "amount": 50000.0,
                "open_interest": 1000,
                "settle": settle,
                "pre_settle": settle - 50,
                "turnover": 5.0,
                "source": "exchange_official",
            }
        )
    parquet_store.save_bars("CU2705.SHFE", pd.DataFrame(rows))
    parquet_store.save_no_trade_dates("CU2705.SHFE", {"2026-12-03"})
    monkeypatch.setattr("market.cn_futures.service._today", lambda: "2026-12-05")

    with Session(engine) as session:
        session.add(
            MarketDataDataset(
                instrument_id="CU2705.SHFE",
                venue="SHFE",
                raw_symbol="CU2705",
                source="exchange_official",
                data_type="kline",
                interval="1d",
                adjust="raw",
                start_ts=parquet_store.day_to_ns("2026-12-02"),
                end_ts=parquet_store.day_to_ns("2026-12-04"),
                provider_version="test",
            )
        )
        session.commit()
        spec = cn_futures_spec(
            "CU2705.SHFE",
            listed_at="2026-11-30",
            last_trade_date="2027-05-17",
            multiplier=5,
            price_tick=1,
            underlying="cu",
        )
        standard, metadata = prepare_cn_futures_data(
            session,
            spec,
            "2026-12-02",
            "2026-12-05",
            calendar_dates=["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
        )

    assert len(standard) == 2
    assert metadata["no_trade_days_skipped"] == ["2026-12-03"]
    assert metadata["unclosed_session_excluded"] is True
    assert metadata["last_trade_date_in_data"] == "2026-12-04"
