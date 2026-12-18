"""/data/klines 时间参数与 order 校验测试

行情回放依赖毫秒时间戳分块取数；非法时间必须显式 400，禁止静默忽略过滤条件。
K 线已统一读 parquet，所以这里桩掉 parquet 服务而不是旧 DataService。
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import collector.services.kline_parquet_service as parquet_service
from collector.api.data import router


class StubKlineService:
    """捕获 get_kline_data 透传参数，返回固定成功结果"""

    last_kwargs: dict | None = None

    @classmethod
    def __call__(cls, **kwargs):
        cls.last_kwargs = kwargs
        return {"success": True, "message": "ok", "kline_data": []}


def make_client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture(autouse=True)
def stub_kline_service(monkeypatch):
    StubKlineService.last_kwargs = None
    monkeypatch.setattr(parquet_service, "get_kline_data", StubKlineService())


def test_invalid_start_time_returns_400():
    client = make_client()
    resp = client.get(
        "/data/klines",
        params={"symbol": "BTCUSDT", "interval": "1h", "start_time": "not-a-date"},
    )
    assert resp.status_code == 400
    assert "开始时间" in resp.json()["detail"]


def test_invalid_end_time_returns_400():
    client = make_client()
    resp = client.get(
        "/data/klines",
        params={"symbol": "BTCUSDT", "interval": "1h", "end_time": "2024/01/01"},
    )
    assert resp.status_code == 400
    assert "结束时间" in resp.json()["detail"]


def test_millisecond_timestamp_accepted_and_passed_through():
    client = make_client()
    resp = client.get(
        "/data/klines",
        params={"symbol": "BTCUSDT", "interval": "1h", "start_time": 1704067200000},
    )
    assert resp.status_code == 200
    assert resp.json()["code"] == 0
    # 纯数字 query 值到达 service 时可能是 int 或数字字符串，服务侧两种都按毫秒换算
    assert int(StubKlineService.last_kwargs["start_time"]) == 1704067200000


def test_order_asc_and_desc_passed_through():
    client = make_client()
    resp = client.get(
        "/data/klines",
        params={"symbol": "BTCUSDT", "interval": "1h", "order": "asc"},
    )
    assert resp.status_code == 200
    assert StubKlineService.last_kwargs["order"] == "asc"

    resp = client.get("/data/klines", params={"symbol": "BTCUSDT", "interval": "1h"})
    assert resp.status_code == 200
    assert StubKlineService.last_kwargs["order"] == "desc"


def test_crypto_venue_passed_through():
    client = make_client()
    resp = client.get(
        "/data/klines",
        params={"symbol": "BTCUSDT", "interval": "1h", "venue": "OKX"},
    )
    assert resp.status_code == 200
    assert StubKlineService.last_kwargs["venue"] == "OKX"
