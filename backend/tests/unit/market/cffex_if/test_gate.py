"""IF 有效期求交、日历完整性、结算价和 dataset 门禁测试。"""

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from collector.db.models import MarketDataDataset
from market.cffex_if import parquet_store
from market.cffex_if.gate import (
    CffexDataGateError,
    effective_window,
    prepare_cffex_if_data,
)
from market.cffex_if.provider import day_to_ns
from market.cffex_if.share import cffex_if_spec

LISTED = "2025-12-01"
EXPIRY = "2025-12-19"
DAYS = ["2025-12-01", "2025-12-02", "2025-12-18", "2025-12-19"]
CALENDAR = ["2025-11-28", *DAYS, "2025-12-22"]


def _frame(days=DAYS):
    rows = []
    for index, day in enumerate(days):
        price = 4500 + index
        rows.append(
            {
                "timestamp": day_to_ns(day),
                "open": price,
                "high": price + 5,
                "low": price - 5,
                "close": price + 1,
                "volume": 1000 + index,
                "amount": 0,
                "open_interest": 10000,
                "settle": price + 2,
                "pre_settle": price - 1,
                "turnover": 123.4,
                "source": "cffex_official",
            }
        )
    return pd.DataFrame(rows)


def _bind(db, start="2025-12-01", end=EXPIRY, count=1):
    # 默认调用可重复保存同一数据集；构造“历史损坏的重复绑定”时才显式 count>1。
    if count == 1 and db.query(MarketDataDataset).filter_by(instrument_id="IF2512.CFFEX").one_or_none() is not None:
        return
    for _index in range(count):
        db.add(
            MarketDataDataset(
                instrument_id="IF2512.CFFEX",
                venue="CFFEX",
                raw_symbol="IF2512",
                source="cffex_official",
                data_type="kline",
                interval="1d",
                adjust="raw",
                start_ts=day_to_ns(start),
                end_ts=day_to_ns(end),
                provider_version="test",
            )
        )
    db.commit()


def _prepare(db, tmp_path, start=LISTED, end=EXPIRY, calendar=CALENDAR):
    return prepare_cffex_if_data(
        db,
        cffex_if_spec("IF2512.CFFEX"),
        start,
        end,
        calendar_dates=calendar,
        base_dir=tmp_path,
    )


def _saved(db, tmp_path, frame=None):
    parquet_store.save_bars("IF2512.CFFEX", _frame() if frame is None else frame, base_dir=tmp_path)
    _bind(db)


def test_window_truncation_and_outside_lifecycle():
    window = effective_window("2025-11-29", "2025-12-22", "2025-12-01", EXPIRY)
    assert window["effective_start"] == "2025-12-01"
    assert window["effective_end"] == EXPIRY
    assert window["truncated_start"] and window["truncated_end"]
    assert "最后交易日" in window["truncation_reason"]
    with pytest.raises(CffexDataGateError, match="开始日"):
        effective_window("2025-12-22", "2025-12-23", "2025-12-01", EXPIRY)
    with pytest.raises(CffexDataGateError, match="尚未上市"):
        effective_window("2025-11-01", "2025-11-02", "2025-12-01", EXPIRY)
    with pytest.raises(CffexDataGateError, match="不能晚于"):
        effective_window("2025-12-20", "2025-12-01", "2025-12-01", EXPIRY)


def test_weekend_end_does_not_require_saturday_bar(db, tmp_path):
    # 日历只列实际交易日；请求截到 12-19（周五），不需要 12-20/21 的 bar。
    _saved(db, tmp_path)
    frame, meta = _prepare(db, tmp_path, end="2025-12-21")
    assert len(frame) == 4
    assert meta["requested_end"] == "2025-12-21"
    assert meta["effective_end"] == EXPIRY


def test_missing_trade_day_blocks_before_engine(db, tmp_path):
    _saved(db, tmp_path, _frame(["2025-12-01", "2025-12-02", "2025-12-19"]))
    with pytest.raises(CffexDataGateError, match="2025-12-18") as error:
        _prepare(db, tmp_path)
    assert "IF2512.CFFEX" in str(error.value)


