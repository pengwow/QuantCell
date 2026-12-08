"""美股日线下载 API 测试：成功契约、非法标的/区间 400、上游失败 502（镜像 cn_a）。"""

import pytest
from fastapi.testclient import TestClient

from main import app
from market.us import service as us_service
from market.us.calendar import us_date_to_utc_ns
from market.us.provider import UsDailyBar, UsKlineFetchError

client = TestClient(app)


@pytest.fixture(autouse=True)
def _disable_auth(monkeypatch):
    monkeypatch.setenv("DEBUG", "true")


def _bars(days):
    return [UsDailyBar(us_date_to_utc_ns(d), 10.0, 11.0, 9.0, 10.5, 100.0) for d in days]


def _post(**payload):
    return client.post(
        "/api/v1/market/us/daily-klines/download",
        json={"instrument_id": "AAPL.XNAS", "start_date": "2025-12-01", "end_date": "2025-12-05", **payload},
    )


def test_download_success(monkeypatch):
    monkeypatch.setattr(us_service, "fetch_us_daily", lambda raw, start, end: _bars(["2025-12-01", "2025-12-02"]))
    r = _post()
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["instrument_id"] == "AAPL.XNAS"
    assert data["currency"] == "USD"
    assert data["adjust"] == "qfq"
    assert data["rows_fetched"] == 2
    assert data["rows_added"] == 2


def test_download_invalid_instrument_400():
    r = _post(instrument_id="AAPL.XSHG")
    assert r.status_code == 400
    assert "venue" in r.json()["detail"]


def test_download_invalid_date_range_400():
    r = _post(start_date="2025-12-05", end_date="2025-12-01")
    assert r.status_code == 400
    assert "结束日期" in r.json()["detail"]


def test_download_upstream_failure_502(monkeypatch):
    def boom(raw, start, end):
        raise UsKlineFetchError("上游数据源不可用")

    monkeypatch.setattr(us_service, "fetch_us_daily", boom)
    r = _post()
    assert r.status_code == 502
    assert "上游数据源不可用" in r.json()["detail"]
