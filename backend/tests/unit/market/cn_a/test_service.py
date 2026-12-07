"""A 股日线下载服务测试：参数校验、provider 调用与结果契约。"""

from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import InstrumentSpecRecord
from market.cn_a import service as cn_service
from market.cn_a.akshare_provider import CnADailyBar, CnAKlineFetchError, cn_trade_date_to_utc_ns
from market.cn_a.service import download_cn_a_daily


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _bars(days: list[str]) -> list[CnADailyBar]:
    return [
        CnADailyBar(
            instrument_id="600000.XSHG",
            venue="XSHG",
            raw_symbol="600000",
            source="akshare_tx",
            timestamp_ns=cn_trade_date_to_utc_ns(day),
            open=Decimal("11.41"),
            high=Decimal("11.55"),
            low=Decimal("11.37"),
            close=Decimal("11.54"),
            volume=Decimal(68000200),
            amount=Decimal(779356800),
        )
        for day in days
    ]


def test_download_success_contract(monkeypatch, db_session) -> None:
    monkeypatch.setattr(cn_service, "fetch_tx_daily", lambda raw, start, end: _bars(["2025-12-01", "2025-12-02"]))
    result = download_cn_a_daily(db_session, "600000.XSHG", "2025-12-01", "2025-12-02")
    assert result["instrument_id"] == "600000.XSHG"
    assert result["source"] == "akshare_tx"
    assert result["adjust"] == "raw"
    assert result["interval"] == "1d"
    assert result["rows_fetched"] == 2
    assert result["rows_added"] == 2
    record = db_session.get(InstrumentSpecRecord, "600000.XSHG")
    assert record is not None and record.active is True
    assert record.market == "cn_a" and record.lot_size == 100 and record.t_plus_one is True


def test_download_is_idempotent(monkeypatch, db_session) -> None:
    monkeypatch.setattr(cn_service, "fetch_tx_daily", lambda raw, start, end: _bars(["2025-12-01"]))
    assert download_cn_a_daily(db_session, "600000.XSHG", "2025-12-01", "2025-12-01")["rows_added"] == 1
    assert download_cn_a_daily(db_session, "600000.XSHG", "2025-12-01", "2025-12-01")["rows_added"] == 0


def test_download_rejects_unsupported_boards(db_session) -> None:
    with pytest.raises(ValueError, match="不支持"):
        download_cn_a_daily(db_session, "688001.XSHG", "2025-12-01", "2025-12-02")
    with pytest.raises(ValueError, match="不一致"):
        download_cn_a_daily(db_session, "600000.XSHE", "2025-12-01", "2025-12-02")


def test_download_rejects_invalid_date_range(db_session) -> None:
    with pytest.raises(ValueError, match="结束日期"):
        download_cn_a_daily(db_session, "600000.XSHG", "2025-12-05", "2025-12-01")
    with pytest.raises(ValueError, match="日期"):
        download_cn_a_daily(db_session, "600000.XSHG", "20251201", "2025-12-02")


def test_download_propagates_fetch_failure(monkeypatch, db_session) -> None:
    def boom(raw, start, end):
        raise CnAKlineFetchError("上游数据源不可用")

    monkeypatch.setattr(cn_service, "fetch_tx_daily", boom)
    with pytest.raises(CnAKlineFetchError, match="上游数据源不可用"):
        download_cn_a_daily(db_session, "600000.XSHG", "2025-12-01", "2025-12-02")
