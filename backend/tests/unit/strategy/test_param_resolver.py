"""策略参数按完整 instrument_id 覆盖解析。"""

import pytest

from strategy.param_resolver import normalize_instrument_id_key, resolve_strategy_params


@pytest.mark.parametrize("instrument_id", [None, ""])
def test_resolve_without_instrument_id_returns_base_copy(instrument_id):
    base = {"levels": 20}
    out = resolve_strategy_params(base, {"BTCUSDT.BINANCE": {"lower": 100.0}}, instrument_id)
    assert out == {"levels": 20}
    out["levels"] = 99  # 返回值是新 dict，不得修改入参
    assert base == {"levels": 20}


def test_resolve_merges_override_over_base():
    by_instrument = {"BTCUSDT.BINANCE": {"lower": 100.0, "levels": 12}}
    assert resolve_strategy_params({"levels": 20}, by_instrument, "BTCUSDT.BINANCE") == {
        "levels": 12,
        "lower": 100.0,
    }


def test_resolve_empty_values_do_not_override():
    by_instrument = {"BTCUSDT.BINANCE": {"lower": None, "levels": ""}}
    assert resolve_strategy_params({"levels": 20}, by_instrument, "BTCUSDT.BINANCE") == {"levels": 20}


def test_resolve_instrument_without_override_gets_base():
    assert resolve_strategy_params({"levels": 20}, {"BTCUSDT.BINANCE": {"lower": 1.0}}, "ETHUSDT.BINANCE") == {
        "levels": 20
    }


def test_resolve_handles_none_inputs():
    assert resolve_strategy_params(None, None, None) == {}
    assert resolve_strategy_params({"a": 1}, None, "BTCUSDT.BINANCE") == {"a": 1}


def test_normalize_instrument_id_key_requires_full_id():
    assert normalize_instrument_id_key("btcusdt.binance") == "BTCUSDT.BINANCE"
    assert normalize_instrument_id_key("ETHUSDT-PERP.OKX") == "ETHUSDT-PERP.OKX"
    with pytest.raises(ValueError, match=r"SYMBOL\.VENUE"):
        normalize_instrument_id_key("BTCUSDT")
    with pytest.raises(ValueError, match=r"SYMBOL\.VENUE"):
        normalize_instrument_id_key("BTC/USDT")


def test_resolve_does_not_fallback_across_venue_or_raw_symbol():
    by_instrument = {
        "BTCUSDT.BINANCE": {"lower": 100.0},
        "BTCUSDT-PERP.BINANCE": {"lower": 200.0},
    }
    assert resolve_strategy_params({}, by_instrument, "BTCUSDT.OKX") == {}
    assert resolve_strategy_params({}, by_instrument, "BTCUSDT-PERP.OKX") == {}
    assert resolve_strategy_params({}, by_instrument, "BTCUSDT-PERP.BINANCE") == {"lower": 200.0}
    with pytest.raises(ValueError, match=r"SYMBOL\.VENUE"):
        resolve_strategy_params({}, {"BTCUSDT": {"lower": 1.0}}, "BTCUSDT.BINANCE")
