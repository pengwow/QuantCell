"""CFFEX IF 真实内核闭环：动态权益比例 → 整数手 → 日结 → 到期交割。"""

from __future__ import annotations

from contextlib import contextmanager

import pandas as pd
import pytest

from axon_bridge import Action
from backtest.engine_service import EventDrivenBacktestService
from strategy.base import BaseStrategy, StrategyConfig

INSTRUMENT_ID = "IF2512.CFFEX"
ACCOUNT = {
    "margin_rate": 0.1,
    "maintenance_margin_rate": 0.1,
    "open_fee_rate": 0.0,
    "close_fee_rate": 0.0,
    "close_today_fee_rate": 0.0,
    "delivery_fee_rate": 0.0,
}
SPEC = {
    "symbol": "IF2512",
    "currency": "CNY",
    "multiplier": 300.0,
    "lot_size": 1.0,
    "price_tick": 0.2,
    "last_trade_date": "2025-12-19",
}


class _BuyOnceHold(BaseStrategy):
    def __init__(self, instrument_id=INSTRUMENT_ID, target_position=1.0):
        super().__init__(StrategyConfig(name="if_probe", instrument_id=instrument_id, params={}))
        self.calls = 0
        self.target_position = target_position

    def on_bar(self, bar, ctx):
        self.calls += 1
        if self.calls == 1:
            # 默认 1.0：120 万 / (4000 × 300) 向下取整为 1 手。
            return Action("buy", 1.0, self.target_position, "if_probe", 0)
        return Action("hold", 0.0, 0.0, "if_probe", 0)


def _two_bars() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": pd.to_datetime(["2025-12-18", "2025-12-19"]),
            "open": [4000.0, 4010.0],
            "high": [4000.0, 4020.0],
            "low": [4000.0, 4010.0],
            "close": [4000.0, 4020.0],
            "volume": [10.0, 10.0],
            "settle": [4010.0, 4020.0],
        }
    )


def test_kernel_single_runs_if_lots_settlement_and_delivery():
    service = EventDrivenBacktestService(data_provider=None)

    result = service._run_rust_single(
        _BuyOnceHold(),
        _two_bars(),
        INSTRUMENT_ID,
        1_200_000.0,
        interval="1d",
        future_spec=SPEC,
        futures_account=ACCOUNT,
    )

    fills = result.fills_detail
    assert [fill["quantity"] for fill in fills] == [1.0, 1.0]
    assert fills[-1]["instrument_id"] == INSTRUMENT_ID
    assert fills[-1]["price"] == 4020.0

    report = result.futures
    assert report is not None
    assert [event["trade_date"] for event in report["settlements"]] == ["2025-12-18", "2025-12-19"]
    assert len(report["risk_events"]) == 1
    delivery = report["risk_events"][0]
    assert delivery["event_type"] == "delivery"
    assert delivery["price"] == 4020.0
    assert delivery["quantity"] == 1.0
    assert delivery["position_after"] == 0.0

    account = report["accounts"][0]
    assert account["instrument_id"] == INSTRUMENT_ID
    assert account["multiplier"] == 300.0
    assert account["delivered"] is True
    assert account["position"] == 0.0
    assert account["daily_settlement_pnl"] > 5_999.0


def test_kernel_rejection_reasons_reach_python_result():
    """真实 PyKernel 的保证金守门分类必须进入 Python BacktestResult。"""
    service = EventDrivenBacktestService(data_provider=None)

    result = service._run_rust_single(
        _BuyOnceHold(target_position=11.0),
        _two_bars().iloc[:1].copy(),
        INSTRUMENT_ID,
        120_000.0,
        interval="1d",
        future_spec=SPEC,
        futures_account=ACCOUNT,
    )

    assert result.orders_rejected == 1
    assert result.orders_rejected_by_reason == {"insufficient_margin": 1}
    assert result.fills == 0


def test_ic_uses_200_multiplier_for_sizing_and_settlement():
    """IC 与 IF 共用 profile，但动态手数/盈亏必须使用自己的 200 乘数。"""
    service = EventDrivenBacktestService(data_provider=None)
    ic_id = "IC2512.CFFEX"
    ic_spec = {**SPEC, "symbol": "IC2512", "multiplier": 200.0}

    result = service._run_rust_single(
        _BuyOnceHold(ic_id),
        _two_bars(),
        ic_id,
        1_200_000.0,
        interval="1d",
        future_spec=ic_spec,
        futures_account=ACCOUNT,
    )

    account = result.futures["accounts"][0]
    assert account["instrument_id"] == ic_id
    assert account["multiplier"] == 200.0
    assert [fill["quantity"] for fill in result.fills_detail] == [1.0, 1.0]
    # 4000→4020、1 手、200/点：扣除费用前结算毛利 4000，不能按 300 算成 6000。
    assert 3_999.0 < account["settlement_pnl"] < 4_001.0


