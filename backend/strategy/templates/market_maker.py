"""做市商策略 — 双边报价 + 库存偏移回归 + 波动率自适应价差 + 日内亏损熔断。

面向 bar 驱动引擎的做市近似（与 grid 同构的「报价阶梯」模型）：

- 双边报价：以报价中心为锚，两侧各挂 quote_levels 档，第 i 档价格 =
  center × (1 ± (half_eff + i×step)/100)，每档名义数量 = quote_size（占权益比，
  即单笔挂单限额）。
- 挂单成交：本框架 Action 只表达目标仓位、没有逐笔挂单，故用穿档语义近似——
  价格每穿越一条报价线，视为该档成交一份 quote_size；目标库存 = 线性阶梯
  （价格越低多头越多、越高空头越多），由 buy/sell（引擎 set_target）落地，
  hold 保持上次目标。先挂后成交：成交按**上一轮挂出**的线评估（当根行情
  只在 bar 末尾用于重挂），避免「边定价边成交」的自参照。
- 撤单重挂：每根 bar 末尾按最新价差/库存偏移重建整套报价阶梯，未成交档位
  自然消失（等价撤单），目标变化时引擎调仓即等价重挂。
- 价差动态调整：half_eff = half_spread_pct × (1 + vol_multiplier × atr_pct)，
  atr_pct 为窗口内 ATR 占 mid 的百分数值；波动越大报价越宽。
- 持仓对冲（库存回归）：持仓越满 quota 越大，报价中心越向减仓方向偏移
  （center = mid × (1 − skew_factor × quota × half_eff/100)），促使减仓侧
  更易成交，库存回归中性。
- 滑点控制：slippage_pct 并入报价带宽（报价永不贴盘口），同时用于成交价
  估计（多单按 mid×(1+slip)、空单按 mid×(1−slip) 记库存均价）。
- 风控三闸：position_limit 总库存上限（阶梯目标截断）；quote_size 单笔挂单
  限额；daily_loss_limit_pct 单日估值亏损熔断——触发即全平并永久停机
  （重启 worker 才恢复，防连续熔断反复打穿）。

方向语义：direction=both 双边做市（负库存需要 futures，现货引擎无法持有
负仓位）；long 仅多头侧（负目标截断为 0，现货安全）；short 整体镜像。

注：不实现 price_plan——报价带依赖实时价与库存状态，静态固化计划名不副实，
价格计划入口自动隐藏（strategy/service.py 的 has_price_plan 探测）。
盈亏估值为 mid 口径 mark-to-market 近似（未含手续费，滑点只并入均价），
仅驱动日内熔断，不作为真实账务。
"""

from __future__ import annotations

from bisect import bisect_right
from typing import Literal

from strategy import Action, BaseStrategy, StrategyConfig, StrategyContext
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# 日切换按纳秒时间戳取天号（RFC3339 纳秒口径）
_NS_PER_DAY = 86_400_000_000_000


