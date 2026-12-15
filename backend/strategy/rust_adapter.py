"""Rust BacktestRunner 适配器：把 QuantCell BaseStrategy 桥接到 Rust Strategy trait。

Rust 侧 axon_quant.worker.BacktestRunner 期望策略实现 `decide(bar_dict) -> dict`，
而 QuantCell 的 BaseStrategy 是 `on_bar(bar, ctx) -> Action`。本适配器：
1. 自己维护 StrategyContext（closes/highs/lows 逐 bar 累积）
2. 调用 strategy.on_bar(bar, ctx)
3. 把 Action 转成 Rust 期望的 dict（action_type/confidence/target_position）

用法：
    from strategy.rust_adapter import RustStrategyAdapter
    from axon_quant import worker

    adapter = RustStrategyAdapter(base_strategy, instrument_id="BTCUSDT.BINANCE")
    runner = worker.BacktestRunner(initial_cash=100000.0)
    runner.add_strategy(adapter)
    result = runner.run(bars_by_instrument_id={"BTCUSDT.BINANCE": [bar_dict, ...]})
"""

from __future__ import annotations

from instrument_ids import InstrumentId
from strategy.base import BaseStrategy, StrategyContext
from strategy.target import ratio_to_target_qty


class RustStrategyAdapter:
    """BaseStrategy → Rust BacktestRunner 适配器。

    维护 StrategyContext 状态，把 on_bar(bar, ctx) 适配为 decide(bar) -> dict。

    语义对齐（与 `BacktestLoop` 逐 bar 循环保持一致，保证结果 parity）：
    - Rust `set_target_position` 收**绝对数量**；而策略的 `target_position` 是**权益占比**，
      故在 buy/sell 决策时按 `ratio × sizing_base × leverage / price` 换算（复用
      `ratio_to_target_qty` 口径）。
    - **杠杆乘法只发生在本适配器的 `decide`**：Rust 侧收到的已是绝对数量，不再乘杠杆，
      否则会变成 leverage²。`leverage=1.0` 时公式退化为现状，parity 逐位一致。
    - `sizing_base` 固定为**静态 `initial_cash`**（不是动态权益）：这是 parity 依赖的既有口径，
      动态权益只用于强平判定（`margin_equity`），不能挪来做仓位换算。
    - hold 决策**不改目标位**（与 BacktestLoop "仅 buy/sell 调 set_target_position" 一致），
      否则 Rust 侧会把 hold 当 target=0 平掉仓位。
    - 完整 instrument_id 原样传给 Rust 身份解析与策略上下文；raw symbol 只在行情
      加载和交易所协议边界反解，不在策略/引擎适配层转成缺 venue 的 `BASE/QUOTE`。

    `instrument_id` 可显式覆盖 `strategy.config.instrument_id`：多品种「独立资金池」分支
    复用同一个策略实例，其 config 固定为首品种，而本次回测的品种由调用方给出。若不覆盖，
    引擎会按首品种建标的，把入参品种的数据跑到首品种上。
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        initial_cash: float = 100_000.0,
        instrument_id: str | None = None,
        leverage: float = 1.0,
        future_target_ratio: bool = False,
    ):
        self._strategy = strategy
        self._initial_cash = initial_cash
        # IF 的 target_position 保留“权益比例”，由 Rust sink 用动态权益和
        # 合约乘数唯一换算成整数手；旧市场仍在本适配器预换算为绝对数量。
        self._future_target_ratio = future_target_ratio
        # 每品种杠杆，仅用于 decide 里的仓位换算（Rust 侧不再乘）
        self._leverage = float(leverage)
        configured_id = instrument_id if instrument_id is not None else getattr(strategy.config, "instrument_id", "")
        self._instrument_id = str(InstrumentId(configured_id))
        # 多品种独立资金池会复用同一策略实例；必须同步本次品种，策略读取
        # config.instrument_id 时才不会仍按首品种查询持仓或状态。
        self._strategy.config.instrument_id = self._instrument_id
        self._ctx = StrategyContext(instrument_id=self._instrument_id)
        self._strategy.on_start(self._ctx)
        # 当前目标持仓数量（绝对量），hold 时保持不变
        self._last_target_qty = 0.0

    @property
    def name(self) -> str:
        return self._strategy.config.name

    @property
    def instrument_id(self) -> str:
        return self._instrument_id

    def _apply_event_context(self, ctx: dict | None) -> None:
        """把 Rust 事件快照映射到策略长期持有的 StrategyContext。"""
        if not isinstance(ctx, dict):
            return
        self._ctx.account_equity = float(ctx.get("equity", self._ctx.account_equity))
        positions = ctx.get("positions")
        if isinstance(positions, dict):
            self._ctx.positions = positions
        last_price = ctx.get("last_price")
        if isinstance(last_price, dict):
            self._ctx.last_price = last_price
        books = ctx.get("books")
        if isinstance(books, dict):
            self._ctx.books = books
        event_time_ns = ctx.get("event_time_ns")
        if event_time_ns is not None:
            self._ctx.event_time_ns = int(event_time_ns)

    def on_quote(self, event: dict, ctx: dict | None = None) -> None:
        self._apply_event_context(ctx)
        self._strategy.on_quote(event, self._ctx)

    def on_trade(self, event: dict, ctx: dict | None = None) -> None:
        self._apply_event_context(ctx)
        self._strategy.on_trade(event, self._ctx)

    def on_order(self, event: dict, ctx: dict | None = None) -> None:
        self._apply_event_context(ctx)
        self._strategy.on_order(event, self._ctx)

    def on_fill(self, event: dict, ctx: dict | None = None) -> None:
        self._apply_event_context(ctx)
        self._strategy.on_fill(event, self._ctx)

    def decide(self, bar: dict) -> dict:
        """Rust 调用入口：bar dict → 决策 dict（target_position 为绝对目标数量）。

        Rust 侧把逐 bar state 放在 `bar["state"]`（非空时），此处映射回
        `BacktestLoop` 的注入口径：`features` → `ctx.features`，
        `cross_sectional_rank` → `bar["cross_sectional_rank"]`。
        """
        state = bar.pop("state", None)
        if isinstance(state, dict):
            feats = state.get("features")
            if isinstance(feats, dict):
                self._ctx.features = {str(k): float(v) for k, v in feats.items()}
            rank = state.get("cross_sectional_rank")
            if rank is not None:
                bar["cross_sectional_rank"] = int(rank)

        action = self._strategy.on_bar(bar, self._ctx)
        action_type = str(action.action_type)

        # 仅 buy/sell 更新目标位；hold 保持上次目标（对齐 BacktestLoop 行为）
        if action_type in ("buy", "sell"):
            ratio = float(getattr(action, "target_position", 0.0) or 0.0)
            if self._future_target_ratio:
                # 不在 Python 换算：Rust 每笔决策使用当时权益，且 IF 必须除以
                # price × multiplier 后向零取整为整数手。
                self._last_target_qty = ratio
            else:
                price = float(bar["close"])
                # 杠杆只在这里乘一次：Rust 侧收到的已是绝对数量，再乘会变成 leverage²。
                # sizing_base 是静态 initial_cash（parity 依赖的既有口径），不要换成动态权益。
                self._last_target_qty = (
                    ratio_to_target_qty(ratio * self._leverage, self._initial_cash, price) if price > 0 else 0.0
                )

        return {
            "action_type": action_type,
            "confidence": action.confidence,
            "target_position": self._last_target_qty,
        }
