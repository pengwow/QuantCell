"""BacktestConfig.margin_specs 校验：完整 instrument_id 必须属于本轮回测。"""

import pytest
from pydantic import ValidationError

from backtest.schemas import BacktestConfig, InstrumentMarginSpec

BTC = "BTCUSDT-PERP.BINANCE"
ETH = "ETHUSDT-PERP.BINANCE"
SOL = "SOLUSDT-PERP.BINANCE"


def _config(**overrides):
    base = {
        "asset_class": "crypto",
        "venue": "BINANCE",
        "instrument_ids": [BTC, ETH],
        "start_time": "2024-01-01 00:00:00",
        "end_time": "2024-02-01 00:00:00",
    }
    base.update(overrides)
    return BacktestConfig(**base)


def test_spot_rejects_margin_specs():
    with pytest.raises(ValidationError):
        _config(instrument_ids=["BTCUSDT.BINANCE"], margin_specs=[{"instrument_id": "BTCUSDT.BINANCE", "leverage": 10}])


def test_futures_accepts_margin_specs():
    cfg = _config(margin_specs=[{"instrument_id": BTC, "leverage": 10}])
    assert cfg.margin_specs[0].leverage == 10.0
    assert cfg.margin_specs[0].margin_mode == "cross"


def test_unknown_instrument_rejected():
    with pytest.raises(ValidationError):
        _config(margin_specs=[{"instrument_id": SOL, "leverage": 5}])


def test_mixed_spot_and_swap_rejected():
    with pytest.raises(ValidationError, match="混合"):
        _config(instrument_ids=["BTCUSDT.BINANCE", BTC])


def test_duplicate_instrument_rejected():
    with pytest.raises(ValidationError):
        _config(
            margin_specs=[
                {"instrument_id": BTC, "leverage": 5},
                {"instrument_id": BTC, "leverage": 10},
            ],
        )


@pytest.mark.parametrize("leverage", [0, 0.5, 126])
def test_leverage_out_of_range_rejected(leverage):
    with pytest.raises(ValidationError):
        InstrumentMarginSpec(instrument_id=BTC, leverage=leverage)


def test_global_leverage_must_be_at_least_one():
    with pytest.raises(ValidationError):
        _config(leverage=0)


def test_legacy_margin_symbol_is_rejected_instead_of_ignored():
    with pytest.raises(ValidationError, match="symbol"):
        InstrumentMarginSpec(symbol="BTCUSDT-PERP", leverage=20)
