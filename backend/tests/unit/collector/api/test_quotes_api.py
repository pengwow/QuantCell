"""行情报价补充 API 路由单测（服务层 monkeypatch）。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from collector.api import quotes as quotes_api


def _client(monkeypatch) -> TestClient:
    monkeypatch.setattr(
        quotes_api,
        "get_stock_quotes",
        lambda market, ids: {
            "market": market,
            "as_of": "15:30:01",
            "items": [{"instrument_id": ids[0], "price": 1512.0, "change_percent": -0.13}] if ids else [],
        },
    )
    monkeypatch.setattr(
        quotes_api,
        "get_futures_quotes",
        lambda ids: {
            "as_of": "2026-12-17 15:49:01",
            "items": [{"instrument_id": ids[0], "price": 3039.0}] if ids else [],
        },
    )
    app = FastAPI()
    app.include_router(quotes_api.router)
    return TestClient(app)


def test_stock_quotes_route(monkeypatch):
    client = _client(monkeypatch)
    response = client.get("/data/stock/quotes", params={"market": "cn_a", "instrument_ids": "600519.XSHG,000001.XSHE"})
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["market"] == "cn_a" and body["as_of"] == "15:30:01"
    assert body["items"] == [{"instrument_id": "600519.XSHG", "price": 1512.0, "change_percent": -0.13}]


def test_futures_quotes_route(monkeypatch):
    client = _client(monkeypatch)
    response = client.get("/data/futures/quotes", params={"instrument_ids": "RB2701.SHFE"})
    assert response.status_code == 200
    assert response.json()["data"] == {
        "as_of": "2026-12-17 15:49:01",
        "items": [{"instrument_id": "RB2701.SHFE", "price": 3039.0}],
    }


def test_quotes_route_rejects_too_many_ids(monkeypatch):
    client = _client(monkeypatch)
    ids = ",".join(f"{600000 + index}.XSHG" for index in range(201))
    assert client.get("/data/stock/quotes", params={"instrument_ids": ids}).status_code == 400
    assert client.get("/data/futures/quotes", params={"instrument_ids": ids}).status_code == 400
