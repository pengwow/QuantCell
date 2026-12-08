"""美股回测黄金用例：USD/lot=1/T+0 透传、qfq 披露、fee_model USD、真实内核回合成交。

镜像 test_cn_a_engine_service.py 的 fixture/monkeypatch 结构，但跑真实 Rust 内核
（不 mock Kernel），用 spy 捕获内核 equity 规格与原始 BacktestResult 做断言。

内核机制说明（与 cn_a 真实内核 e2e 一致）：统一内核按合成盘口价（mid±half_spread）
撮合、逐 bar 自动 rebalance，目标在下一 bar 落地，且每 bar 流动性有限。因此「按收盘价
精确 PnL=100」不可复现——cn_a 真实内核测试同样只断言成交机制而非精确 PnL。本用例断言
美股 equity 路径真实成交、回合可平仓、T+0 接线正确。
"""

from contextlib import contextmanager
from types import SimpleNamespace

import axon_quant
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backtest.engine_service import EventDrivenBacktestService
from collector.db.database import Base, _import_all_models
from collector.db.models import MarketDataDataset
from market.base import register_equity_spec
from market.us import parquet_store
from market.us.calendar import us_date_to_utc_ns
from market.us.share import us_share_spec

US_ID = "AAPL.XNAS"
DAYS = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
CLOSES = [10.0, 10.5, 11.0, 11.5, 12.0]


@pytest.fixture
def db_session():
    _import_all_models()
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(autouse=True)
def isolated_us_parquet(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


def _seed(db, days, closes):
    register_equity_spec(db, us_share_spec(US_ID))
    ts = [us_date_to_utc_ns(d) for d in days]
    df = pd.DataFrame(
        [
            {
                "timestamp": t,
                "open": c,
                "high": c * 1.02,
                "low": c * 0.98,
                "close": c,
                "volume": 1_000_000.0,
                "source": "akshare_sina_us",
            }
            for t, c in zip(ts, closes, strict=True)
        ]
    )
    parquet_store.save_bars(US_ID, df)
    db.add(
        MarketDataDataset(
            instrument_id=US_ID,
            venue="XNAS",
            raw_symbol="AAPL",
            source="akshare_sina_us",
            data_type="kline",
            interval="1d",
            adjust="qfq",
            start_ts=ts[0],
            end_ts=ts[-1],
            provider_version="akshare_sina_us",
        )
    )
    db.commit()


class _BuySell:
    """bar1 满仓买入（target=1.0），bar2 清仓（target=0.0），其余 hold。

    内核目标在下一 bar 落地，5 根 bar 足以让买入与卖出都成交并平仓。
    """

    def __init__(self):
        self.n = 0
        self.config = SimpleNamespace(name="buy-sell", instrument_id=US_ID)

    def on_start(self, ctx=None):
        return None

    def on_bar(self, bar, ctx=None):
        from strategy.core import Action, ActionType

        self.n += 1
        if self.n == 1:
            return Action(ActionType.Buy, 1.0, 1.0, "buy-sell", 0)
        if self.n == 2:
            return Action(ActionType.Sell, 1.0, 0.0, "buy-sell", 0)
        return Action(ActionType.Hold, 0.0, 0.0, "buy-sell", 0)


class _FakeProvider:
    pass


def _run(monkeypatch, db_session, *, days=DAYS, closes=CLOSES, engine_overrides=None):
    """跑一次真实内核单标的回测，返回 (格式化结果, 原始 BacktestResult, 内核 kwargs)。"""
    _seed(db_session, days, closes)

    @contextmanager
    def fake_session():
        yield db_session

    monkeypatch.setattr("utils.db_session.get_db_session", fake_session)
    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: _BuySell()),
    )
    monkeypatch.setattr(EventDrivenBacktestService, "_load_funding", lambda *args: None)

    # spy 内核构造：捕获 equity 规格透传，仍返回真实 Kernel 执行。
    kernel_kwargs: dict = {}
    real_kernel = axon_quant.worker.Kernel

    def kernel_spy(**kwargs):
        kernel_kwargs.update(kwargs)
        return real_kernel(**kwargs)

    monkeypatch.setattr(axon_quant.worker, "Kernel", kernel_spy)

    # spy 单标的执行：捕获原始 BacktestResult（total_pnl/fills/orders_rejected）。
    raw: dict = {}
    orig_single = EventDrivenBacktestService._run_rust_single

    def single_spy(self, **kwargs):
        res = orig_single(self, **kwargs)
        raw["result"] = res
        return res

    monkeypatch.setattr(EventDrivenBacktestService, "_run_rust_single", single_spy)

    cfg = {
        "initial_cash": 100_000.0,
        "capital_mode": "per_symbol",
        "start_time": days[0],
        "end_time": days[-1],
        "asset_class": "stock",
        "venue": "XNAS",
        "interval": "1d",
        "commission_rate": 0.0,
        "regulatory_fee_rate": 0.0,
    }
    cfg.update(engine_overrides or {})
    svc = EventDrivenBacktestService(_FakeProvider())
    formatted = svc.run_backtest("buy-sell", {}, [US_ID], ["1d"], engine_config=cfg)
    return formatted, raw["result"], kernel_kwargs


