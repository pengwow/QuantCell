"""CFFEX IF 下载 API 的 HTTP 契约与错误映射。"""

import pytest
from fastapi.testclient import TestClient

from main import app
from market.cffex_if.provider import CffexDataError
from market.cffex_if.routes import router

client = TestClient(app)


@pytest.fixture(autouse=True)
def _disable_auth(monkeypatch):
    monkeypatch.setenv("DEBUG", "true")


def _post(**overrides):
    payload = {
        "instrument_id": "IF2512.CFFEX",
        "start_date": "2025-12-01",
        "end_date": "2025-12-01",
    }
    payload.update(overrides)
    return client.post(router.prefix + "/daily-klines/download", json=payload)


def test_download_success(monkeypatch):
    from market.cffex_if import routes

    monkeypatch.setattr(
        routes,
        "download_cffex_if_daily",
        lambda _db, _iid, _start, _end: {
            "instrument_id": "IF2512.CFFEX",
            "rows_fetched": 1,
            "rows_added": 1,
            "turnover_unit": "CNY_10k",
            "last_trade_date": "2025-12-19",
        },
    )
    response = _post()
    assert response.status_code == 200
    assert response.json()["data"]["turnover_unit"] == "CNY_10k"


def test_invalid_identity_400():
    # 国债期货不属于本 profile；IH/IC/IM 已与 IF 一起放行。
    response = _post(instrument_id="T2512.CFFEX")
    assert response.status_code == 400


def test_invalid_date_422():
    response = _post(start_date="2025-12-19", end_date="2025-12-01")
    assert response.status_code == 422
    assert "结束日期不能早于开始日期" in response.text


def test_malformed_date_422():
    response = _post(start_date="2025/12/01")
    assert response.status_code == 422


def test_upstream_failure_502(monkeypatch):
    from market.cffex_if import routes

    def boom(*_args):
        raise CffexDataError("代理超时")

    monkeypatch.setattr(routes, "download_cffex_if_daily", boom)
    response = _post()
    assert response.status_code == 502
    assert "代理超时" in response.json()["detail"]
