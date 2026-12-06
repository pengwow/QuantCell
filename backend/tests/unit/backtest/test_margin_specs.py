"""BacktestConfig.margin_specs 校验：完整 instrument_id 必须属于本轮回测。"""

import pytest
from pydantic import ValidationError

from backtest.schemas import BacktestConfig, InstrumentMarginSpec

BTC = "BTCUSDT-PERP.BINANCE"
ETH = "ETHUSDT-PERP.BINANCE"
SOL = "SOLUSDT-PERP.BINANCE"


def _config(**overrides):
    base = {
        "instrument_ids": [BTC, ETH],
        "start_time": "2024-01-01 00:00:00",
        "end_time": "2024-02-01 00:00:00",
    }
    base.update(overrides)
    return BacktestConfig(**base)


@pytest.mark.parametrize(
    ("instrument_id", "trading_mode"),
    [
        ("BTCUSDT.BINANCE", "futures"),
        ("BTCUSDT-PERP.BINANCE", "spot"),
    ],
)
def test_instrument_type_must_match_trading_mode(instrument_id, trading_mode):
    with pytest.raises(ValidationError, match="trading_mode"):
        _config(instrument_ids=[instrument_id], trading_mode=trading_mode)


def test_spot_rejects_margin_specs():
    with pytest.raises(ValidationError):
        _config(trading_mode="spot", margin_specs=[{"instrument_id": BTC, "leverage": 10}])


def test_futures_accepts_margin_specs():
    cfg = _config(trading_mode="futures", margin_specs=[{"instrument_id": BTC, "leverage": 10}])
    assert cfg.margin_specs[0].leverage == 10.0
    assert cfg.margin_specs[0].margin_mode == "cross"


def test_unknown_instrument_rejected():
    with pytest.raises(ValidationError):
        _config(trading_mode="futures", margin_specs=[{"instrument_id": SOL, "leverage": 5}])


def test_duplicate_instrument_rejected():
    with pytest.raises(ValidationError):
        _config(
            trading_mode="futures",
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
