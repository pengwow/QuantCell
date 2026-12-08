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


def test_instrument_precheck_requires_asset_class(client):
    http, _ = client
    response = http.get(
        "/api/v1/backtest/precheck-data", params={"instrument_ids": "BTCUSDT.BINANCE", "intervals": "1d"}
    )
    assert response.status_code == 400
    assert "asset_class" in response.json()["detail"]


def test_instrument_precheck_without_venue_allows_mixed_venues(client):
    """venue 是可选的口径断言：不给就按每个 ID 自己的 Venue 查盘（同 raw 跨 Venue 也放行）。"""
    http, captured = client
    response = http.get(
        "/api/v1/backtest/precheck-data",
        params={
            "instrument_ids": "BTCUSDT.BINANCE,BTCUSDT.OKX",
            "intervals": "1h",
            "asset_class": "crypto",
        },
    )
    assert response.status_code == 200, response.text
    assert captured["instrument_ids"] == ["BTCUSDT.BINANCE", "BTCUSDT.OKX"]


def test_stock_precheck_without_venue_rejected(client):
    http, _ = client
    response = http.get(
        "/api/v1/backtest/precheck-data",
        params={"instrument_ids": "600000.XSHG", "intervals": "1d", "asset_class": "stock"},
    )
    assert response.status_code == 400
    assert "venue" in response.json()["detail"]


def test_raw_symbols_research_path_keeps_candle_type(client):
    http, captured = client
    response = http.get(
        "/api/v1/backtest/precheck-data",
        params={"raw_symbols": "BTCUSDT", "intervals": "1h", "candle_type": "future"},
    )
    assert response.status_code == 200, response.text
    assert captured["candle_type"] == "future"


class TestPrecheckInstrumentDedup:
    """同一 raw 在不同 Venue 下是两份文件：预检按 ID 去重、按 ID 查盘，不拍平成 raw。"""

    def _write(self, root, venue: str, raw: str, interval: str) -> None:
        from utils.parquet_layout import crypto_kline_path

        path = crypto_kline_path(root, venue, "spot", interval, raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"parquet-placeholder")

    def test_same_raw_two_venues_checked_independently(self, tmp_path, monkeypatch):
        monkeypatch.setattr("utils.data_utils.get_source_data_dir", lambda: tmp_path)
        self._write(tmp_path, "BINANCE", "BTCUSDT", "1h")

        result = PrecheckService().precheck(
            instrument_ids=["BTCUSDT.BINANCE", "BTCUSDT.OKX"],
            raw_symbols=None,
            intervals=["1h"],
            candle_type="spot",
        )

        assert result["all_available"] is False
        assert [(item["instrument_id"], item["venue"]) for item in result["missing"]] == [("BTCUSDT.OKX", "OKX")]
        assert [item["instrument_id"] for item in result["available"]] == ["BTCUSDT.BINANCE"]

    def test_duplicate_ids_deduped_not_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr("utils.data_utils.get_source_data_dir", lambda: tmp_path)
        self._write(tmp_path, "BINANCE", "BTCUSDT", "1h")

        result = PrecheckService().precheck(
            instrument_ids=["BTCUSDT.BINANCE", "BTCUSDT.BINANCE"],
            raw_symbols=None,
            intervals=["1h"],
            candle_type="spot",
        )

        assert result["all_available"] is True
        assert len(result["available"]) == 1

    def test_perp_id_checks_future_directory(self, tmp_path, monkeypatch):
        monkeypatch.setattr("utils.data_utils.get_source_data_dir", lambda: tmp_path)
        from utils.parquet_layout import crypto_kline_path

        path = crypto_kline_path(tmp_path, "BINANCE", "future", "1h", "BTCUSDT")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"parquet-placeholder")

        result = PrecheckService().precheck(
            instrument_ids=["BTCUSDT-PERP.BINANCE"],
            raw_symbols=None,
            intervals=["1h"],
            candle_type="future",
        )

        # -PERP 决定 future 目录，与请求里的 candle_type 无关
        assert result["all_available"] is True