def test_full_orchestration_keeps_official_spec_settle_and_report(monkeypatch):
    service = EventDrivenBacktestService(data_provider=None)
    metadata = {
        "instrument_id": INSTRUMENT_ID,
        "raw_symbol": "IF2512",
        "currency": "CNY",
        "multiplier": 300,
        "lot_size": 1,
        "price_tick": 0.2,
        "last_trade_date": "2025-12-19",
        "listed_at": "2025-04-21",
        "requested_start": "2025-12-18",
        "effective_start": "2025-12-18",
        "effective_end": "2025-12-19",
    }
    loaded = {
        INSTRUMENT_ID: {
            "data": _two_bars(),
            "instrument_id": INSTRUMENT_ID,
            "raw_symbol": "IF2512",
            "market_metadata": metadata,
        }
    }

    @contextmanager
    def fake_db():
        yield object()

    monkeypatch.setattr("utils.db_session.get_db_session", fake_db)
    monkeypatch.setattr(
        "market.cffex_if.data.load_cffex_if_backtest_batch",
        lambda db, ids, start, end: (loaded, {INSTRUMENT_ID: metadata}),
    )
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _BuyOnceHold()),
    )

    results = service.run_backtest(
        strategy_name="if_probe",
        strategy_params={},
        instrument_ids=[INSTRUMENT_ID],
        timeframes=["1d"],
        data_type="kline",
        engine_config={
            "asset_class": "futures",
            "venue": "CFFEX",
            "interval": "1d",
            "runner": "kernel",
            "capital_mode": "per_symbol",
            "initial_cash": 1_200_000.0,
            "start_time": "2025-12-18",
            "end_time": "2025-12-19",
            "leverage": 1,
            "futures_account": ACCOUNT,
        },
    )

    entry = results[f"{INSTRUMENT_ID}_1d"]
    assert entry["futures"]["accounts"][0]["delivered"] is True
    assert entry["market_metadata"]["last_trade_date"] == "2025-12-19"
    assert results["fee_model"]["multiplier"] == 300
    assert results["fee_model"]["close_today_allocation"] == "fifo_by_open_trade_date"
    assert results["market_metadata"]["effective_end"] == "2025-12-19"
    assert len(entry["futures"]["risk_events"]) == 1


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"futures_account": None}, "缺少 futures_account"),
        ({"leverage": 2}, "杠杆固定为 1"),
        ({"margin_specs": [{"instrument_id": INSTRUMENT_ID, "leverage": 2}]}, "margin_specs"),
        ({"futures_account": {**ACCOUNT, "margin_rate": 0}}, "greater than 0"),
        ({"base_currency": "USDT"}, "base_currency=USDT.*CNY"),
        ({"currency": "USDT"}, "currency=USDT.*CNY"),
        ({"instrument_class": "swap"}, "instrument_class=swap.*futures"),
        ({"market": "um"}, "market=um 不适用于 CFFEX 股指期货"),
    ],
)
def test_direct_service_if_invariants_do_not_depend_on_pydantic(overrides, message):
    service = EventDrivenBacktestService(data_provider=None)
    config = {
        "asset_class": "futures",
        "venue": "CFFEX",
        "interval": "1d",
        "runner": "kernel",
        "capital_mode": "per_symbol",
        "initial_cash": 1_200_000.0,
        "start_time": "2025-12-18",
        "end_time": "2025-12-19",
        "leverage": 1,
        "futures_account": ACCOUNT,
        **overrides,
    }
    with pytest.raises(ValueError, match=message):
        service.run_backtest(
            strategy_name="if_probe",
            strategy_params={},
            instrument_ids=[INSTRUMENT_ID],
            timeframes=["1d"],
            data_type="kline",
            engine_config=config,
        )


RB_INSTRUMENT_ID = "RB2705.SHFE"
RB_SPEC = {
    "symbol": "RB2705",
    "currency": "CNY",
    "multiplier": 10.0,
    "lot_size": 1.0,
    "price_tick": 1.0,
    "last_trade_date": "2027-05-14",
}


def test_commodity_futures_full_orchestration_uses_directory_multiplier(monkeypatch):
    """商品期货走同一条 kernel 主回路：乘数来自目录 metadata，费用来自 futures_account。"""
    service = EventDrivenBacktestService(data_provider=None)
    metadata = {
        "instrument_id": RB_INSTRUMENT_ID,
        "raw_symbol": "RB2705",
        "currency": "CNY",
        "multiplier": 10,
        "lot_size": 1,
        "price_tick": 1.0,
        "last_trade_date": "2027-05-14",
        "listed_at": "2026-05-15",
        "requested_start": "2025-12-18",
        "effective_start": "2025-12-18",
        "effective_end": "2025-12-19",
    }
    loaded = {
        RB_INSTRUMENT_ID: {
            "data": _two_bars(),
            "instrument_id": RB_INSTRUMENT_ID,
            "raw_symbol": "RB2705",
            "market_metadata": metadata,
        }
    }

    @contextmanager
    def fake_db():
        yield object()

    monkeypatch.setattr("utils.db_session.get_db_session", fake_db)
    monkeypatch.setattr(
        "market.cn_futures.service.load_cn_futures_backtest_batch",
        lambda db, ids, start, end: (loaded, {RB_INSTRUMENT_ID: metadata}),
    )
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _BuyOnceHold(RB_INSTRUMENT_ID)),
    )

    results = service.run_backtest(
        strategy_name="rb_probe",
        strategy_params={},
        instrument_ids=[RB_INSTRUMENT_ID],
        timeframes=["1d"],
        data_type="kline",
        engine_config={
            "asset_class": "futures",
            "venue": "SHFE",
            "interval": "1d",
            "runner": "kernel",
            "capital_mode": "per_symbol",
            "initial_cash": 1_200_000.0,
            "start_time": "2025-12-18",
            "end_time": "2025-12-19",
            "leverage": 1,
            "futures_account": ACCOUNT,
        },
    )

    entry = results[f"{RB_INSTRUMENT_ID}_1d"]
    assert entry["market_metadata"]["last_trade_date"] == "2027-05-14"
    assert results["account"]["currency"] == "CNY"
    assert results["fee_model"]["multiplier"] == 10
    assert entry["futures"]["accounts"][0]["multiplier"] == 10.0
