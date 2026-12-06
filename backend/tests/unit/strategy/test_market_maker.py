"""MarketMaker 做市商策略功能测试。

验证三条核心链路（对应用户验收要求）：
1. 启动自动开仓（含 short 镜像方向）
2. 正常行情下的双边挂单/撤单重挂（穿档阶梯语义）
3. 风控触发（持仓上限截断 / 单日亏损熔断全平停机）
外加纯单测覆盖价差动态调整与库存偏移（做市两要素），
以及 AST 参数提取契约（前端表单能拿到全部参数与 direction 下拉）。
"""

from pathlib import Path

import pytest

from strategy import ActionType, StrategyConfig
from strategy.templates.market_maker import MarketMaker

DAY_NS = 86_400_000_000_000


def _mk(params: dict | None = None) -> MarketMaker:
    cfg = StrategyConfig(name="market_maker", instrument_id="BTCUSDT.BINANCE", position_limit=0.1, params=params or {})
    return MarketMaker(cfg)


def _bar(close: float, ts: int | None = None) -> dict:
    bar = {"close": close, "high": close * 1.001, "low": close * 0.999}
    if ts is not None:
        bar["timestamp"] = ts
    return bar


def _is_buy(action) -> bool:
    return action.action_type in ("buy", ActionType.Buy)


def _is_sell(action) -> bool:
    return action.action_type in ("sell", ActionType.Sell)


def _is_hold(action) -> bool:
    return action.action_type in ("hold", ActionType.Hold)


def test_auto_open_on_first_bar():
    """要求①：启动后首根 bar 自动初始开仓，无需人工触发。"""
    s = _mk()
    a = s.on_bar(_bar(100.0), None)
    assert _is_buy(a)
    assert a.target_position == pytest.approx(0.02)  # initial_inventory 默认 1 档
    assert s._est_pos == pytest.approx(0.02)


def test_auto_open_short_direction():
    """short 整体镜像：自动开仓方向转空头（需 futures）。"""
    s = _mk({"direction": "short"})
    a = s.on_bar(_bar(100.0), None)
    assert _is_sell(a)
    assert a.target_position == pytest.approx(-0.02)


def test_opening_bar_then_close_on_neutral():
    """启动基准库存 = 阶梯上的基础位（中性区），下一根 bar 保持而非立即平掉。"""
    s = _mk()
    s.on_bar(_bar(100.0), None)  # 开仓 +0.02
    a = s.on_bar(_bar(100.0), None)  # 中性区 → 阶梯基础位仍是 +0.02 → 持有
    assert _is_hold(a)


def test_bid_side_ladder_fill_and_requote():
    """要求②：bid 侧挂档成交 + 撤单重挂（bar 末按最新行情/库存重建阶梯）。

    固定价差隔离波动与偏移（vol_multiplier=0, skew_factor=0）：half_eff=0.12，
    档距 0.05，L=3，q=0.02，inv=0.02。先挂后成交：成交按上一轮挂出的线评估。
    开仓 bar 挂带（center=100）：[99.78, 99.83, 99.88, 100.12, 100.17, 100.22]。
    """
    s = _mk({"vol_multiplier": 0.0, "skew_factor": 0.0})
    s.on_bar(_bar(100.0), None)  # 自动开仓 +0.02 并挂出首轮双边报价
    assert s._lines == pytest.approx([99.78, 99.83, 99.88, 100.12, 100.17, 100.22])

    # 无穿档：hold（挂单续存）、阶梯不重挂（行情/库存均未变）
    assert _is_hold(s.on_bar(_bar(100.0), None))
    assert s._lines == pytest.approx([99.78, 99.83, 99.88, 100.12, 100.17, 100.22])

    # 下穿 bid0（<99.88、未及 bid1 99.83）：1 档成交 → 0.04；随后按 mid=99.84 重挂
    a = s.on_bar(_bar(99.84), None)
    assert _is_buy(a) and a.target_position == pytest.approx(0.04)
    # 旧档位已撤、新阶梯 center=99.84（撤旧挂新）
    assert s._lines == pytest.approx([99.620352, 99.670272, 99.720192, 99.959808, 100.009728, 100.059648])

    # 回升上穿新 ask0（99.959808）：卖 1 档 → 回到中性 0
    a = s.on_bar(_bar(100.0), None)
    assert _is_sell(a) and a.target_position == pytest.approx(0.0)

    # 再跌破全部 bid（<99.78）：3 档全成交 → 0.02 + 3×0.02 = 0.08
    a = s.on_bar(_bar(99.60), None)
    assert _is_buy(a) and a.target_position == pytest.approx(0.08)


