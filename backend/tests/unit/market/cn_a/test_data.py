"""A 股回测数据准备测试：从新表读取、覆盖门禁与结果元数据。"""

import json
from datetime import UTC, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import CnADailyKline, MarketDataDataset
from market.cn_a.akshare_provider import cn_trade_date_to_utc_ns
from market.cn_a.data import load_cn_a_backtest_data
from market.cn_a.gate import CnDataGateError
from market.cn_a.share import cn_a_share_spec, register_cn_a_spec

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "akshare"


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        register_cn_a_spec(session, cn_a_share_spec("600000.XSHG"))
        session.commit()
        yield session


def _calendar():
    payload = json.loads((FIXTURES / "calendar_trade_date_hist_sina.json").read_text(encoding="utf-8"))
    return payload["trade_dates"]


def _seed_dataset(db: Session, start: str = "2025-12-01", end: str = "2025-12-05"):
    db.add(
        MarketDataDataset(
            instrument_id="600000.XSHG",
            venue="XSHG",
            raw_symbol="600000",
            source="akshare_tx",
            data_type="kline",
            interval="1d",
            adjust="raw",
            start_ts=cn_trade_date_to_utc_ns(start),
            end_ts=cn_trade_date_to_utc_ns(end),
            provider_version="1.20.74",
        )
    )
    db.commit()


def _rights_empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["公告日期", "配股方案", "除权日"])


def _share_changes_empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["公告日期", "变动日期", "变动原因"])


def _seed_bars(db: Session, days: list[str], instrument_id: str = "600000.XSHG"):
    for day in days:
        ts = int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp() * 1e9)
        db.add(
            CnADailyKline(
                instrument_id=instrument_id,
                venue="XSHG",
                raw_symbol="600000",
                source="akshare_tx",
                timestamp=ts,
                open=Decimal(10),
                high=Decimal(11),
                low=Decimal("9.5"),
                close=Decimal("10.5"),
                volume=Decimal(1000000),
                amount=Decimal(10500000),
            )
        )
    db.commit()


def test_load_returns_standard_frame_and_metadata(db_session):
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    _seed_bars(db_session, days)
    _seed_dataset(db_session)
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    df, meta = load_cn_a_backtest_data(
        db_session,
        instrument_id="600000.XSHG",
        start="2025-12-01",
        end="2025-12-05",
        calendar_dates=_calendar(),
        corporate_actions=dividend,
        rights_issue_actions=_rights_empty(),
        share_change_actions=_share_changes_empty(),
    )
    assert len(df) == 5
    assert {"timestamp", "open", "high", "low", "close", "volume"} <= set(df.columns)
    assert meta["instrument_id"] == "600000.XSHG"
    assert meta["currency"] == "CNY"
    assert meta["adjust"] == "raw"
    assert meta["instrument_class"] == "equity"
    assert meta["spec_version"] == "cn_a_main_board.v1"
    assert meta["multiplier"] == "1"
    assert meta["lot_size"] == 100
    assert meta["t_plus_one"] is True
    assert meta["corporate_actions"]["status"] == "none_detected"
    assert meta["source"] == "akshare_tx"
    assert len(meta["limitations"]) >= 4


def test_missing_trade_day_blocks_backtest(db_session):
    _seed_bars(db_session, ["2025-12-01", "2025-12-02", "2025-12-04", "2025-12-05"])
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    with pytest.raises(CnDataGateError, match="2025-12-03"):
        load_cn_a_backtest_data(
            db_session,
            instrument_id="600000.XSHG",
            start="2025-12-01",
            end="2025-12-05",
            calendar_dates=_calendar(),
            corporate_actions=dividend,
            rights_issue_actions=_rights_empty(),
            share_change_actions=_share_changes_empty(),
        )


def test_missing_dataset_binding_blocks_backtest(db_session):
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    _seed_bars(db_session, days)
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    with pytest.raises(CnDataGateError, match="数据集绑定必须唯一"):
        load_cn_a_backtest_data(
            db_session,
            instrument_id="600000.XSHG",
            start="2025-12-01",
            end="2025-12-05",
            calendar_dates=_calendar(),
            corporate_actions=dividend,
            rights_issue_actions=_rights_empty(),
            share_change_actions=_share_changes_empty(),
        )


