"""强平事件 / 穿仓损失从引擎结果透传到详情结果的回归测试。

链路缺口：_map_rust_result 已产出这些字段，但 format_axon_results 只挑选固定
字段重组，导致详情接口拿不到强平记录。这里锁定「格式化层必须透传 + 旧结果兜底」。
"""

import json
from unittest.mock import MagicMock

from backtest.engine_service import EventDrivenBacktestService
from backtest.result_formatter_service import ResultFormatterService
from backtest.service import BacktestService

EVENT_BTC = {
    "timestamp_ns": 1_700_000_000_000_000_000,
    "instrument_id": "BTCUSDT-PERP.BINANCE",
    "margin_mode": "cross",
    "tier_from": 0,
    "tier_to": 0,
    "reduced_qty": 0.5,
    "price": 100.0,
    "fee": 0.05,
    "reason": "partial",
    "price_basis": "close",
}
EVENT_ETH = {
    "timestamp_ns": 1_700_000_060_000_000_000,
    "instrument_id": "ETHUSDT-PERP.BINANCE",
    "margin_mode": "isolated",
    "tier_from": 1,
    "tier_to": 0,
    "reduced_qty": 1.0,
    "price": 200.0,
    "fee": 0.1,
    "reason": "depleted",
    "price_basis": "close",
}
EFFECTIVE_SPEC = {
    "instrument_id": "BTCUSDT-PERP.BINANCE",
    "leverage": 20.0,
    "margin_mode": "cross",
    "bracket_source": "default",
}


def _raw_results(events: list[dict], *, insurance_fund_loss: float = 12.5, **extra) -> dict:
    """与 _convert_backtest_result 同构的最小原始结果。"""
    return {
        "initial_capital": 10_000.0,
        "final_nav": 10_100.0,
        "total_pnl": 100.0,
        "trades": [],
        "equity_curve": [],
        "liquidation_events": events,
        "insurance_fund_loss": insurance_fund_loss,
        "price_basis": "close",
        "margin_applied": True,
        "margin_specs_effective": [EFFECTIVE_SPEC],
        "liquidation_count": len(events),
        "shortfall_count": 2,
        "orders_accepted": 8,
        "orders_rejected": 2,
        "orders_rejected_by_reason": {"insufficient_margin": 1, "insufficient_depth": 1},
        "orders_cancelled": 1,
        **extra,
    }


def test_format_axon_results_passes_order_counters():
    """拒单/撤单计数必须进入品种条目（A-R1-1）：保证金守门拒绝要可观测。"""
    formatted = ResultFormatterService.format_axon_results(
        results=_raw_results([EVENT_BTC]),
        instrument_id="BTCUSDT-PERP.BINANCE",
        timeframe="1h",
        strategy_name="dual_ma",
    )

    entry = formatted["BTCUSDT-PERP.BINANCE_1h"]
    assert entry["orders_accepted"] == 8
    assert entry["orders_rejected"] == 2
    assert entry["orders_rejected_by_reason"] == {
        "insufficient_margin": 1,
        "insufficient_depth": 1,
    }
    assert entry["orders_cancelled"] == 1


def test_format_axon_results_order_counters_default_for_legacy_results():
    """旧结果没有订单计数键：兜底 0 且不抛异常。"""
    formatted = ResultFormatterService.format_axon_results(
        results={"initial_capital": 10_000.0, "final_nav": 10_000.0, "trades": [], "equity_curve": []},
        instrument_id="BTCUSDT-PERP.BINANCE",
        timeframe="1h",
        strategy_name="dual_ma",
    )

    entry = formatted["BTCUSDT-PERP.BINANCE_1h"]
    assert entry["orders_accepted"] == 0
    assert entry["orders_rejected"] == 0
    assert entry["orders_rejected_by_reason"] == {}
    assert entry["orders_cancelled"] == 0


