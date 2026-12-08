"""预检接口的 asset_class/venue → candle_type 映射；raw_symbols 旧研究路径保留。"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backtest.precheck_service import PrecheckService
from backtest.routes import router


@pytest.fixture
def client(monkeypatch):
    captured = {}

    def fake_precheck(self, **kwargs):
        captured.update(kwargs)
        return {"all_available": True, "missing": [], "available": []}

    monkeypatch.setattr(PrecheckService, "precheck", fake_precheck)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), captured


@pytest.mark.parametrize(
    ("instrument_id", "asset_class", "venue", "candle_type"),
    [
        ("BTCUSDT.BINANCE", "crypto", "BINANCE", "spot"),
        ("BTCUSDT-PERP.BINANCE", "crypto", "BINANCE", "future"),
        ("600000.XSHG", "stock", "XSHG", "stock"),
    ],
)
def test_instrument_precheck_maps_to_candle_type(client, instrument_id, asset_class, venue, candle_type):
    http, captured = client
    response = http.get(
        "/api/v1/backtest/precheck-data",
        params={"instrument_ids": instrument_id, "intervals": "1d", "asset_class": asset_class, "venue": venue},
    )
    assert response.status_code == 200, response.text
    assert captured["candle_type"] == candle_type


def test_instrument_precheck_requires_asset_class_and_venue(client):
    http, _ = client
    response = http.get("/api/v1/backtest/precheck-data", params={"instrument_ids": "BTCUSDT.BINANCE", "intervals": "1d"})
    assert response.status_code == 400
    assert "asset_class" in response.json()["detail"]


def test_raw_symbols_research_path_keeps_candle_type(client):
    http, captured = client
    response = http.get(
        "/api/v1/backtest/precheck-data",
        params={"raw_symbols": "BTCUSDT", "intervals": "1h", "candle_type": "future"},
    )
    assert response.status_code == 200, response.text
    assert captured["candle_type"] == "future"