def test_dataset_coverage_gap_blocks_backtest(db_session):
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    _seed_bars(db_session, days)
    _seed_dataset(db_session, end="2025-12-03")
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    with pytest.raises(CnDataGateError, match="未覆盖请求"):
        load_cn_a_backtest_data(
            db_session,
            instrument_id="600000.XSHG",
            start="2025-12-01",
            end="2025-12-05",
            calendar_dates=_calendar(),
            corporate_actions=dividend,
            rights_issue_actions=_rights_empty(),
            share_change_actions=_share_changes_empty(),
        )


def test_dataset_coverage_uses_first_and_last_trading_day(db_session):
    """请求端点是周末时，不应要求数据集登记到周末自然日。"""
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    _seed_bars(db_session, days)
    _seed_dataset(db_session, start="2025-12-01", end="2025-12-05")
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    df, _ = load_cn_a_backtest_data(
        db_session,
        instrument_id="600000.XSHG",
        start="2025-11-29",
        end="2025-12-07",
        calendar_dates=_calendar(),
        corporate_actions=dividend,
        rights_issue_actions=_rights_empty(),
        share_change_actions=_share_changes_empty(),
    )
    assert len(df) == 5


def test_unregistered_or_inactive_spec_blocks_backtest(db_session):
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    _seed_bars(db_session, days, instrument_id="601318.XSHG")
    db_session.add(
        MarketDataDataset(
            instrument_id="601318.XSHG",
            venue="XSHG",
            raw_symbol="601318",
            source="akshare_tx",
            data_type="kline",
            interval="1d",
            adjust="raw",
            start_ts=cn_trade_date_to_utc_ns(days[0]),
            end_ts=cn_trade_date_to_utc_ns(days[-1]),
            provider_version="1.20.74",
        )
    )
    db_session.commit()
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    kwargs = dict(
        instrument_id="601318.XSHG",
        start="2025-12-01",
        end="2025-12-05",
        calendar_dates=_calendar(),
        corporate_actions=dividend,
        rights_issue_actions=_rights_empty(),
        share_change_actions=_share_changes_empty(),
    )
    with pytest.raises(ValueError, match="尚未注册"):
        load_cn_a_backtest_data(db_session, **kwargs)

    record = register_cn_a_spec(db_session, cn_a_share_spec("601318.XSHG"))
    record.active = False
    db_session.commit()
    with pytest.raises(ValueError, match="已停用"):
        load_cn_a_backtest_data(db_session, **kwargs)


def test_download_registration_does_not_reactivate_inactive_spec(db_session):
    spec = cn_a_share_spec("600000.XSHG")
    record = register_cn_a_spec(db_session, spec)
    record.active = False
    db_session.commit()

    register_cn_a_spec(db_session, spec)
    db_session.commit()
    assert record.active is False


def test_invalid_ohlcv_in_stored_row_blocks_backtest(db_session):
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    _seed_bars(db_session, days)
    _seed_dataset(db_session)
    broken = db_session.scalars(select(CnADailyKline).where(CnADailyKline.instrument_id == "600000.XSHG")).first()
    broken.high = Decimal("9.0")  # high < low，绕过下载校验直接改库也必须被读取门禁拦截
    db_session.commit()
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    with pytest.raises(CnDataGateError, match="OHLCV 非法"):
        load_cn_a_backtest_data(
            db_session,
            instrument_id="600000.XSHG",
            start="2025-12-01",
            end="2025-12-05",
            calendar_dates=_calendar(),
            corporate_actions=dividend,
            rights_issue_actions=_rights_empty(),
            share_change_actions=_share_changes_empty(),
        )


def test_no_dataset_returns_readable_error(db_session):
    with pytest.raises(CnDataGateError, match="无可用 A 股日线"):
        load_cn_a_backtest_data(
            db_session,
            instrument_id="600000.XSHG",
            start="2025-12-01",
            end="2025-12-05",
            calendar_dates=_calendar(),
            corporate_actions=pd.DataFrame(),
            rights_issue_actions=_rights_empty(),
            share_change_actions=_share_changes_empty(),
        )
