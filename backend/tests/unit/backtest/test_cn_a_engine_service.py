"""A 股回测编排测试：执行路径、费用、数据门禁、身份与结果元数据。"""

from contextlib import contextmanager
from math import log, sqrt
from statistics import mean, stdev
from types import SimpleNamespace

import pandas as pd
import pytest

import market.cn_a.data as cn_data_module
from backtest import engine_service
from backtest.backtest_loop import BacktestResult
from backtest.engine_service import EventDrivenBacktestService
from backtest.schemas import BacktestConfig
from market.cn_a.gate import CnDataGateError

CN_ID = "600000.XSHG"
META = {
    "instrument_id": CN_ID,
    "venue": "XSHG",
    "raw_symbol": "600000",
    "currency": "CNY",
    "instrument_class": "equity",
    "spec_version": "cn_a_main_board.v1",
    "source": "akshare_tx",
    "adjust": "raw",
    "corporate_actions": {"status": "none_detected"},
    "limitations": ["测试限制"],
}


def _config(**overrides):
    values = {
        "initial_cash": 100_000.0,
        "capital_mode": "per_symbol",
        "start_time": "2025-12-01",
        "end_time": "2025-12-05",
        "trading_mode": "equity",
        "market": "cn_a",
        "base_currency": "CNY",
        "interval": "1d",
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001,
    }
    values.update(overrides)
    return values


def _df():
    return pd.DataFrame(
        {
            "timestamp": [1764547200000000000 + i * 86_400_000_000_000 for i in range(5)],
            "open": [10.0] * 5,
            "high": [10.2] * 5,
            "low": [9.8] * 5,
            "close": [10.0, 10.1, 10.2, 10.1, 10.3],
            "volume": [1_000_000] * 5,
        }
    )


class _FakeStrategy:
    config = SimpleNamespace(instrument_id=CN_ID, name="fake")

    def on_start(self, ctx=None):
        return None


class _FakeProvider:
    pass


@pytest.fixture
def db_scope(monkeypatch):
    @contextmanager
    def fake_session():
        yield object()

    monkeypatch.setattr("utils.db_session.get_db_session", fake_session)


def _patch_data(monkeypatch, *, df=None, meta=None, actions=None):
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_trading_calendar",
        lambda: ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"],
    )
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_corporate_actions",
        lambda raw: (
            actions if actions is not None else pd.DataFrame(),
            pd.DataFrame(columns=["公告日期", "配股方案", "除权日"]),
        ),
    )
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_share_changes",
        lambda raw, start, end: pd.DataFrame(columns=["公告日期", "变动日期", "变动原因"]),
    )
    monkeypatch.setattr(
        "market.cn_a.data.load_cn_a_backtest_data",
        lambda db, instrument_id, start, end, **kwargs: (df if df is not None else _df(), meta or META),
    )


def _patch_strategy(monkeypatch):
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _FakeStrategy()),
    )


def _rust_result():
    # 用真实结果数据类，避免手工补全 _convert_backtest_result 的 30 个字段。
    return BacktestResult(
        total_pnl=123.45,
        final_nav=100_123.45,
        total_orders=1,
        fills=1,
        orders_accepted=1,
        events_processed=5,
        total_fees=5.0,
        win_rate=100.0,
        nav_peak=100_123.45,
        bar_count=5,
    )


def test_make_kernel_passes_cn_fees(monkeypatch):
    captured = {}

    class FakeKernel:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    import axon_quant

    # worker 在该版本是 axon_quant 顶层导出的原生代理对象，不是可 import 的子模块。
    monkeypatch.setattr(axon_quant.worker, "Kernel", FakeKernel)
    runner = engine_service._make_rust_runner(
        initial_cash=100_000,
        futures=False,
        force_liquidate=False,
        settle="usd_margin",
        contract_size=1.0,
        interval="1d",
        engine_config=_config(),
        equity=True,
        sell_extra_fee_rate=0.00051,
        buy_extra_fee_rate=0.00001,
    )
    assert isinstance(runner, FakeKernel)
    assert captured["equity"] is True
    assert captured["futures"] is False
    assert captured["fee_rate"] == 0.00025
    assert captured["sell_extra_fee_rate"] == 0.00051
    assert captured["buy_extra_fee_rate"] == 0.00001
    assert captured["interval"] == "1d"


def test_legacy_rejected_before_data_access(monkeypatch):
    def fail_fetch():
        raise AssertionError("非法 runner 不应访问外部数据")

    monkeypatch.setattr("market.cn_a.akshare_provider.fetch_cn_trading_calendar", fail_fetch)
    svc = EventDrivenBacktestService(_FakeProvider())
    with pytest.raises(ValueError, match="runner=kernel"):
        svc.run_backtest(
            "fake",
            {},
            [CN_ID],
            ["1d"],
            engine_config=_config(runner="legacy"),
        )


def test_python_runner_rejected_before_data_access(monkeypatch):
    svc = EventDrivenBacktestService(_FakeProvider())
    with pytest.raises(ValueError, match="runner=kernel"):
        svc.run_backtest(
            "fake",
            {},
            [CN_ID],
            ["1d"],
            engine_config=_config(runner="python"),
        )


def test_reversed_date_range_rejected_before_data_access(monkeypatch):
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_trading_calendar",
        lambda: (_ for _ in ()).throw(AssertionError("日期倒置不应访问外部数据")),
    )
    svc = EventDrivenBacktestService(_FakeProvider())
    with pytest.raises(ValueError, match="不能晚于结束日"):
        svc.run_backtest(
            "fake",
            {},
            [CN_ID],
            ["1d"],
            engine_config=_config(start_time="2025-12-05", end_time="2025-12-01"),
        )