class MarketMaker(BaseStrategy):
    """做市商策略（双边报价阶梯 + 库存偏移 + 日内熔断）。"""

    def __init__(self, config: StrategyConfig):
        super().__init__(config)
        # 引擎侧当前目标仓位（占比带符号）：buy/sell 时同步更新，hold 保持
        self._est_pos: float = 0.0
        self._avg_entry: float = 0.0  # 库存加权均价（成交价按滑点调整后的估计）
        self._bars_seen: int = 0
        # 波动率窗口（自持 TR 序列，不依赖 ctx —— 回测/live 两路径同口径）
        self._prev_close: float = 0.0
        self._trs: list[float] = []
        # 盈亏估值（占权益比）与日内熔断状态
        self._prev_mid: float = 0.0
        self._cum_pnl: float = 0.0
        self._day_key: int | None = None
        self._day_start_pnl: float = 0.0
        self._halted: bool = False
        # 当前挂出的报价阶梯线（升序）。挂单先挂后成交：成交评估用上一轮
        # 挂出的线，每根 bar 结束时按最新行情重挂（撤旧单挂新单）
        self._lines: list[float] | None = None

    # —— 参数（模板约定：get_param 显式读取，AST 据此提取创建表单；
    #      direction 的 Literal 注解全文件 仅此一处，防参数表单重复提取）——
    def _fused_params(self) -> dict:
        direction: Literal["both", "short", "long"] = self.get_param("direction", "both")
        return {
            "direction": direction,
            "half_spread_pct": float(self.get_param("half_spread_pct", 0.1)),
            "quote_levels": int(self.get_param("quote_levels", 3)),
            "level_step_pct": float(self.get_param("level_step_pct", 0.05)),
            "quote_size": float(self.get_param("quote_size", 0.02)),
            "position_limit": float(self.get_param("position_limit", self.config.position_limit)),
            "skew_factor": float(self.get_param("skew_factor", 1.0)),
            "vol_window": int(self.get_param("vol_window", 20)),
            "vol_multiplier": float(self.get_param("vol_multiplier", 2.0)),
            "slippage_pct": float(self.get_param("slippage_pct", 0.02)),
            "initial_inventory": float(self.get_param("initial_inventory", 0.02)),
            "daily_loss_limit_pct": float(self.get_param("daily_loss_limit_pct", 2.0)),
            "daily_reset_bars": int(self.get_param("daily_reset_bars", 1440)),
        }

    def on_start(self, ctx: StrategyContext | None = None) -> None:
        self._est_pos = 0.0
        self._avg_entry = 0.0
        self._bars_seen = 0
        self._prev_close = 0.0
        self._trs = []
        self._prev_mid = 0.0
        self._cum_pnl = 0.0
        self._day_key = None
        self._day_start_pnl = 0.0
        self._halted = False
        self._lines = None

    def on_stop(self, ctx: StrategyContext | None = None) -> None:
        """停止摘要：库存/估值/熔断状态一次性落日志，便于会话复盘。"""
        logger.info(
            f"[MarketMaker] 停止摘要: instrument_id={self.config.instrument_id} bars={self._bars_seen} "
            f"est_pos={self._est_pos:.4f} cum_pnl≈{self._cum_pnl:.4%} halted={self._halted}"
        )

    # —— 报价阶梯 ——

    def _atr_pct(self, window: int, mid: float) -> float:
        """窗口 ATR 占 mid 的百分数值（如 0.05 表示 0.05%）；窗口未满取已有段。"""
        if not self._trs or mid <= 0:
            return 0.0
        trs = self._trs[-max(1, window) :]
        return (sum(trs) / len(trs)) / mid * 100.0

    def _ladder(self, mid: float, p: dict) -> list[float]:
        """按当前价差/库存偏移重建报价线（升序）。

        half_eff：
        - 动态调整：波动放大（ATR% × vol_multiplier），
        - 滑点缓冲并入（含 slippage_pct，报价永不贴盘口）。
        库存偏移：持仓越满（quota∈[-1,1]），中心越向减仓方向偏移。
        """
        levels = max(1, p["quote_levels"])
        half = p["half_spread_pct"] * (1.0 + p["vol_multiplier"] * self._atr_pct(p["vol_window"], mid))
        half_eff = half + p["slippage_pct"]
        limit = abs(p["position_limit"])
        quota = self._est_pos / limit if limit > 0 else 0.0
        quota = max(-1.0, min(1.0, quota))
        center = mid * (1.0 - p["skew_factor"] * quota * half_eff / 100.0)
        bids = [center * (1.0 - (half_eff + i * p["level_step_pct"]) / 100.0) for i in range(levels)]
        asks = [center * (1.0 + (half_eff + i * p["level_step_pct"]) / 100.0) for i in range(levels)]
        return sorted(bids + asks)

    def _ladder_target(self, close: float, lines: list[float], p: dict) -> float:
        """价格所在阶梯位 → 目标库存（占比带符号，已截断方向与上限）。

        线序升序 idx∈[-1, 2L-1]（bisect_right-1）：跌破全部 L 条 bid → idx=-1
        → 满仓多头 L 档；涨破全部 L 条 ask → idx=2L-1 → 满仓空头 L 档；
        center 邻域（idx=L-1）→ 中性 = 基准库存（initial_inventory，做市商
        正常运营持有底仓，价格穿档时在其上增减）。
        库存阶梯值 = quote_size × (L-1-idx) + initial_inventory。
        """
        levels = max(1, p["quote_levels"])
        idx = bisect_right(lines, close) - 1
        raw = p["quote_size"] * float(levels - 1 - idx) + p["initial_inventory"]
        direction = p["direction"]
        if direction == "short":
            raw = -raw  # 整体镜像：跌卖涨买（基准库存一并镜像）
        elif direction == "long":
            raw = max(raw, 0.0)  # 单多头侧（现货安全：负目标截为 0）
        limit = abs(p["position_limit"])
        return max(-limit, min(limit, raw))

    def _refresh_lines(self, mid: float, p: dict) -> None:
        """撤旧单挂新单：按最新价差/库存偏移重建整套报价阶梯。"""
        self._lines = self._ladder(mid, p)

    # —— 库存 / 盈亏 ——

    def _apply_fill(self, old_pos: float, new_pos: float, price: float, slip: float) -> None:
        """调仓落地时更新库存加权均价（成交价按滑点调整估计）。

        建仓/反手：均价 = 滑点调整价；同向加仓：新旧加权；减仓：均价不变。
        全平清零。比例为权益占比口径，与真实数量成比例，均价计算自洽。
        """
        delta = new_pos - old_pos
        if abs(delta) < 1e-12:
            return
        if abs(new_pos) < 1e-12:
            self._avg_entry = 0.0
            return
        if old_pos == 0.0 or (new_pos > 0) != (old_pos > 0):
            self._avg_entry = price * (1.0 + slip / 100.0 if new_pos > 0 else 1.0 - slip / 100.0)
            return
        if (new_pos > 0 and delta > 0) or (new_pos < 0 and delta < 0):
            fill = price * (1.0 + slip / 100.0 if new_pos > 0 else 1.0 - slip / 100.0)
            self._avg_entry = (abs(old_pos) * self._avg_entry + abs(delta) * fill) / abs(new_pos)

    def _mark_pnl(self, mid: float) -> None:
        """mark-to-market 增量估值：持仓在两根 bar 间的 mid 比例收益累计。"""
        if self._prev_mid > 0 and mid > 0 and abs(self._est_pos) > 1e-12:
            self._cum_pnl += self._est_pos * (mid - self._prev_mid) / self._prev_mid
        self._prev_mid = mid

    def _roll_day(self, bar: dict, p: dict) -> None:
        """日切判定：优先真实时间戳（ns），bar 无时间戳按 daily_reset_bars 根换算。"""
        ts = bar.get("timestamp")
        if isinstance(ts, (int, float)) and ts > 0:
            key = int(ts) // _NS_PER_DAY
        else:
            key = self._bars_seen // max(1, p["daily_reset_bars"])
        if self._day_key is None:
            self._day_key = key
        elif key != self._day_key:
            self._day_key = key
            self._day_start_pnl = self._cum_pnl
            logger.debug(f"[MarketMaker] 日切: day_key={key}")

    def _check_circuit(self, p: dict) -> Action | None:
        """单日亏损熔断：触发即全平，此后保持停机（日切也不复活，需重启 worker）。"""
        if self._halted:
            return None  # 由 on_bar 的 hold 分支兜住
        limit = p["daily_loss_limit_pct"]
        if limit <= 0:
            return None
        day_pnl = self._cum_pnl - self._day_start_pnl
        if day_pnl > -limit / 100.0:
            return None
        self._halted = True
        logger.warning(
            f"[MarketMaker] 日内亏损熔断触发: 当日估值={day_pnl:.4%} 阈值=-{limit:.2f}%；全平并停机（重启 worker 恢复）"
        )
        if abs(self._est_pos) < 1e-12:
            return None
        old = self._est_pos
        self._est_pos = 0.0
        self._avg_entry = 0.0
        close_side = "sell" if old > 0 else "buy"  # 平多=sell、平空=buy，目标都归 0
        logger.warning(f"[MarketMaker] 熔断全平: 库存 {old:.4f} → 0")
        return Action(
            action_type=close_side,
            confidence=0.9,
            target_position=0.0,
            model_id=f"{self.config.name}_circuit",
            inference_time_us=0,
        )

    def on_bar(self, bar: dict, ctx: StrategyContext | None = None) -> Action:
        mid = float(bar["close"])
        if mid <= 0:
            return Action("hold", 0.0, 0.0, self.config.name, 0)
        p = self._fused_params()
        self._bars_seen += 1

        # TR 累积（首根无 prev close，TR 退化为 high-low）
        high = float(bar.get("high") or mid)
        low = float(bar.get("low") or mid)
        if self._prev_close <= 0:
            tr = high - low
        else:
            tr = max(high - low, abs(high - self._prev_close), abs(low - self._prev_close))
        self._trs.append(tr)
        self._prev_close = mid

        self._roll_day(bar, p)
        self._mark_pnl(mid)

        # 熔断优先于一切报价逻辑（撤掉全部挂单）
        circuit = self._check_circuit(p)
        if circuit is not None:
            self._lines = None
            return circuit

        # 首根 bar：自动初始开仓（无需人工触发），随后按当前行情挂出双边报价
        if self._bars_seen == 1 and p["initial_inventory"] > 0:
            inv = min(p["initial_inventory"], abs(p["position_limit"]))
            if inv > 0:
                target = -inv if p["direction"] == "short" else inv
                slip = p["slippage_pct"]
                self._avg_entry = mid * (1.0 + slip / 100.0 if target > 0 else 1.0 - slip / 100.0)
                self._est_pos = target
                self._refresh_lines(mid, p)
                logger.info(
                    f"[MarketMaker] 自动初始开仓: direction={p['direction']} "
                    f"target={target:.4f} avg≈{self._avg_entry:.2f}"
                )
                return Action(
                    action_type="buy" if target > 0 else "sell",
                    confidence=0.7,
                    target_position=target,
                    model_id=f"{self.config.name}_open",
                    inference_time_us=0,
                )

        if self._halted:
            # 熔断停机后保持空仓目标（无新报价；日切不复活，重启 worker 才恢复）
            self._lines = None
            return Action("hold", 0.0, 0.0, f"{self.config.name}_circuit", 0)

        # 先挂后成交：成交评估用上一轮挂出的报价线。若用当根行情重建阶梯再评估，
        # 价格与报价自参照，永远落中性区不穿档（违背「先挂单后成交」）
        if self._lines is not None:
            target = self._ladder_target(mid, self._lines, p)
            if abs(target - self._est_pos) >= 1e-12:
                delta = target - self._est_pos
                old = self._est_pos
                self._apply_fill(old, target, mid, p["slippage_pct"])
                self._est_pos = target
                logger.info(f"[MarketMaker] 报价成交: {old:.4f} → {target:.4f} (δ={delta:+.4f}) mid={mid:.2f}")
                self._refresh_lines(mid, p)  # 成交后按最新库存/价差重挂
                return Action(
                    action_type="buy" if delta > 0 else "sell",
                    confidence=0.5,
                    target_position=target,
                    model_id=self.config.name,
                    inference_time_us=0,
                )

        # 无穿档（或本轮尚未挂出）：撤旧单、按最新行情挂新单
        self._refresh_lines(mid, p)
        return Action("hold", 0.0, 0.0, self.config.name, 0)
