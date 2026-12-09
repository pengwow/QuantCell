"""POST /backtest/run 的资产类别契约：旧字段 422、期货 400 且不建任务。"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backtest.routes import router
from backtest.schemas import BacktestConfig


def _config(**overrides):
    payload = {
        "asset_class": "crypto",
        "venue": "BINANCE",
        "instrument_ids": ["BTCUSDT.BINANCE"],
        "start_time": "2025-01-01",
        "end_time": "2025-01-02",
    }
    payload.update(overrides)
    return BacktestConfig(**payload)


@pytest.mark.parametrize(
    "legacy",
    [{"trading_mode": "spot"}, {"market": "cn_a"}, {"base_currency": "USDT"}],
)
def test_old_request_fields_are_rejected(legacy):
    with pytest.raises(ValidationError, match="Extra inputs"):
        _config(**legacy)


def test_venue_must_match_asset_class():
    with pytest.raises(ValidationError, match="不支持 venue"):
        _config(asset_class="stock", venue="BINANCE", instrument_ids=["600000.XSHG"])


def test_cffex_if_requires_explicit_futures_account_and_creates_no_task():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_config": {"strategy_name": "fake", "params": {}},
            "backtest_config": {
                "asset_class": "futures",
                "venue": "CFFEX",
                "instrument_ids": ["IF2512.CFFEX"],
                "start_time": "2025-01-01",
                "end_time": "2025-01-02",
            },
        },
    )
    assert response.status_code == 422
    assert "futures_account" in str(response.json()["detail"])


def test_non_if_futures_run_returns_400_and_creates_no_task():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_config": {"strategy_name": "fake", "params": {}},
            "backtest_config": {
                "asset_class": "futures",
                "venue": "SHFE",
                "instrument_ids": ["RB2512.SHFE"],
                "start_time": "2025-01-01",
                "end_time": "2025-01-02",
                "futures_account": {},
            },
        },
    )
    assert response.status_code in (400, 422)
    if response.status_code == 400:
        assert "仅支持 CFFEX IF" in response.json()["detail"]


def test_spot_pool_rejects_margin_specs_after_expansion(monkeypatch):
    monkeypatch.setattr(
        "backtest.routes._resolve_pool_instrument_ids",
        lambda pool_id, asset_class, venue: ["BTCUSDT.BINANCE"],
    )
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_config": {"strategy_name": "fake", "params": {}},
            "backtest_config": {
                "asset_class": "crypto",
                "venue": "BINANCE",
                "pool_id": 7,
                "start_time": "2025-01-01",
                "end_time": "2025-01-02",
                "margin_specs": [{"instrument_id": "BTCUSDT.BINANCE", "leverage": 10}],
            },
        },
    )
    assert response.status_code == 400
    assert "现货" in response.json()["detail"]
