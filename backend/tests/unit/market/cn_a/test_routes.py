"""A 股日线下载 API 测试：成功契约、非法标的/区间 400、上游失败 502。"""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from main import app
from market.cn_a import service as cn_service
from market.cn_a.akshare_provider import CnADailyBar, CnAKlineFetchError, cn_trade_date_to_utc_ns

client = TestClient(app)


@pytest.fixture(autouse=True)
def _disable_auth(monkeypatch):
    monkeypatch.setenv("DEBUG", "true")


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


def _post(**payload):
    return client.post(
        "/api/v1/market/cn-a/daily-klines/download",
        json={"instrument_id": "600000.XSHG", "start_date": "2025-12-01", "end_date": "2025-12-05", **payload},
    )


def test_download_success(monkeypatch):
    monkeypatch.setattr(cn_service, "fetch_tx_daily", lambda raw, start, end: _bars(["2025-12-01", "2025-12-02"]))
    r = _post()
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["instrument_id"] == "600000.XSHG"
    assert data["currency"] == "CNY"
    assert data["rows_fetched"] == 2
    assert data["rows_added"] == 2


def test_download_invalid_instrument_400(monkeypatch):
    r = _post(instrument_id="688001.XSHG")
    assert r.status_code == 400
    assert "不支持" in r.json()["detail"]


def test_download_invalid_date_range_400(monkeypatch):
    r = _post(start_date="2025-12-05", end_date="2025-12-01")
    assert r.status_code == 400
    assert "结束日期" in r.json()["detail"]


def test_download_upstream_failure_502(monkeypatch):
    def boom(raw, start, end):
        raise CnAKlineFetchError("上游数据源不可用")

    monkeypatch.setattr(cn_service, "fetch_tx_daily", boom)
    r = _post()
    assert r.status_code == 502
    assert "上游数据源不可用" in r.json()["detail"]
