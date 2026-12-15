"""RustStrategyAdapter 杠杆换算单测：杠杆只在 Python 侧乘一次。

Rust 引擎收到的是绝对数量；若这里之外再乘，会变成 leverage²。
"""

from __future__ import annotations

import pytest

from axon_bridge import Action
from strategy.base import BaseStrategy, StrategyConfig
from strategy.rust_adapter import RustStrategyAdapter


class _AlwaysBuy(BaseStrategy):
    def __init__(self):
        super().__init__(StrategyConfig(name="always_buy", instrument_id="BTCUSDT.BINANCE", params={}))

    def on_bar(self, bar, ctx):
        # ActionType 是 pyo3 暴露的类属性而非 str 枚举，构造 Action 需传字符串
        return Action(
            action_type="buy", confidence=1.0, target_position=0.1, model_id="always_buy", inference_time_us=0
        )


def _decide(leverage: float) -> float:
    adapter = RustStrategyAdapter(
        _AlwaysBuy(), initial_cash=10_000.0, instrument_id="BTCUSDT.BINANCE", leverage=leverage
    )
    out = adapter.decide({"close": 100.0, "open": 100.0, "high": 100.0, "low": 100.0, "volume": 1.0})
    return out["target_position"]


def test_instrument_id_contract_is_shared_by_config_context_and_adapter():
    strategy = _AlwaysBuy()
    adapter = RustStrategyAdapter(strategy, instrument_id="ETHUSDT.BINANCE")
    assert adapter.instrument_id == "ETHUSDT.BINANCE"
    assert not hasattr(adapter, "symbol")
    assert strategy.config.instrument_id == "ETHUSDT.BINANCE"
    assert strategy._ctx.instrument_id == "ETHUSDT.BINANCE"
    with pytest.raises(TypeError):
        StrategyConfig(name="old", symbol="BTCUSDT")
    with pytest.raises(TypeError):
        StrategyConfig(name="old", instrument="BTCUSDT.BINANCE")
    with pytest.raises(TypeError):
        RustStrategyAdapter(strategy, symbol="BTCUSDT.BINANCE")
    with pytest.raises(TypeError):
        RustStrategyAdapter(strategy, instrument="BTCUSDT.BINANCE")
    with pytest.raises(ValueError, match=r"SYMBOL\.VENUE"):
        RustStrategyAdapter(strategy, instrument_id="BTCUSDT")


def test_perpetual_id_is_shared_with_strategy_context():
    strategy = _AlwaysBuy()
    adapter = RustStrategyAdapter(strategy, instrument_id="BTCUSDT-PERP.BINANCE")
    assert adapter.instrument_id == "BTCUSDT-PERP.BINANCE"
    assert strategy.config.instrument_id == "BTCUSDT-PERP.BINANCE"
    assert strategy._ctx.instrument_id == "BTCUSDT-PERP.BINANCE"


def test_leverage_multiplies_target_once():
    # ratio 0.1 × 10000 / 100 = 10 张；10x → 100 张（乘两次会得到 1000）。
    # Action.target_position 是 pyo3 f32 字段（0.1 会带 1e-7 级误差），故用近似断言。
    assert _decide(1.0) == pytest.approx(10.0, rel=1e-6)
    assert _decide(10.0) == pytest.approx(100.0, rel=1e-6)


def test_default_leverage_keeps_parity():
    assert _decide(1.0) == pytest.approx(10.0, rel=1e-6)


def test_if_passes_ratio_to_rust_single_multiplier_sizing_point():
    strategy = _AlwaysBuy()
    adapter = RustStrategyAdapter(
        strategy,
        initial_cash=10_000.0,
        instrument_id="IF2512.CFFEX",
        future_target_ratio=True,
    )
    bar = {"close": 4000.0, "open": 4000.0, "high": 4000.0, "low": 4000.0, "volume": 1.0}
    decision = adapter.decide(bar)
    # 0.1 是权益比例，不是 0.1 手或已经除过 300 的数量；Rust sink 负责取整。
    assert decision["target_position"] == pytest.approx(0.1, rel=1e-6)


class _EventStrategy(_AlwaysBuy):
    def __init__(self):
        super().__init__()
        self.events = []

    def on_quote(self, event, ctx):
        self.events.append(("quote", event, ctx, ctx.event_time_ns))

    def on_trade(self, event, ctx):
        self.events.append(("trade", event, ctx, ctx.event_time_ns))

    def on_fill(self, fill, ctx):
        self.events.append(("fill", fill, ctx, ctx.event_time_ns))


def test_event_callbacks_update_context_before_dispatch():
    strategy = _EventStrategy()
    adapter = RustStrategyAdapter(strategy, initial_cash=10_000.0, instrument_id="BTCUSDT.BINANCE")
    ctx = {
        "equity": 9_999.5,
        "positions": {"BTCUSDT.BINANCE": 2.0},
        "last_price": {"BTCUSDT.BINANCE": 100.5},
        "books": {"BTCUSDT.BINANCE": {"bids": [{"price": 100.4, "quantity": 3.0}]}},
        "event_time_ns": 123,
    }
    quote = {"instrument_id": "BTCUSDT.BINANCE", "timestamp_ns": 123, "book": ctx["books"]["BTCUSDT.BINANCE"]}
    adapter.on_quote(quote, ctx)
    trade = {"instrument_id": "BTCUSDT.BINANCE", "timestamp_ns": 124, "price": 100.5, "quantity": 0.2}
    adapter.on_trade(trade, {**ctx, "event_time_ns": 124})
    fill = {"instrument_id": "BTCUSDT.BINANCE", "timestamp_ns": 125, "side": "buy", "quantity": 2.0}
    adapter.on_fill(fill, {**ctx, "event_time_ns": 125})

    assert [entry[0] for entry in strategy.events] == ["quote", "trade", "fill"]
    assert strategy.events[1][1]["price"] == 100.5
    # ctx 是长期持有对象，后续事件会继续更新；第四项保存回调进入时的时间快照。
    assert [entry[3] for entry in strategy.events] == [123, 124, 125]
    for _, event, event_ctx, _ in strategy.events:
        assert event["instrument_id"] == "BTCUSDT.BINANCE"
        assert event_ctx is strategy._ctx
        assert event_ctx.account_equity == 9_999.5
        assert event_ctx.positions == {"BTCUSDT.BINANCE": 2.0}
        assert event_ctx.last_price == {"BTCUSDT.BINANCE": 100.5}
        assert event_ctx.books["BTCUSDT.BINANCE"]["bids"][0]["price"] == 100.4
        assert event_ctx.instrument_id == "BTCUSDT.BINANCE"
