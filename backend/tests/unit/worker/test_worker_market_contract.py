"""Worker 市场契约：能力矩阵在路由/序列化边界生效。"""

import pytest
from fastapi import HTTPException

import strategy.models
from worker import schemas
from worker.models import Worker
from worker.routes import _validate_stored_worker_market, _validate_worker_market


def _config(**overrides):
    payload = {
        "asset_class": "crypto",
        "venue": "BINANCE",
        "instrument_class": "swap",
        "instruments_config": {"type": "instruments", "instrument_ids": ["BTCUSDT-PERP.BINANCE"]},
        "trading_mode": "paper",
    }
    payload.update(overrides)
    return schemas.TradingConfig(**payload)


def test_worker_accepts_binance_swap():
    _validate_worker_market(_config())


def test_worker_accepts_okx_swap():
    _validate_worker_market(_config(venue="OKX"))


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"instrument_class": "spot"}, "仅支持永续"),
        ({"venue": "OKX", "instrument_class": "spot"}, "BINANCE / OKX"),
        ({"asset_class": "stock", "venue": "XSHG", "instrument_class": "equity"}, "仅支持加密"),
        ({"asset_class": "futures", "venue": "CFFEX", "instrument_class": "futures"}, "仅支持加密"),
    ],
)
def test_worker_rejects_unsupported_market_with_400(overrides, reason):
    with pytest.raises(HTTPException) as exc:
        _validate_worker_market(_config(**overrides))
    assert exc.value.status_code == 400
    assert reason in str(exc.value.detail)


def test_worker_start_rejects_unresolved_config():
    worker = Worker(id=1, name="unresolved")
    worker.set_trading_config_dict(
        {
            "exchange": "binance",
            "market_type": "spot",
            "trading_mode": "paper",
            "migration_status": "unresolved",
            "migration_error": "market_type=margin 无等价执行路径",
        }
    )
    with pytest.raises(HTTPException) as exc:
        _validate_stored_worker_market(worker)
    assert exc.value.status_code == 400
    assert "待迁移" in str(exc.value.detail)


def test_worker_to_dict_exposes_market_identity():
    worker = Worker(id=1, name="market")
    worker.set_trading_config_dict(_config().model_dump())
    payload = worker.to_dict()
    assert payload["asset_class"] == "crypto"
    assert payload["venue"] == "BINANCE"
    assert payload["instrument_class"] == "swap"
    assert "exchange" not in payload
    assert "market_type" not in payload