def test_us_metadata_and_currency(monkeypatch, db_session):
    formatted, _raw, kw = _run(monkeypatch, db_session)
    entry = formatted[f"{US_ID}_1d"]
    assert entry["market_metadata"]["spec_version"] == "us_equity.v1"
    assert entry["market_metadata"]["adjust"] == "qfq"
    assert entry["market_metadata"]["currency"] == "USD"
    assert entry["market_metadata"]["t_plus_one"] is False
    assert any("前复权" in s for s in entry["market_metadata"]["limitations"])
    assert formatted["fee_model"]["currency"] == "USD"
    assert formatted["fee_model"]["regulatory_fee_sides"] == "sell_only"
    # 单标的结果币种落在品种条目/账户/组合（与 cn_a 一致，无顶层 currency）。
    assert entry["currency"] == "USD"
    assert formatted["account"]["currency"] == "USD"
    assert formatted["portfolio"]["currency"] == "USD"
    # equity 规格经 US_PROFILE 透传到内核。
    assert kw["equity_currency"] == "USD"
    assert kw["equity_lot_size"] == 1.0
    assert kw["equity_t_plus_one"] is False


def test_us_golden_pnl_t0(monkeypatch, db_session):
    # 上涨行情买入→卖出回合：真实内核成交、零拒绝、盈利、末态平仓。
    # 内核按合成盘口价撮合（含 spread），精确 close-to-close PnL=100 不可复现，
    # 故断言回合机制与盈利方向（与 cn_a 真实内核 e2e 同口径）。
    formatted, raw, _kw = _run(monkeypatch, db_session)
    assert raw.fills >= 2  # 买入与卖出均成交
    assert raw.orders_rejected == 0
    assert raw.total_pnl > 0  # 低买高卖回合盈利
    assert raw.final_nav > 100_000.0
    assert formatted[f"{US_ID}_1d"]["positions"] == []  # 回合结束已平仓


def test_us_same_day_sell_not_blocked(monkeypatch, db_session):
    # T+0 接线：内核收到 equity_t_plus_one=False，卖出成交且零拒绝。
    # 注：日线 target 策略每 bar 一个目标、目标下一 bar 落地，无法在单 bar 内表达
    # 「当日买当日卖」；T+0 当日可卖语义由 axon Rust 单测
    # test_equity_t_plus_one_blocks_same_day_sell_then_releases_next_bar 守护，
    # 此处验证美股 profile 把 T+0 正确接线且卖出不被拒。
    _formatted, raw, kw = _run(monkeypatch, db_session)
    assert kw["equity_t_plus_one"] is False
    assert raw.fills >= 2
    assert raw.orders_rejected == 0
    assert any(f.get("taker_side") == "Sell" for f in raw.fills_detail)  # 卖出真实成交