def test_format_axon_results_passes_liquidation_fields():
    """单品种格式化：品种条目 / account / portfolio 都带保证金字段。"""
    formatted = ResultFormatterService.format_axon_results(
        results=_raw_results([EVENT_BTC]),
        instrument_id="BTCUSDT-PERP.BINANCE",
        timeframe="1h",
        strategy_name="dual_ma",
    )

    entry = formatted["BTCUSDT-PERP.BINANCE_1h"]
    assert entry["liquidation_events"] == [EVENT_BTC]
    assert entry["insurance_fund_loss"] == 12.5
    assert entry["price_basis"] == "close"
    assert entry["margin_applied"] is True
    assert entry["margin_specs_effective"] == [EFFECTIVE_SPEC]
    assert entry["liquidation_count"] == 1
    assert entry["shortfall_count"] == 2

    for section in ("account", "portfolio"):
        assert formatted[section]["liquidation_events"] == [EVENT_BTC]
        assert formatted[section]["insurance_fund_loss"] == 12.5
        assert formatted[section]["price_basis"] == "close"
        assert formatted[section]["margin_applied"] is True
        assert formatted[section]["margin_specs_effective"] == [EFFECTIVE_SPEC]
        assert formatted[section]["liquidation_count"] == 1
        assert formatted[section]["shortfall_count"] == 2

    # 结果 JSON 要落盘，时间戳必须是 int 且整体可序列化
    dumped = json.loads(json.dumps(formatted))
    assert dumped["BTCUSDT-PERP.BINANCE_1h"]["liquidation_events"][0]["timestamp_ns"] == EVENT_BTC["timestamp_ns"]


def test_format_axon_results_defaults_for_legacy_results():
    """旧结果没有这些字段：兜底 [] / 0.0 / "close" / False / 0，且不抛异常。"""
    formatted = ResultFormatterService.format_axon_results(
        results={"initial_capital": 10_000.0, "final_nav": 10_000.0, "trades": [], "equity_curve": []},
        instrument_id="BTCUSDT-PERP.BINANCE",
        timeframe="1h",
        strategy_name="dual_ma",
    )

    entry = formatted["BTCUSDT-PERP.BINANCE_1h"]
    assert entry["liquidation_events"] == []
    assert entry["insurance_fund_loss"] == 0.0
    assert entry["price_basis"] == "close"
    assert entry["margin_applied"] is False
    assert entry["margin_specs_effective"] == []
    assert entry["liquidation_count"] == 0
    assert entry["shortfall_count"] == 0
    assert formatted["portfolio"]["liquidation_events"] == []
    json.dumps(formatted)


def _shared_per_symbol(events: list[dict]) -> dict[str, dict]:
    """共享账户：每个品种条目都复制了全账户结果（事件是全量）。"""
    return {
        instrument_id: {
            **_raw_results(events),
            "instrument_id": instrument_id,
            "fills": 0,
            "max_drawdown_pct": 0.0,
            "sharpe_ratio": 0.0,
        }
        for instrument_id in ("BTCUSDT-PERP.BINANCE", "ETHUSDT-PERP.BINANCE")
    }


def test_format_results_filters_events_per_symbol_in_shared_mode():
    """共享资金池：品种条目只含本品种事件，组合/账户视图保留全量。"""
    svc = EventDrivenBacktestService(data_provider=MagicMock())
    events = [EVENT_BTC, EVENT_ETH]

    formatted = svc._format_results(
        results={
            **_raw_results(
                events,
                final_nav=10_200.0,
                total_pnl=200.0,
                orders_rejected_by_reason={"insufficient_margin": 1, "insufficient_depth": 1},
            ),
            "equity_curve": [],
        },
        instrument_ids=["BTCUSDT-PERP.BINANCE", "ETHUSDT-PERP.BINANCE"],
        timeframe="1h",
        strategy_name="dual_ma",
        per_instrument_results=_shared_per_symbol(events),
        capital_mode="shared",
    )

    assert formatted["results_by_instrument"]["BTCUSDT-PERP.BINANCE"]["liquidation_events"] == [EVENT_BTC]
    assert formatted["results_by_instrument"]["ETHUSDT-PERP.BINANCE"]["liquidation_events"] == [EVENT_ETH]
    # 品种条目的强平计数按过滤后的本品种事件重算，不是账户总数
    assert formatted["results_by_instrument"]["BTCUSDT-PERP.BINANCE"]["liquidation_count"] == 1
    assert formatted["results_by_instrument"]["ETHUSDT-PERP.BINANCE"]["liquidation_count"] == 1
    assert formatted["portfolio"]["liquidation_events"] == events
    assert formatted["portfolio"]["insurance_fund_loss"] == 12.5
    assert formatted["portfolio"]["price_basis"] == "close"
    assert formatted["portfolio"]["margin_applied"] is True
    assert formatted["portfolio"]["margin_specs_effective"] == [EFFECTIVE_SPEC]
    assert formatted["portfolio"]["liquidation_count"] == 2
    assert formatted["portfolio"]["shortfall_count"] == 2
    # 共享账户的每个品种条目复制同一份账户级订单计数，组合不能按品种累加。
    view = BacktestService.build_portfolio_view(formatted)
    assert view["orders_rejected_by_reason"] == {
        "insufficient_depth": 1,
        "insufficient_margin": 1,
    }
    assert formatted["account"]["liquidation_events"] == events


