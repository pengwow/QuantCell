"""回测按完整 instrument_id 覆盖参数的合并行为。"""

import pandas as pd
import pytest
from pydantic import ValidationError

from backtest.engine_service import EventDrivenBacktestService
from backtest.schemas import BacktestConfig, StrategyConfig
from backtest.strategy_loader_service import StrategyLoaderService
from strategy.core import Action, ActionType

BTC = "BTCUSDT.BINANCE"
ETH = "ETHUSDT.BINANCE"


class _FakeStrategy:
    """BacktestLoop 只需 on_start/on_bar/on_stop；on_bar 恒 Hold。"""

    def __init__(self):
        self.config = type("C", (), {"instrument_id": BTC, "params": {}})()

    def on_start(self, ctx=None):
        pass

    def on_bar(self, bar, ctx=None):
        return Action(ActionType.Hold, 0.0, 0.0, "fake", 0)

    def on_stop(self, ctx=None):
        pass


def _df():
    idx = pd.date_range("2025-01-01", periods=5, freq="15min")
    return pd.DataFrame(
        {"open": [100.0] * 5, "high": [101.0] * 5, "low": [99.0] * 5, "close": [100.0] * 5, "volume": [10.0] * 5},
        index=idx,
    )


class _FakeProvider:
    def __init__(self):
        self.load_calls = []

    def load_multiple(self, **kwargs):
        self.load_calls.append(kwargs)
        symbols = kwargs.get("symbols") or []
        return {f"{symbol}_15m": _df() for symbol in symbols}, None


def _capture_loader(monkeypatch):
    calls = []

    def fake_load(strategy_name, strategy_params, instrument_ids=None, bar_types=None, run_mode=None):
        calls.append((list(instrument_ids or []), dict(strategy_params)))
        return _FakeStrategy()

    monkeypatch.setattr(StrategyLoaderService, "load_strategy", staticmethod(fake_load))
    return calls


def _run(monkeypatch, by_instrument, instrument_ids, capital_mode="per_symbol"):
    calls = _capture_loader(monkeypatch)
    monkeypatch.setattr(EventDrivenBacktestService, "_load_funding", lambda self, *a, **k: None)
    provider = _FakeProvider()
    svc = EventDrivenBacktestService(provider)
    result = svc.run_backtest(
        strategy_name="grid",
        strategy_params={"levels": 20},
        strategy_params_by_instrument=by_instrument,
        instrument_ids=instrument_ids,
        timeframes=["15m"],
        engine_config={"runner": "python", "initial_cash": 10000.0, "capital_mode": capital_mode},
    )
    return calls, provider, result


def test_per_instrument_loop_resolves_params_when_overrides_present(monkeypatch):
    """有覆盖：逐标的加载、参数 = 公共 + 覆盖；ETH 未覆盖 → 公共参数。"""
    calls, _, _ = _run(monkeypatch, {BTC: {"lower": 80.0}}, [BTC, ETH])
    assert len(calls) == 2
    params_seen = [params for _, params in calls]
    assert {"levels": 20, "lower": 80.0} in params_seen
    assert {"levels": 20} in params_seen


def test_shared_pool_resolves_params_per_instrument(monkeypatch):
    """共享资金池路径同样逐标的解析。"""
    calls, _, _ = _run(monkeypatch, {BTC: {"lower": 80.0}}, [BTC, ETH], capital_mode="shared")
    params_seen = [params for _, params in calls]
    assert {"levels": 20, "lower": 80.0} in params_seen
    assert {"levels": 20} in params_seen


def test_per_instrument_loop_keeps_single_instance_without_overrides(monkeypatch):
    """无覆盖：维持单一实例复用。"""
    calls, _, _ = _run(monkeypatch, {}, [BTC, ETH])
    assert len(calls) == 1
    assert calls[0][1] == {"levels": 20}


def test_backtest_strategy_config_accepts_by_instrument():
    cfg = StrategyConfig(
        strategy_name="grid",
        params={},
        strategy_params_by_instrument={BTC: {"lower": 1.0}},
    )
    assert cfg.strategy_params_by_instrument == {BTC: {"lower": 1.0}}


def test_backtest_strategy_config_defaults_by_instrument_none():
    assert StrategyConfig(strategy_name="grid").strategy_params_by_instrument is None


def test_legacy_symbols_request_is_rejected_not_aliased():
    with pytest.raises(ValidationError, match="symbols"):
        BacktestConfig(symbols=[BTC])
    with pytest.raises(ValidationError, match="strategy_params_by_symbol"):
        StrategyConfig(
            strategy_name="grid",
            strategy_params_by_symbol={"BTCUSDT": {"lower": 1.0}},
        )


def test_raw_map_rejects_two_venues_for_same_local_data():
    with pytest.raises(ValueError, match="数据源未按 venue 隔离"):
        EventDrivenBacktestService._build_raw_instrument_map([BTC, "BTCUSDT.OKX"])


def test_loaded_data_key_handles_raw_with_underscore():
    mapping = EventDrivenBacktestService._build_raw_instrument_map([BTC])
    instrument_id, raw = EventDrivenBacktestService._resolve_loaded_instrument("BTC_USDT_1h", ["1h"], mapping)
    assert instrument_id == BTC
    assert raw == "BTCUSDT"


def test_non_binance_venue_survives_data_and_result_boundary(monkeypatch):
    okx_btc = "BTCUSDT.OKX"
    _, provider, result = _run(monkeypatch, {}, [okx_btc])

    assert provider.load_calls[0]["symbols"] == ["BTCUSDT"]
    assert f"{okx_btc}_15m" in result
    assert result[f"{okx_btc}_15m"]["instrument_id"] == okx_btc
