"""CFFEX 股指期货采集适配器：能力校验 / 天×全市场分发 / 单合约失败隔离 / 绑定。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import strategy.models  # noqa: F401  create_all 前必须注册 ORM 模型
import worker.models  # noqa: F401
from collector.db.database import Base
from collector.db.models import FuturesInstrument, MarketDataDataset
from collector.services import futures_collection
from market.cffex_if import parquet_store, provider


class _FakeManager:
    def __init__(self):
        self.started = None
        self.completed = None
        self.failed = None
        self.progress: list[tuple[int, int]] = []
        self.created: dict | None = None

    def create_task(self, task_type, **kwargs):
        self.created = {"task_type": task_type, "params": kwargs}
        return "task-1"

    def start_task(self, task_id):
        self.started = task_id
        return True

    def update_progress(self, task_id, **kwargs):
        self.progress.append((kwargs["completed"], kwargs["failed"]))
        return True

    def complete_task(self, task_id):
        self.completed = task_id
        return True

    def fail_task(self, task_id, message):
        self.failed = message
        return True


def _market_frame(raws=("IF2512", "IC2512"), close: float = 4500.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "symbol": raw,
                "open": close,
                "high": close + 10,
                "low": close - 10,
                "close": close,
                "volume": 100,
                "open_interest": 10,
                "turnover": 1000.0,
                "settle": 4501.0,
                "pre_settle": 4499.0,
            }
            for raw in raws
        ]
    )


def _patch_contract(monkeypatch, listed="2025-12-01", expiry="2025-12-19"):
    monkeypatch.setattr(
        futures_collection.provider, "fetch_contract_dates", lambda raw, day: (listed, expiry)
    )


def test_validate_futures_request_only_daily_kline():
    assert futures_collection.validate_futures_request(data_type="kline", intervals=[]) == "1d"
    assert futures_collection.validate_futures_request(data_type="kline", intervals=["1d"]) == "1d"
    for kwargs in (
        {"data_type": "aggTrades", "intervals": []},
        {"data_type": "kline", "intervals": ["1m"]},
    ):
        with pytest.raises(futures_collection.FuturesAdapterNotReady):
            futures_collection.validate_futures_request(**kwargs)


def test_create_task_carries_asset_venue_market(monkeypatch):
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)

    task_id = futures_collection.create_futures_collection_task(
        symbols=["IF2512.CFFEX"], start="2025-12-01", end="2025-12-19"
    )

    assert task_id == "task-1"
    assert manager.created["task_type"] == "download_futures"
    params = manager.created["params"]
    assert params["asset_class"] == "futures"
    assert params["venue"] == "CFFEX"
    assert params["market"] == "cffex_if"
    assert params["data_type"] == "kline"
    assert params["interval"] == ["1d"]
    assert params["adjust"] == "raw"


def test_fetch_is_per_day_not_per_contract(monkeypatch):
    """两天 × 两个合约只允许 2 次全市场请求（不是 4 次）。"""
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    _patch_contract(monkeypatch)

    fetched: list[str] = []

    def _fetch(day):
        fetched.append(day)
        return _market_frame()

    monkeypatch.setattr(futures_collection.provider, "fetch_daily_market_frame", _fetch)

    persisted: dict[str, int] = {}

    def _persist(db, spec, bars, **_kwargs):
        persisted[spec.instrument_id] = len(bars)
        return {"rows_added": len(bars), "rows_fetched": len(bars)}

    monkeypatch.setattr(futures_collection, "persist_cffex_bars", _persist)

    summary = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX", "IC2512.CFFEX"], "2025-12-01", "2025-12-02"
    )

    assert fetched == ["2025-12-01", "2025-12-02"]
    assert persisted == {"IF2512.CFFEX": 2, "IC2512.CFFEX": 2}
    assert summary["succeeded"] == 2 and summary["failed"] == 0
    assert manager.completed == "task-1"


def test_single_contract_failure_does_not_stop_batch(monkeypatch):
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    _patch_contract(monkeypatch)

    # IC2512 在官方全市场 frame 里没有行：只有它失败
    monkeypatch.setattr(
        futures_collection.provider, "fetch_daily_market_frame", lambda day: _market_frame(("IF2512",))
    )
    monkeypatch.setattr(
        futures_collection,
        "persist_cffex_bars",
        lambda db, spec, bars, **kwargs: {"rows_added": 1, "rows_fetched": 1},
    )

    summary = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX", "IC2512.CFFEX"], "2025-12-01", "2025-12-02"
    )

    assert summary["succeeded"] == 1
    assert summary["failed"] == 1
    assert "IC2512.CFFEX" in summary["errors"][0]
    assert summary["missing_days"]["IC2512.CFFEX"] == ["2025-12-01", "2025-12-02"]
    assert manager.completed == "task-1"


def test_all_days_fail_marks_task_failed(monkeypatch):
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    _patch_contract(monkeypatch)

    def _boom(day):
        raise provider.CffexDataError("上游超时")

    monkeypatch.setattr(futures_collection.provider, "fetch_daily_market_frame", _boom)

    summary = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX"], "2025-12-01", "2025-12-02"
    )

    assert summary["succeeded"] == 0 and summary["failed"] == 1
    assert summary["day_errors"]
    assert manager.completed is None and "全部合约失败" in manager.failed


def test_lifecycle_failure_is_isolated(monkeypatch):
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)

    def _contract(raw, day):
        if raw == "IC2512":
            raise provider.CffexDataError("合约已到期")
        return ("2025-12-01", "2025-12-19")

    monkeypatch.setattr(futures_collection.provider, "fetch_contract_dates", _contract)
    monkeypatch.setattr(
        futures_collection.provider, "fetch_daily_market_frame", lambda day: _market_frame(("IF2512",))
    )
    monkeypatch.setattr(
        futures_collection,
        "persist_cffex_bars",
        lambda db, spec, bars, **kwargs: {"rows_added": 1, "rows_fetched": 1},
    )

    summary = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX", "IC2512.CFFEX"], "2025-12-01", "2025-12-01"
    )

    assert summary["succeeded"] == 1 and summary["failed"] == 1
    assert "IC2512.CFFEX" in summary["errors"][0]


def test_lifecycle_falls_back_to_directory_when_official_params_down(monkeypatch, db_engine):
    """官方交易参数不可用时，用目录已确认的生命周期继续采集并标注 rule_fallback。"""
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    monkeypatch.setattr(
        futures_collection.provider,
        "fetch_contract_dates",
        lambda raw, day: (_ for _ in ()).throw(provider.CffexDataError("syntax error")),
    )
    monkeypatch.setattr(
        futures_collection.provider, "fetch_daily_market_frame", lambda day: _market_frame(("IF2512",))
    )

    @contextmanager
    def _session():
        with Session(db_engine) as session:
            yield session

    monkeypatch.setattr(futures_collection, "SessionLocal", _session)
    with Session(db_engine) as session:
        session.add(
            FuturesInstrument(
                instrument_id="IF2512.CFFEX",
                asset_class="futures",
                instrument_class="futures",
                venue="CFFEX",
                raw_symbol="IF2512",
                name="沪深300 IF2512",
                status="active",
                underlying="IF",
                multiplier=300,
                tick_size=0.2,
                margin_rate=0.12,
                listed_at=date(2025, 4, 21),
                expiry=date(2025, 12, 19),
                is_main=False,
            )
        )
        session.commit()

    captured: dict = {}

    def _persist(db, spec, bars, **_kwargs):
        captured["spec"] = spec
        return {"rows_added": len(bars), "rows_fetched": len(bars)}

    monkeypatch.setattr(futures_collection, "persist_cffex_bars", _persist)

    summary = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX"], "2025-12-01", "2025-12-01"
    )

    assert summary["succeeded"] == 1 and summary["failed"] == 0
    spec = captured["spec"]
    assert (spec.listed_at, spec.last_trade_date) == ("2025-04-21", "2025-12-19")
    assert spec.extra["expiry_source"] == "rule_fallback"


def test_lifecycle_rejects_without_official_or_directory(monkeypatch, db_engine):
    """官方不可用且目录没有生命周期时仍然拒绝，不能凭空猜上市日。"""
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    monkeypatch.setattr(
        futures_collection.provider,
        "fetch_contract_dates",
        lambda raw, day: (_ for _ in ()).throw(provider.CffexDataError("syntax error")),
    )

    @contextmanager
    def _session():
        with Session(db_engine) as session:
            yield session

    monkeypatch.setattr(futures_collection, "SessionLocal", _session)

    summary = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX"], "2025-12-01", "2025-12-01"
    )

    assert summary["succeeded"] == 0 and summary["failed"] == 1
    assert "目录缺少上市日/最后交易日" in summary["errors"][0]


@pytest.fixture()
def db_engine(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return engine


def test_end_to_end_writes_parquet_and_unique_dataset(db_engine, monkeypatch):
    manager = _FakeManager()
    monkeypatch.setattr(futures_collection, "task_manager", manager)
    _patch_contract(monkeypatch)
    monkeypatch.setattr(
        futures_collection.provider, "fetch_daily_market_frame", lambda day: _market_frame(("IF2512",))
    )

    @contextmanager
    def _session():
        with Session(db_engine) as session:
            yield session

    monkeypatch.setattr(futures_collection, "SessionLocal", _session)

    first = futures_collection.run_futures_daily_collection(
        "task-1", ["IF2512.CFFEX"], "2025-12-01", "2025-12-02"
    )
    assert first["succeeded"] == 1 and first["rows_added"] == 2

    frame = parquet_store.read_bars("IF2512.CFFEX")
    for column in (
        "timestamp",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "source",
        "open_interest",
        "settle",
        "pre_settle",
        "turnover",
    ):
        assert column in frame.columns
    assert sorted(frame["settle"].tolist()) == [4501.0, 4501.0]
    assert (frame["source"] == "cffex_official").all()

    with Session(db_engine) as session:
        datasets = session.scalars(select(MarketDataDataset)).all()
        assert len(datasets) == 1
        dataset = datasets[0]
        assert (dataset.source, dataset.interval, dataset.adjust) == ("cffex_official", "1d", "raw")
        assert dataset.start_ts == provider.day_to_ns("2025-12-01")
        assert dataset.end_ts == provider.day_to_ns("2025-12-02")

    # 幂等重跑：行数不增、dataset 仍只有一条
    second = futures_collection.run_futures_daily_collection(
        "task-2", ["IF2512.CFFEX"], "2025-12-01", "2025-12-02"
    )
    assert second["rows_added"] == 0
    with Session(db_engine) as session:
        assert len(session.scalars(select(MarketDataDataset)).all()) == 1


def test_scheduled_task_runs_download_futures(monkeypatch):
    from collector.utils import scheduled_task_manager as module

    calls: dict = {}

    class _FakeBusiness:
        @staticmethod
        def update(**kwargs):
            calls.setdefault("updates", []).append(kwargs)

        @staticmethod
        def get(task_id):
            return {
                "id": task_id,
                "name": "期货日线",
                "task_type": "download_futures",
                "symbols": ["IF2512.CFFEX"],
                "start_time": "2025-12-01 00:00:00",
                "end_time": "2025-12-19 00:00:00",
                "run_count": 0,
                "success_count": 0,
                "fail_count": 0,
            }

    monkeypatch.setattr(module, "ScheduledTaskBusiness", _FakeBusiness)

    def _create(symbols, start, end):
        calls["created"] = (symbols, start, end)
        return "task-9"

    def _run(task_id, symbols, start, end):
        calls["ran"] = (task_id, symbols, start, end)
        return {}

    monkeypatch.setattr(futures_collection, "create_futures_collection_task", _create)
    monkeypatch.setattr(futures_collection, "run_futures_daily_collection", _run)

    module.scheduled_task_manager._execute_task(7)

    assert calls["created"] == (["IF2512.CFFEX"], "2025-12-01", "2025-12-19")
    assert calls["ran"] == ("task-9", ["IF2512.CFFEX"], "2025-12-01", "2025-12-19")
    assert calls["updates"][-1]["status"] == "completed"