def test_ask_side_ladder_fill():
    """要求②：ask 侧挂档成交——涨破全部 ask 档 → 空头库存（需 futures）。"""
    s = _mk({"vol_multiplier": 0.0, "skew_factor": 0.0})
    s.on_bar(_bar(100.0), None)  # 开仓 +0.02，挂带 ask 上沿 100.22
    # 涨破全部 ask（100.30 > 100.22）：3 档空头 −0.06 + 0.02 = −0.04
    a = s.on_bar(_bar(100.30), None)
    assert _is_sell(a) and a.target_position == pytest.approx(-0.04)


def test_position_limit_cap():
    """要求④：总库存上限截断（阶梯目标被 position_limit 封顶）。"""
    s = _mk({"vol_multiplier": 0.0, "position_limit": 0.03})
    s.on_bar(_bar(100.0), None)  # 开仓 +0.02
    a = s.on_bar(_bar(99.70), None)  # 全 bid 破：理论 0.08，截断 0.03
    assert _is_buy(a) and a.target_position == pytest.approx(0.03)


def test_daily_loss_circuit_full_close_and_halt():
    """要求④：单日亏损熔断——触发即全平（target=0），之后停机不再报价。"""
    s = _mk({"daily_loss_limit_pct": 0.5})
    s.on_bar(_bar(100.0), None)  # 开仓 est=+0.02
    # 单根腰斩：估值 0.02 × (50−100)/100 = −1% ≤ −0.5% → 触发
    a = s.on_bar(_bar(50.0), None)
    assert _is_sell(a)  # 平多
    assert a.target_position == 0.0
    assert s._halted is True
    assert s._est_pos == 0.0
    # 停机后持续 hold（无新报价），即使价格继续走也不改目标
    a2 = s.on_bar(_bar(45.0), None)
    assert _is_hold(a2)


def test_circuit_not_revived_on_day_rollover():
    """日内熔断为终态：跨日不自动复活（وفق 设计，重启 worker 才恢复）。"""
    s = _mk({"daily_loss_limit_pct": 0.5})
    s.on_bar(_bar(100.0, ts=0 * DAY_NS), None)
    s.on_bar(_bar(50.0, ts=0 * DAY_NS), None)  # 触发熔断
    assert s._halted is True
    a = s.on_bar(_bar(50.0, ts=1 * DAY_NS), None)  # 次日
    assert _is_hold(a)
    assert s._halted is True


def test_daily_loss_disabled():
    """daily_loss_limit_pct=0 关闭熔断：腰斩行情不触发停机，走正常报价路径。"""
    s = _mk({"daily_loss_limit_pct": 0.0})
    s.on_bar(_bar(100.0), None)
    a = s.on_bar(_bar(50.0), None)
    assert s._halted is False
    assert "circuit" not in str(a.model_id)  # 非熔断路径


def test_dynamic_spread_widens_with_volatility():
    """要求②：价差动态调整——波动大时报价带更宽（bid 更低、ask 更高）。"""
    p = _mk()._fused_params()
    s_low, s_high = _mk(), _mk({"vol_multiplier": 5.0})
    s_low._trs = [0.01] * 20  # ATR≈0.01% of 100
    s_high._trs = [1.0] * 20  # ATR≈1% of 100
    low, high = s_low._ladder(100.0, p), s_high._ladder(100.0, p)
    # bid 越低越远、ask 越高越远
    assert high[0] < low[0]
    assert high[-1] > low[-1]


def test_inventory_skew_shifts_center_to_liquidation_side():
    """要求②：持仓风险对冲（库存偏移）——持多仓时报价中心向减仓侧下移。"""
    p = _mk()._fused_params()
    s = _mk()
    s._est_pos = 0.05  # quota=0.5
    lines = s._ladder(100.0, p)
    bid0, ask0 = lines[2], lines[3]  # center 邻域两条线
    assert (ask0 - 100.0) < (100.0 - bid0)  # 卖出侧更近，促减仓


def test_param_extraction_contract():
    """要求③⑤：AST 参数提取契约——表单拿全参数，direction 是 Literal 下拉。"""
    import strategy.templates.market_maker as mm_mod
    from strategy.service import StrategyService

    path = Path(mm_mod.__file__)
    info = StrategyService()._parse_strategy_file("market_maker", path.read_text(encoding="utf-8"))
    names = {p["name"] for p in info["params"]}
    assert {
        "direction",
        "half_spread_pct",
        "quote_levels",
        "level_step_pct",
        "quote_size",
        "position_limit",
        "skew_factor",
        "vol_window",
        "vol_multiplier",
        "slippage_pct",
        "initial_inventory",
        "daily_loss_limit_pct",
        "daily_reset_bars",
    } <= names
    direction = next(p for p in info["params"] if p["name"] == "direction")
    assert direction["options"] == ["both", "short", "long"]
