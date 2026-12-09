"""官方样本解析、失败传播、Parquet 幂等和 dataset 绑定测试。"""

import json
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import MarketDataDataset
from market.cffex_if import parquet_store, provider
from market.cffex_if.service import download_cffex_if_daily

_FIXTURES = Path(__file__).parent / "fixtures"


def _frame(name: str) -> pd.DataFrame:
    return pd.DataFrame(json.loads((_FIXTURES / name).read_text(encoding="utf-8")))


def _contract(raw="IF2512"):
    frame = _frame("if2512_contract_info.json")
    return provider.normalize_contract_dates(frame, raw)


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
        session.rollback()


def test_frozen_official_day_fields():
    bar = provider.normalize_daily_frame(_frame("if2512_20251201.json"), "IF2512", "2025-12-01")
    assert bar is not None
    assert (bar.open, bar.high, bar.low, bar.close) == (4516.8, 4555.8, 4511.8, 4555.4)
    assert bar.settle == 4550.2
    assert bar.pre_settle == 4506.8
    assert bar.open_interest == 145600
    assert bar.volume == 68600
    assert bar.turnover == pytest.approx(9335762.52)
    assert bar.timestamp == provider.day_to_ns("2025-12-01")


def test_last_trade_day_settle_is_official_cash_settlement_price():
    bar = provider.normalize_daily_frame(_frame("if2512_20251219.json"), "IF2512", "2025-12-19")
    assert bar is not None
    assert bar.settle == 4572.2
    assert bar.open_interest == 0


def test_missing_contract_on_official_day_is_none():
    assert provider.normalize_daily_frame(_frame("if2512_20251201.json"), "IF2601", "2025-12-01") is None


def test_missing_required_column_is_hard_error():
    frame = _frame("if2512_20251201.json").drop(columns=["settle"])
    with pytest.raises(provider.CffexDataError, match="缺列"):
        provider.normalize_daily_frame(frame, "IF2512", "2025-12-01")


@pytest.mark.parametrize("field", ["settle", "pre_settle", "close"])
def test_zero_or_nan_prices_rejected(field):
    frame = _frame("if2512_20251201.json")
    frame.loc[0, field] = 0
    with pytest.raises(provider.CffexDataError):
        provider.normalize_daily_frame(frame, "IF2512", "2025-12-01")
    frame.loc[0, field] = float("nan")
    with pytest.raises(provider.CffexDataError):
        provider.normalize_daily_frame(frame, "IF2512", "2025-12-01")


def test_invalid_ohlc_rejected():
    frame = _frame("if2512_20251201.json")
    frame.loc[0, "high"] = 4000
    with pytest.raises(provider.CffexDataError, match="OHLC"):
        provider.normalize_daily_frame(frame, "IF2512", "2025-12-01")


def test_network_and_empty_response_not_silent_success(monkeypatch):
    def boom(**_kwargs):
        raise TimeoutError("proxy 127.0.0.1:7897")

    monkeypatch.setattr("akshare.futures_hist_daily_cffex", boom)
    with pytest.raises(provider.CffexDataError, match="获取失败"):
        provider.fetch_daily_bar("IF2512", "2025-12-01")

    monkeypatch.setattr("akshare.futures_hist_daily_cffex", lambda **_kwargs: None)
    with pytest.raises(provider.CffexDataError, match="None"):
        provider.fetch_daily_bar("IF2512", "2025-12-01")


def test_contract_dates_frozen_sample_and_missing_row():
    assert _contract() == ("2025-04-21", "2025-12-19")
    with pytest.raises(provider.CffexDataError, match="找不到"):
        provider.normalize_contract_dates(_frame("if2512_contract_info.json"), "IF2601")


def _download(db, tmp_path, days=("2025-12-01", "2025-12-19"), **kwargs):
    frames = {
        "2025-12-01": _frame("if2512_20251201.json"),
        "2025-12-19": _frame("if2512_20251219.json"),
    }

    def fetch_daily(raw, day):
        return provider.normalize_daily_frame(frames[day], raw, day) if day in frames else None

    options = dict(
        base_dir=tmp_path,
        fetch_daily=fetch_daily,
        fetch_contract=lambda _raw, _day: _contract(),
    )
    options.update(kwargs)
    return download_cffex_if_daily(db, "IF2512.CFFEX", days[0], days[-1], **options)