def test_format_results_collects_events_for_independent_pools():
    """独立资金池：聚合 dict 不含列表字段，组合视图需从各品种结果拼接全量事件。"""
    svc = EventDrivenBacktestService(data_provider=MagicMock())
    per_symbol = {
        "BTCUSDT-PERP.BINANCE": {
            **_raw_results([EVENT_BTC], insurance_fund_loss=1.0),
            "initial_capital": 10_000.0,
            "final_nav": 10_050.0,
            "total_pnl": 50.0,
        },
        "ETHUSDT-PERP.BINANCE": {
            **_raw_results([EVENT_ETH], insurance_fund_loss=2.0),
            "initial_capital": 10_000.0,
            "final_nav": 10_050.0,
            "total_pnl": 50.0,
        },
    }

    formatted = svc._format_results(
        # 独立模式聚合结果只有标量，没有 liquidation_events
        results={"total_pnl": 100.0, "fills": 0, "equity_curve": []},
        instrument_ids=["BTCUSDT-PERP.BINANCE", "ETHUSDT-PERP.BINANCE"],
        timeframe="1h",
        strategy_name="dual_ma",
        per_instrument_results=per_symbol,
        capital_mode="per_symbol",
    )

    assert formatted["results_by_instrument"]["BTCUSDT-PERP.BINANCE"]["liquidation_events"] == [EVENT_BTC]
    assert formatted["results_by_instrument"]["ETHUSDT-PERP.BINANCE"]["liquidation_events"] == [EVENT_ETH]
    assert formatted["portfolio"]["liquidation_events"] == [EVENT_BTC, EVENT_ETH]
    # 各独立资金池的穿仓损失相加即组合总损失
    assert formatted["portfolio"]["insurance_fund_loss"] == 3.0


def test_portfolio_view_sums_rejection_reasons_across_instruments():
    """全部合约视图按原因求和；具体合约仍读各自条目，不串号。"""
    svc = EventDrivenBacktestService(data_provider=MagicMock())
    btc_id = "BTCUSDT-PERP.BINANCE"
    eth_id = "ETHUSDT-PERP.BINANCE"
    per_symbol = {
        btc_id: {
            **_raw_results([], orders_rejected_by_reason={"insufficient_margin": 1}),
            "fills": 0,
            "max_drawdown_pct": 0.0,
            "sharpe_ratio": 0.0,
        },
        eth_id: {
            **_raw_results([], orders_rejected_by_reason={"insufficient_margin": 2, "invalid_quantity": 1}),
            "fills": 0,
            "max_drawdown_pct": 0.0,
            "sharpe_ratio": 0.0,
        },
    }
    formatted = svc._format_results(
        results={"total_pnl": 0.0, "fills": 0, "equity_curve": []},
        instrument_ids=list(per_symbol),
        timeframe="1d",
        strategy_name="dual_ma",
        per_instrument_results=per_symbol,
        capital_mode="per_symbol",
    )

    assert formatted["results_by_instrument"][btc_id]["orders_rejected_by_reason"] == {"insufficient_margin": 1}
    view = BacktestService.build_portfolio_view(formatted)
    assert view["orders_rejected_by_reason"] == {
        "insufficient_margin": 3,
        "invalid_quantity": 1,
    }


def test_format_results_legacy_input_uses_defaults():
    """旧多品种结果：没有保证金字段时组合/品种视图均为空值兜底。"""
    svc = EventDrivenBacktestService(data_provider=MagicMock())
    formatted = svc._format_results(
        results={"total_pnl": 0.0, "fills": 0, "equity_curve": []},
        instrument_ids=["BTCUSDT-PERP.BINANCE"],
        timeframe="1h",
        strategy_name="dual_ma",
        per_instrument_results={"BTCUSDT-PERP.BINANCE": {"total_pnl": 0.0, "fills": 0}},
        capital_mode="per_symbol",
    )

    assert formatted["results_by_instrument"]["BTCUSDT-PERP.BINANCE"]["liquidation_events"] == []
    assert formatted["portfolio"]["liquidation_events"] == []
    assert formatted["portfolio"]["insurance_fund_loss"] == 0.0
    assert formatted["portfolio"]["price_basis"] == "close"
    assert formatted["portfolio"]["margin_applied"] is False
    assert formatted["portfolio"]["margin_specs_effective"] == []
    assert formatted["portfolio"]["liquidation_count"] == 0
    assert formatted["portfolio"]["shortfall_count"] == 0
