"""策略模板基类 — 8 策略模板统一接口。

ponytail: 8 模板都继承 BaseStrategy, 统一 on_bar(bar, ctx) -> Action 签名
         模板只关心策略逻辑, 不感知账户/凭证/交易所
         ctx 是 StrategyContext, 提供历史数据/账户/订单簿访问
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

    from axon_bridge import Action


@dataclass
class StrategyConfig:
    """策略通用配置。"""

    name: str
    # 纯策略单测可留空；回测/worker 进入引擎前必须显式提供完整 ID，禁止默认 venue。
    instrument_id: str = ""
    interval: float = 1.0
    position_limit: float = 0.1
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class StrategyContext:
    """策略运行上下文。

    ponytail: 简洁接口, 模板只关心 closes/positions/orders
             不感知具体交易所/账户细节

    字段:
    - spot_* : 现货腿支持 (funding_arbitrage 用, baseline 读 spot_target_position)
    - account_equity : 账户净值(策略层算 notional 用)
    - highs/lows/volumes : 历史 K 线数据(用于 ATR 等指标计算)
    - features : 多数据源特征字典(从适配器注入的扩展特征)

    DEPRECATED 字段(2026-07-18 axon_quant 0.6.0 升级后保留读接口):
    - funding_cash / settle_funding: 完全下沉到 axon_quant 引擎的
      RunResult.total_funding_pnl, 策略层不再调用
    - funding_cash_settlement_enabled 默认 False
    - last_funding_rate / last_funding_time 保留为只读 0
    """

    # 策略域统一标的标识：完整 SYMBOL.VENUE；不提供 instrument/symbol 旧别名。
    instrument_id: str
    closes: list[float] = field(default_factory=list)
    highs: list[float] = field(default_factory=list)
    lows: list[float] = field(default_factory=list)
    volumes: list[float] = field(default_factory=list)
    positions: dict[str, float] = field(default_factory=dict)
    orders: list[dict] = field(default_factory=list)

    # —— 现货腿支持 (funding_arbitrage 用) ——
    spot_instrument_id: str = ""
    spot_close: float = 0.0
    spot_volume: float = 0.0
    spot_target_position: float = 0.0  # 现货目标仓位(策略 set, baseline 读)

    # —— 账户净值(策略层算 notional 用)——
    account_equity: float = 0.0

    # —— 多数据源特征支持 ——
    features: dict[str, float] = field(default_factory=dict)
    feature_dataframe: pd.DataFrame | None = None
    data_type: str = "kline"

    # —— 事件回调快照 ——
    # axon 新契约完成前，positions/last_price/books 的字典键仍是引擎现有格式
    # （当前加密为 BASE/QUOTE）。适配器原样透传，不能在这里假定它们已是完整 ID。
    last_price: dict[str, float] = field(default_factory=dict)
    books: dict[str, dict] = field(default_factory=dict)
    event_time_ns: int = 0

    def get_feature(self, name: str, default: float = 0.0) -> float:
        """获取特征值。"""
        return self.features.get(name, default)

    def has_feature(self, name: str) -> bool:
        """检查特征是否存在。"""
        return name in self.features

    # —— DEPRECATED 字段(2026-07-18 axon_quant 0.6.0 升级后保留读接口)——
    # funding cash 已完全下沉到 axon_quant 引擎的 RunResult.total_funding_pnl,
    # 策略层不再调用 settle_funding()。这些字段保留读接口以避免破坏外部代码,
    # 默认值 0,settle_funding() 改为 no-op 返回 0.0。
    funding_cash: float = 0.0  # DEPRECATED: 始终为 0
    last_funding_rate: float = 0.0  # DEPRECATED
    last_funding_time: int = 0  # DEPRECATED
    funding_cash_settlement_enabled: bool = False  # DEPRECATED, 默认 False

    def settle_funding(
        self,
        funding_rate: float,
        funding_time: int,
        position_notional: float,
    ) -> float:
        """DEPRECATED: funding cash 已下沉到 axon_quant 引擎 (RunResult.total_funding_pnl)。

        保留作 no-op 接口以避免破坏外部调用, 返回 0.0。
        业务代码不应再调用此方法, 由 axon_quant.backtest.BacktestEngine.push_funding() 替代。
        """
        return 0.0


class BaseStrategy(ABC):
    """所有 8 策略模板继承此类。

    可选协议（spec 3.2 通用约定）：
    - 类可定义 price_plan（classmethod/staticmethod），签名 (params: dict, ref_price: float) -> PricePlan；
    - 定义了该方法的策略自动获得全部「价格计划」入口（编辑器 tab / 启动确认 / 创建自检 / worker 页）；
    - 未定义则 has_price_plan=false，入口自动隐藏，策略行为零影响；
    - 约束：纯函数、不做 IO、不请求行情；target_position 语义 = Action（正建/加仓，负减仓）；
    - on_start 固化计划时必须复用同一 price_plan 实现（或其内部纯函数），禁止复制公式。
    """

    def __init__(self, config: StrategyConfig):
        self.config = config
        self._ctx: StrategyContext | None = None

    def get_param(self, key: str, default: Any = None) -> Any:
        """健壮的参数读取。

        dict.get(key, default) 在 key 存在但值为 None 时会返回 None，
        不触发 default —— 前端新建策略时未填写的字段会传 None 进来，
        导致 float(None)/int(None) 崩溃。此方法统一兜底。
        """
        val = self.config.params.get(key)
        return default if val is None else val

    def on_start(self, ctx: StrategyContext | None = None) -> None:
        """可选：启动钩子（重置内部状态）。"""
        if ctx is not None:
            self._ctx = ctx

    @abstractmethod
    def on_bar(self, bar: dict, ctx: StrategyContext | None = None) -> Action:
        """必须实现：每根 K 线返回 Action。ctx 可选，用于兼容新老调用方式。"""

    def on_quote(self, quote: dict, ctx: StrategyContext | None = None) -> None:
        """可选：完整盘口快照回调；仅显式开启事件转发后触发。"""
        return None

    def on_trade(self, trade: dict, ctx: StrategyContext | None = None) -> None:
        """可选：逐笔成交回调；仅显式开启事件转发后触发。"""
        return None

    def on_order(self, order: dict, ctx: StrategyContext | None = None) -> None:
        """可选：订单状态回调；不保证每个内部调仓单都有 Submitted 事件。"""
        return None

    def on_fill(self, fill: dict, ctx: StrategyContext | None = None) -> None:
        """可选：成交回调。"""
        return None

    def on_stop(self, ctx: StrategyContext | None = None) -> None:
        """可选：停止钩子。"""
        return None
