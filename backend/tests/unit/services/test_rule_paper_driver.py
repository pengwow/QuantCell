"""规则/LLM 策略 paper 装配冒烟测试（统一内核接入）。

真实 PaperDriver + RustStrategyAdapter 全链路：mock 收市 K 线经
`_paper_pump_round` 同步驱动，BaseStrategy 的 buy 决策应产生真实成交
（positions 出现品种、权益偏离初始资金），并验证装配期参数校验。
"""

import json

import pytest
from axon_quant import Action, ActionType

from strategy.base import BaseStrategy, StrategyConfig
from worker.strategy_manager import StrategyManager

INITIAL_CASH = 100_000.0

# 两根已收市的 1h K 线行（binance 原始格式，openTime 远早于 now → 必然已收市）
_CLOSED_KLINES = [
    ["1700000000000", "50000.0", "50100.0", "49900.0", "50050.0", "10.0"],
    ["1700003600000", "50050.0", "50300.0", "50000.0", "50200.0", "12.0"],
]


class _BuyOnceStrategy(BaseStrategy):
    """最小规则策略：首根 bar 建目标 10% 组合的多头，之后 hold。"""

    def __init__(self):
        super().__init__(StrategyConfig(name="buy_once_smoke", instrument_id="BTCUSDT-PERP.BINANCE"))
        self._bars = 0

    def on_bar(self, bar, ctx=None):
        self._bars += 1
        if self._bars == 1:
            return Action(ActionType.Buy, 0.8, 0.1, "buy_once_smoke", 0)
        return Action(ActionType.Hold, 0.0, 0.0, "buy_once_smoke", 0)


def test_spot_paper_driver_is_rejected_because_paper_feed_is_futures(monkeypatch):
    """不能把 fapi 永续行情喂给 spot 账务；历史 spot 配置由迁移器转 perp。"""
    monkeypatch.setattr("worker.risk_config._load_risk_control_row", lambda worker_id, strict=False: None)
    strategy = _BuyOnceStrategy()
    strategy.config = StrategyConfig(name="spot_smoke", instrument_id="BTCUSDT.BINANCE")
    with pytest.raises(ValueError, match="仅支持 USDT-M 永续"):
        StrategyManager()._assemble_rule_paper_driver(
            1,
            {"BTCUSDT.BINANCE": strategy},
            {"initial_capital": INITIAL_CASH},
            "1h",
            ["BTCUSDT.BINANCE"],
        )


def test_rule_paper_driver_assembly_and_fill(monkeypatch):
    """装配期校验 → 真实引擎驱动两根已收市 K 线 → buy 决策产生成交。"""
    mgr = StrategyManager(max_workers=1)

    # 测试封闭化：_load_risk_control_row 查的是共享开发库，若本机恰好有
    # worker_id=1 的 enabled=True 行（历史手工测试遗留），三态语义会装配
    # 引擎默认档 → risk_enabled=True，与「未配置 → 不装配」的被测分支冲突。
    # 本测试要锁的是 params.risk 直通分支（无表行 → None），固定掉 DB 开关。
    monkeypatch.setattr("worker.risk_config._load_risk_control_row", lambda worker_id, strict=False: None)

    # 周期白名单：装配期直接拒绝
    with pytest.raises(ValueError, match="不支持时间周期"):
        mgr._assemble_rule_paper_driver(
            1, {"BTCUSDT-PERP.BINANCE": _BuyOnceStrategy()}, {}, "2h", ["BTCUSDT-PERP.BINANCE"]
        )

    driver, risk_enabled = mgr._assemble_rule_paper_driver(
        1,
        {"BTCUSDT-PERP.BINANCE": _BuyOnceStrategy()},
        {"initial_capital": INITIAL_CASH},
        "1h",
        ["BTCUSDT-PERP.BINANCE"],
    )
    # 未配置 params.risk → 不装配风控（opt-in），泵轮不启用当日盈亏回灌
    assert risk_enabled is False
    monkeypatch.setattr(StrategyManager, "_paper_fetch_klines", lambda self, *args, **kwargs: _CLOSED_KLINES)
    try:
        driver.start()
        seen: dict[str, int] = {}
        mgr._paper_pump_round(1, driver, ["BTCUSDT"], ["BTCUSDT-PERP.BINANCE"], "1h", seen, limit=2)

        snap = driver.snapshot()
        # 账务快照必须使用完整 instrument_id，不能退回 BASE/QUOTE。
        assert set(snap["positions"]) == {"BTCUSDT-PERP.BINANCE"}, snap["positions"]
        assert snap["positions"]["BTCUSDT-PERP.BINANCE"] > 0
        fills = driver.fills_since(0)
        assert fills and all(fill["instrument_id"] == "BTCUSDT-PERP.BINANCE" for fill in fills)
        # 成交（手续费 + 浮盈亏）必须让权益偏离初始资金；空账本则原样返回 100000
        assert abs(snap["equity"] - INITIAL_CASH) > 1.0, snap["equity"]
        # 重叠窗口重拉不重复喂：去重后持仓不变（幂等）
        mgr._paper_pump_round(1, driver, ["BTCUSDT"], ["BTCUSDT-PERP.BINANCE"], "1h", seen, limit=2)
        snap2 = driver.snapshot()
        assert snap2["positions"] == snap["positions"]
    finally:
        driver.shutdown()
        mgr.shutdown()