def test_non_kline_cannot_bypass_cn_data_gate(monkeypatch):
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_trading_calendar",
        lambda: (_ for _ in ()).throw(AssertionError("非 kline 不应访问 A 股外部数据")),
    )
    svc = EventDrivenBacktestService(_FakeProvider())
    with pytest.raises(ValueError, match="data_type=kline"):
        svc.run_backtest("fake", {}, [CN_ID], ["1d"], engine_config=_config(), data_type="trades")


def test_missing_market_rejected_even_when_schema_bypassed():
    svc = EventDrivenBacktestService(_FakeProvider())
    with pytest.raises(ValueError, match="market=cn_a"):
        svc.run_backtest("fake", {}, [CN_ID], ["1d"], engine_config=_config(market=""))


def test_cn_result_contains_identity_fees_and_data_metadata(monkeypatch, db_scope):
    _patch_data(monkeypatch)
    _patch_strategy(monkeypatch)
    monkeypatch.setattr(EventDrivenBacktestService, "_load_funding", lambda *args: None)
    captured = {}

    def fake_run_single(self, **kwargs):
        captured.update(kwargs)
        return _rust_result()

    monkeypatch.setattr(EventDrivenBacktestService, "_run_rust_single", fake_run_single)
    svc = EventDrivenBacktestService(_FakeProvider())
    result = svc.run_backtest("fake", {}, [CN_ID], ["1d"], engine_config=_config())

    assert captured["equity"] is True
    assert captured["sell_extra_fee_rate"] == pytest.approx(0.00051)
    assert captured["buy_extra_fee_rate"] == pytest.approx(0.00001)
    entry = result[f"{CN_ID}_1d"]
    assert entry["instrument_id"] == CN_ID
    assert entry["currency"] == "CNY"
    assert entry["cn_a_metadata"]["spec_version"] == "cn_a_main_board.v1"
    assert result["fee_model"]["stamp_duty_sides"] == "sell_only"
    assert result["account"]["currency"] == "CNY"
    assert result["portfolio"]["currency"] == "CNY"


def test_time_range_only_populates_cn_gate_dates(monkeypatch, db_scope):
    _patch_data(monkeypatch)
    _patch_strategy(monkeypatch)
    monkeypatch.setattr(EventDrivenBacktestService, "_load_funding", lambda *args: None)
    captured = []
    original = cn_data_module.load_cn_a_backtest_data

    def capture_load(db, instrument_id, start, end, **kwargs):
        captured.append((start, end))
        return original(db, instrument_id, start, end, **kwargs)

    monkeypatch.setattr("market.cn_a.data.load_cn_a_backtest_data", capture_load)
    monkeypatch.setattr(EventDrivenBacktestService, "_run_rust_single", lambda *args, **kwargs: _rust_result())

    svc = EventDrivenBacktestService(_FakeProvider())
    svc.run_backtest(
        "fake",
        {},
        [CN_ID],
        ["1d"],
        engine_config=_config(
            start_time=None,
            end_time=None,
            time_range="2025-12-01 00:00:00-2025-12-05 23:59:59",
        ),
    )
    assert captured == [("2025-12-01", "2025-12-05")]


def test_data_gate_error_propagates(monkeypatch, db_scope):
    _patch_data(monkeypatch)
    monkeypatch.setattr(
        "market.cn_a.data.load_cn_a_backtest_data",
        lambda *args, **kwargs: (_ for _ in ()).throw(CnDataGateError("缺少交易日 2025-12-03")),
    )
    svc = EventDrivenBacktestService(_FakeProvider())
    with pytest.raises(CnDataGateError, match="2025-12-03"):
        svc.run_backtest("fake", {}, [CN_ID], ["1d"], engine_config=_config())


def test_engine_key_for_equity_is_not_crypto_pair():
    assert EventDrivenBacktestService._engine_instrument_key(CN_ID) == "600000/CNY"
    svc = EventDrivenBacktestService(_FakeProvider())
    mapping = svc._engine_to_instrument_map([CN_ID])
    assert mapping["600000/CNY"] == CN_ID
    assert mapping[CN_ID] == CN_ID


def test_cn_daily_sharpe_uses_252_periods():
    nav_curve = [(1, 100.0), (2, 110.0), (3, 115.0), (4, 130.0)]
    returns = [log(110 / 100), log(115 / 110), log(130 / 115)]
    expected = mean(returns) / stdev(returns) * sqrt(252)
    sharpe = engine_service._annualized_sharpe_from_nav(nav_curve, 252.0)
    assert sharpe == pytest.approx(expected, rel=1e-12)
    assert engine_service._annualized_sharpe_from_nav([(1, 100.0), (2, 100.0), (3, 100.0)], 252.0) == 0.0


def test_cn_schema_serializes_fee_fields_into_task_config():
    cfg = BacktestConfig(
        instrument_ids=[CN_ID],
        start_time="2025-12-01",
        end_time="2025-12-05",
        trading_mode="equity",
        market="cn_a",
        base_currency="CNY",
        commission_rate=0.00025,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001,
    )
    payload = cfg.model_dump()
    assert payload["runner"] == "kernel"
    assert payload["commission_rate"] == 0.00025
    assert payload["stamp_duty_rate"] == 0.0005
    assert payload["transfer_fee_rate"] == 0.00001