def test_download_ic_reports_200_multiplier(db, tmp_path):
    """下载返回值不能写死 IF=300；IC 目录/请求回显必须为 200。"""
    source = provider.normalize_daily_frame(_frame("if2512_20251201.json"), "IF2512", "2025-12-01")

    result = download_cffex_if_daily(
        db,
        "IC2512.CFFEX",
        "2025-12-01",
        "2025-12-01",
        base_dir=tmp_path,
        # bar 不含 symbol；fetch_daily 已按请求 raw 过滤，测试直接复用同值样本。
        fetch_daily=lambda _raw, _day: source,
        fetch_contract=lambda _raw, _day: _contract(),
    )
    assert result["raw_symbol"] == "IC2512"
    assert result["multiplier"] == 200
    assert result["price_tick"] == 0.2


def test_download_binds_parquet_spec_and_dataset_idempotently(db, tmp_path):
    result = _download(db, tmp_path)
    assert result["rows_fetched"] == 2
    assert result["multiplier"] == 300
    frame = parquet_store.read_bars("IF2512.CFFEX", base_dir=tmp_path)
    assert len(frame) == 2
    assert list(frame["settle"]) == [4550.2, 4572.2]
    assert list(frame["open_interest"]) == [145600, 0]
    assert "turnover" in frame.columns

    dataset = db.scalar(select(MarketDataDataset))
    assert dataset is not None
    assert dataset.source == "cffex_official"
    assert dataset.instrument_id == "IF2512.CFFEX"
    assert (dataset.venue, dataset.raw_symbol) == ("CFFEX", "IF2512")
    assert dataset.start_ts == provider.day_to_ns("2025-12-01")
    assert dataset.end_ts == provider.day_to_ns("2025-12-19")

    second = _download(db, tmp_path)
    assert second["rows_added"] == 0
    assert len(parquet_store.read_bars("IF2512.CFFEX", base_dir=tmp_path)) == 2
    assert len(db.scalars(select(MarketDataDataset)).all()) == 1


def test_download_rejects_range_outside_official_lifecycle(db, tmp_path):
    with pytest.raises(provider.CffexDataError, match="晚于官方最后交易日"):
        _download(db, tmp_path, days=("2025-12-01", "2025-12-22"))
    with pytest.raises(provider.CffexDataError, match="早于官方上市日"):
        download_cffex_if_daily(
            db,
            "IF2512.CFFEX",
            "2025-04-18",
            "2025-04-21",
            base_dir=tmp_path,
            fetch_daily=lambda *_: None,
            fetch_contract=lambda *_: _contract(),
        )


def test_all_empty_days_fail_without_dataset_or_parquet(db, tmp_path):
    with pytest.raises(provider.CffexDataError, match="未取得任何官方日线"):
        download_cffex_if_daily(
            db,
            "IF2512.CFFEX",
            "2025-12-01",
            "2025-12-02",
            base_dir=tmp_path,
            fetch_daily=lambda *_: None,
            fetch_contract=lambda *_: _contract(),
        )
    assert db.scalar(select(MarketDataDataset)) is None
    assert not parquet_store.instrument_path("IF2512.CFFEX", base_dir=tmp_path).exists()


def test_partial_fetch_failure_does_not_write_partial_batch(db, tmp_path):
    calls = 0

    def flaky(raw, day):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise provider.CffexDataError("模拟第二天网络失败")
        return provider.normalize_daily_frame(_frame("if2512_20251201.json"), raw, day)

    with pytest.raises(provider.CffexDataError, match="第二天"):
        download_cffex_if_daily(
            db,
            "IF2512.CFFEX",
            "2025-12-01",
            "2025-12-02",
            base_dir=tmp_path,
            fetch_daily=flaky,
            fetch_contract=lambda *_: _contract(),
        )
    assert not parquet_store.instrument_path("IF2512.CFFEX", base_dir=tmp_path).exists()
    assert db.scalar(select(MarketDataDataset)) is None