class _EventBuyStrategy(_BuyOnceStrategy):
    def __init__(self):
        super().__init__()
        self.quotes = []
        self.fills = []

    def on_quote(self, quote, ctx=None):
        self.quotes.append((quote, ctx))

    def on_fill(self, fill, ctx=None):
        self.fills.append((fill, ctx))


def test_paper_event_callbacks_quote_and_fill(monkeypatch, tmp_path):
    """真实 Rust 回放 + 适配器：quote/fill 与 ctx 持仓在同一条链路可见。"""
    book = tmp_path / "btc.jsonl"
    book.write_text(
        "".join(
            json.dumps(
                {
                    "version": 1,
                    "instrument": "BTC/USDT",
                    "ts_ns": 1_700_000_000_000_000_000 + index,
                    "sequence": index + 1,
                    "bids": [[49_999.0, 1.5]],
                    "asks": [[50_001.0, 2.5]],
                }
            )
            + "\n"
            for index in range(2)
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("worker.risk_config._load_risk_control_row", lambda worker_id, strict=False: None)
    monkeypatch.setattr("worker.strategy_manager.get_book_data_dir", lambda: tmp_path)
    strategy = _EventBuyStrategy()
    mgr = StrategyManager(max_workers=1)
    driver, _ = mgr._assemble_rule_paper_driver(
        1,
        {"BTCUSDT-PERP.BINANCE": strategy},
        {
            "initial_capital": INITIAL_CASH,
            "enable_event_callbacks": True,
            "book_replay_path": "btc.jsonl",
            "book_replay_rows_per_tick": 1,
        },
        "1h",
        ["BTCUSDT-PERP.BINANCE"],
    )
    monkeypatch.setattr(StrategyManager, "_paper_fetch_klines", lambda self, *args, **kwargs: _CLOSED_KLINES)
    try:
        driver.start()
        seen: dict[str, int] = {}
        mgr._paper_pump_round(1, driver, ["BTCUSDT"], ["BTCUSDT-PERP.BINANCE"], "1h", seen, limit=2)
        driver.tick()

        assert len(strategy.quotes) == 2
        quote, quote_ctx = strategy.quotes[-1]
        assert quote["instrument_id"] == "BTCUSDT-PERP.BINANCE"
        assert quote_ctx.books["BTCUSDT-PERP.BINANCE"]["bids"][0]["price"] == 49_999.0
        assert strategy.fills
        fill, fill_ctx = strategy.fills[-1]
        assert fill["instrument_id"] == "BTCUSDT-PERP.BINANCE"
        assert fill["side"] == "buy"
        assert fill["fill_id"] is not None
        assert fill_ctx.positions["BTCUSDT-PERP.BINANCE"] > 0
        fill_ids = [event["fill_id"] for event, _ in strategy.fills]
        assert len(fill_ids) == len(set(fill_ids))
    finally:
        driver.shutdown()
        mgr.shutdown()