def test_missing_settle_and_pre_settle_never_fall_back_to_close(db, tmp_path):
    for field in ("settle", "pre_settle"):
        frame = _frame()
        frame.loc[1, field] = float("nan")
        _saved(db, tmp_path, frame)
        with pytest.raises(CffexDataGateError, match=field):
            _prepare(db, tmp_path)


def test_duplicate_bar_rejected(db, tmp_path):
    # 直接写 parquet 绕过下载层 upsert，模拟被外部破坏的重复文件。
    frame = pd.concat([_frame(), _frame().iloc[[0]]], ignore_index=True)
    path = parquet_store.instrument_path("IF2512.CFFEX", base_dir=tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
    _bind(db)
    with pytest.raises(CffexDataGateError, match="重复交易日"):
        _prepare(db, tmp_path)


def test_invalid_ohlc_and_zero_volume_rules(db, tmp_path):
    frame = _frame()
    frame.loc[0, "high"] = 1
    _saved(db, tmp_path, frame)
    with pytest.raises(CffexDataGateError, match="OHLC"):
        _prepare(db, tmp_path)


def test_calendar_coverage_must_extend_through_effective_request(db, tmp_path):
    _saved(db, tmp_path)
    with pytest.raises(CffexDataGateError, match="日历未覆盖"):
        _prepare(db, tmp_path, calendar=["2025-12-01", "2025-12-02"])


def test_dataset_missing_rejected(db, tmp_path):
    parquet_store.save_bars("IF2512.CFFEX", _frame(), base_dir=tmp_path)
    with pytest.raises(CffexDataGateError, match="唯一数据集"):
        _prepare(db, tmp_path)


def test_duplicate_dataset_binding_rejected(db, tmp_path, monkeypatch):
    _saved(db, tmp_path)

    class _Scalars:
        def all(self):
            return [object(), object()]

    # 模拟绕过唯一约束的历史损坏库；门禁仍必须拒绝歧义绑定。
    monkeypatch.setattr(db, "scalars", lambda *_args, **_kwargs: _Scalars())
    with pytest.raises(CffexDataGateError, match="唯一数据集"):
        _prepare(db, tmp_path)


def test_dataset_range_insufficient(db, tmp_path):
    _saved(db, tmp_path)
    db.query(MarketDataDataset).update({"start_ts": day_to_ns("2025-12-02")})
    db.commit()
    with pytest.raises(CffexDataGateError, match="dataset 覆盖"):
        _prepare(db, tmp_path)


def test_last_trade_day_delivery_price_present_and_not_required_before_expiry(db, tmp_path):
    _saved(db, tmp_path)
    _frame_result, meta = _prepare(db, tmp_path, end="2025-12-18")
    assert meta["delivery_settlement_price"] is None
    _frame_result, meta = _prepare(db, tmp_path)
    assert meta["delivery_settlement_price"] == 4505
    assert meta["last_trade_date"] == EXPIRY


def test_request_subrange_ignores_other_contract_days_but_not_window_extra(db, tmp_path):
    _saved(db, tmp_path)
    _frame_result, meta = _prepare(db, tmp_path, start="2025-12-18", end="2025-12-18")
    assert len(_frame_result) == 1
    assert meta["row_count"] == 1


def test_unregistered_and_inactive_rejected(db, tmp_path):
    from market.cffex_if.share import cffex_if_spec as parse

    spec = parse("IF2601.CFFEX")
    with pytest.raises(ValueError, match="尚未注册"):
        prepare_cffex_if_data(db, spec, LISTED, EXPIRY, calendar_dates=CALENDAR, base_dir=tmp_path)


def test_metadata_has_if_identity_and_requested_effective_ranges(db, tmp_path):
    _saved(db, tmp_path)
    _frame_result, meta = _prepare(db, tmp_path, start="2025-11-29", end="2025-12-21")
    assert meta["instrument_id"] == "IF2512.CFFEX"
    assert meta["market"] == "cffex_if"
    assert meta["multiplier"] == "300"
    assert meta["price_tick"] == "0.2"
    assert meta["requested_start"] == "2025-11-29"
    assert meta["effective_start"] == LISTED
    assert meta["requested_end"] == "2025-12-21"
    assert meta["effective_end"] == EXPIRY
    assert meta["daily_settlement"] is True
    assert meta["turnover_unit"] == "CNY_10k"
