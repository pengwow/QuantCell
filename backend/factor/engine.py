"""因子求值引擎 — 基于本地 parquet K 线 + pandas 的自有实现。

- 内置/自定义因子统一由「表达式安全求值器」计算，表达式语法为本模块自有：
  列 open/high/low/close/volume/quote_volume/vwap/amount/tr（tr 为真实波幅派生列）；
  函数 Ref/MA/Std/RSI/MACD/KDJ/BBANDS、EMA/SUM/MAX/MIN/DELTA/CORR/ABS/LOG/SIGN；
  截面算子 cs_rank/cs_zscore；四则运算 + 括号。
- 求值走 AST 白名单：禁止属性访问、导入、任意函数调用与未授权列。
- 无行情数据来源的因子（基本面 / 情绪 / 宏观 / 另类）标记 supported=False，
  由 UNSUPPORTED_FACTORS 统一兜底报错，待接入外部数据源后逐个转正。
"""

from __future__ import annotations

import ast
import hashlib
import operator as _op

import numpy as np
import pandas as pd

from instrument_ids import InstrumentId, crypto_identity
from markets.catalog import MarketSelectionError, infer_asset_class
from quality.parquet_provider import ParquetDataProvider
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)


class FactorExpressionError(Exception):
    """因子不存在 / 表达式非法 / 无法求值"""


# 无行情数据来源的占位因子：基本面（财务报表）/ 情绪（资金费率、两融余额）/
# 宏观（市场宽度）/ 另类（社媒热度）均依赖行情外数据源，计算时统一报错提示
UNSUPPORTED_FACTORS: set[str] = {
    "pe",
    "pb",
    "roe",
    "roa",
    "profit_growth",
    "funding_premium",
    "margin_balance",
    "market_breadth",
    "social_buzz",
}

# 因子求值实际需要的 K 线列（vwap/amount 由 quote_volume 派生，故必须含 quote_volume）
_KLINE_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume", "quote_volume"]

# name -> 分类 / 展示名 / 自有表达式 / 是否可计算
FACTOR_META: dict[str, dict] = {
    "close": {"category": "price", "label": "收盘价", "expression": "close", "supported": True},
    "open": {"category": "price", "label": "开盘价", "expression": "open", "supported": True},
    "high": {"category": "price", "label": "最高价", "expression": "high", "supported": True},
    "low": {"category": "price", "label": "最低价", "expression": "low", "supported": True},
    "volume": {"category": "price", "label": "成交量", "expression": "volume", "supported": True},
    "vwap": {"category": "price", "label": "成交均价(VWAP)", "expression": "vwap", "supported": True},
    "amount": {"category": "price", "label": "成交额", "expression": "volume * close", "supported": True},
    "momentum_5d": {
        "category": "momentum",
        "label": "动量(5)",
        "expression": "close / Ref(close, 5) - 1",
        "supported": True,
    },
    "momentum_10d": {
        "category": "momentum",
        "label": "动量(10)",
        "expression": "close / Ref(close, 10) - 1",
        "supported": True,
    },
    "momentum_20d": {
        "category": "momentum",
        "label": "动量(20)",
        "expression": "close / Ref(close, 20) - 1",
        "supported": True,
    },
    "momentum_60d": {
        "category": "momentum",
        "label": "动量(60)",
        "expression": "close / Ref(close, 60) - 1",
        "supported": True,
    },
    # ---- 动量类扩充（2026-12 因子增补批次） ----
    "vol_adj_mom_20": {
        "category": "momentum",
        "label": "波动率调整动量(20)",
        # Sharpe 式动量：区间收益 / 同期对数收益波动，剔除"高波动冲出来的假动量"
        "expression": "(close / Ref(close, 20) - 1) / (Std(LOG(close / Ref(close, 1)), 20) + 1e-9)",
        "supported": True,
    },
    "dist_high_60": {
        "category": "momentum",
        "label": "距区间高点(60)",
        # George-Hwang「52周高点」效应的短窗口版：当前价距区间最高价越远，上行阻力越大
        "expression": "close / MAX(high, 60) - 1",
        "supported": True,
    },
    "mom_accel_20": {
        "category": "momentum",
        "label": "动量加速度(5-10)",
        # 近 5 日动量减去前 5 日（5~10 期前）动量，衡量趋势是在加速还是衰竭
        "expression": "close / Ref(close, 5) - Ref(close, 5) / Ref(close, 10)",
        "supported": True,
    },
    "mom_path_20": {
        "category": "momentum",
        "label": "动量路径平滑度(20)",
        # 单位路径收益：区间收益 / 日均绝对波动，路径越平滑趋势越可信（走势质量因子）
        "expression": "(close / Ref(close, 20) - 1) / (MA(ABS(close / Ref(close, 1) - 1), 20) + 1e-9)",
        "supported": True,
    },
    "volatility_5d": {"category": "volatility", "label": "波动率(5)", "expression": "Std(close, 5)", "supported": True},
    "volatility_10d": {
        "category": "volatility",
        "label": "波动率(10)",
        "expression": "Std(close, 10)",
        "supported": True,
    },
    "volatility_20d": {
        "category": "volatility",
        "label": "波动率(20)",
        "expression": "Std(close, 20)",
        "supported": True,
    },
    "volatility_60d": {
        "category": "volatility",
        "label": "波动率(60)",
        "expression": "Std(close, 60)",
        "supported": True,
    },
    # ---- 波动率类扩充（2026-12 因子增补批次）：业内口径为对数收益率波动而非价格 Std ----
    "hv_20": {
        "category": "volatility",
        "label": "历史波动率(20)",
        # 收益率历史波动（log-return 标准差），跨品种可比，优于价格口径的 Std(close, n)
        "expression": "Std(LOG(close / Ref(close, 1)), 20)",
        "supported": True,
    },
    "hv_60": {
        "category": "volatility",
        "label": "历史波动率(60)",
        "expression": "Std(LOG(close / Ref(close, 1)), 60)",
        "supported": True,
    },
    "atr_14": {
        "category": "volatility",
        "label": "真实波幅ATR(14)",
        # ATR：真实波幅 tr 的均值，综合跳空与日内振幅，A股/加密通用波动基准
        "expression": "MA(tr, 14)",
        "supported": True,
    },
    "atr_ratio_14": {
        "category": "volatility",
        "label": "ATR相对值(14)",
        # ATR / close 归一化，使高低价品种截面可比
        "expression": "MA(tr, 14) / close",
        "supported": True,
    },
    "amplitude_20": {
        "category": "volatility",
        "label": "区间振幅(20)",
        # 20 期最高/最低比，衡量箱体宽窄，A股"振幅"口径
        "expression": "MAX(high, 20) / MIN(low, 20) - 1",
        "supported": True,
    },
    "vol_term_20_60": {
        "category": "volatility",
        "label": "波动率期限结构(20/60)",
        # 短期波动 / 长期波动：>1 表示波动放大（恐慌或加速），<1 表示波动收敛
        "expression": "Std(LOG(close / Ref(close, 1)), 20) / (Std(LOG(close / Ref(close, 1)), 60) + 1e-9)",
        "supported": True,
    },
    "turnover_rate": {
        "category": "volume_price",
        "label": "量比(20)",
        "expression": "volume / Ref(volume, 20)",
        "supported": True,
    },
    "volume_change": {
        "category": "volume_price",
        "label": "量变(1)",
        "expression": "volume / Ref(volume, 1) - 1",
        "supported": True,
    },
    "price_volume": {
        "category": "volume_price",
        "label": "价量相关",
        "expression": "(close - open) * volume",
        "supported": True,
    },
    # ---- 量价类扩充（2026-12 因子增补批次） ----
    "pv_corr_20": {
        "category": "volume_price",
        "label": "量价相关性(20)",
        # 价与量的滚动相关：正相关=量价齐动（趋势确认），负相关=量价背离（反转警戒）
        "expression": "CORR(close, volume, 20)",
        "supported": True,
    },
    "obv_20": {
        "category": "volume_price",
        "label": "能量潮OBV(20)",
        # 滚动净买入量：上涨日量加、下跌日量减（OBV 的滚动变体，消累计漂移）
        "expression": "SUM(SIGN(close - Ref(close, 1)) * volume, 20)",
        "supported": True,
    },
    "illiq_20": {
        "category": "volume_price",
        "label": "Amihud非流动性(20)",
        # ILLIQ = 日均 |收益率| / 成交额，单位成交额撬动的价格变动，流动性越差值越大
        "expression": "MA(ABS(close / Ref(close, 1) - 1) / amount, 20)",
        "supported": True,
    },
    "vol_cv_20": {
        "category": "volume_price",
        "label": "量能波动(20)",
        # 成交量变异系数：放量/缩量的剧烈程度，换手率的二阶信息
        "expression": "Std(volume, 20) / (MA(volume, 20) + 1e-9)",
        "supported": True,
    },
    "close_vwap_dev": {
        "category": "volume_price",
        "label": "均价偏离",
        # 收盘价相对当日成交均价的偏离：收盘拉高于均价=尾盘抢筹，反之=尾盘抛压
        "expression": "close / vwap - 1",
        "supported": True,
    },
    "vol_up_ratio_26": {
        "category": "volume_price",
        "label": "上涨量占比(26)",
        # 上涨日成交量占比，与 VR（成交量比率）单调等价且无零除问题
        "expression": "MA((SIGN(close - Ref(close, 1)) + 1) / 2 * volume, 26) / MA(volume, 26)",
        "supported": True,
    },
    "ma_5d": {"category": "technical", "label": "MA(5)", "expression": "MA(close, 5)", "supported": True},
    "ma_10d": {"category": "technical", "label": "MA(10)", "expression": "MA(close, 10)", "supported": True},
    "ma_20d": {"category": "technical", "label": "MA(20)", "expression": "MA(close, 20)", "supported": True},
    "ma_60d": {"category": "technical", "label": "MA(60)", "expression": "MA(close, 60)", "supported": True},
    "macd": {"category": "technical", "label": "MACD(DIF)", "expression": "MACD(close, 12, 26)", "supported": True},
    "rsi_14d": {"category": "technical", "label": "RSI(14)", "expression": "RSI(close, 14)", "supported": True},
    "kdj": {"category": "technical", "label": "KDJ-K(9)", "expression": "KDJ(high, low, close, 9)", "supported": True},
    "bollinger": {
        "category": "technical",
        "label": "布林%B(20,2)",
        "expression": "BBANDS(close, 20, 2)",
        "supported": True,
    },
    # ---- 技术类扩充（2026-12 因子增补批次，A股高频使用指标） ----
    "bias_6": {
        "category": "technical",
        "label": "乖离率BIAS(6)",
        "expression": "close / MA(close, 6) - 1",
        "supported": True,
    },
    "bias_20": {
        "category": "technical",
        "label": "乖离率BIAS(20)",
        # 偏离均线越远回归压力越大，A股超买超卖经典口径
        "expression": "close / MA(close, 20) - 1",
        "supported": True,
    },
    "wr_14": {
        "category": "technical",
        "label": "威廉WR(14)",
        # 收盘在 14 期高低区间的位置（0=收在最高，1=收在最低），超买超卖
        "expression": "(MAX(high, 14) - close) / (MAX(high, 14) - MIN(low, 14) + 1e-9)",
        "supported": True,
    },
    "psy_20": {
        "category": "technical",
        "label": "心理线PSY(20)",
        # 近 20 期上涨根数占比，衡量市场情绪强弱
        "expression": "MA((SIGN(close - Ref(close, 1)) + 1) / 2, 20)",
        "supported": True,
    },
    "close_pos_20": {
        "category": "technical",
        "label": "价格区间位置(20)",
        # 收盘价在 20 期高低区间的分位（随机指标原始 RSV 未平滑版）
        "expression": "(close - MIN(low, 20)) / (MAX(high, 20) - MIN(low, 20) + 1e-9)",
        "supported": True,
    },
    "rsi_6": {
        "category": "technical",
        "label": "RSI(6)",
        # 短周期 RSI，A股短线超买超卖常用窗口
        "expression": "RSI(close, 6)",
        "supported": True,
    },
    "pe": {"category": "fundamental", "label": "市盈率", "expression": "", "supported": False},
    "pb": {"category": "fundamental", "label": "市净率", "expression": "", "supported": False},
    "roe": {"category": "fundamental", "label": "净资产收益率", "expression": "", "supported": False},
    "roa": {"category": "fundamental", "label": "总资产收益率", "expression": "", "supported": False},
    "profit_growth": {"category": "fundamental", "label": "净利润增速", "expression": "", "supported": False},
    # ---- 情绪 / 宏观 / 另类占位（2026-12 因子增补批次）：依赖行情外数据源，待接入后转正 ----
    "funding_premium": {
        "category": "sentiment",
        "label": "永续资金费率溢价",
        # 合约情绪共识指标：资金费率为正=多头拥挤付费，极端时反向信号
        "expression": "",
        "supported": False,
    },
    "margin_balance": {
        "category": "sentiment",
        "label": "两融余额(杠杆资金)",
        # A股杠杆资金情绪：两融余额增速与市场风险偏好同步
        "expression": "",
        "supported": False,
    },
    "market_breadth": {
        "category": "macro",
        "label": "市场宽度(涨跌家数)",
        # 全市场涨跌家数比，衡量行情普涨普跌结构，需全市场行情汇聚
        "expression": "",
        "supported": False,
    },
    "social_buzz": {
        "category": "alternative",
        "label": "社媒热度指数",
        # 另类数据：社媒讨论热度/搜索指数，事件驱动情绪因子
        "expression": "",
        "supported": False,
    },
}


# ---------------- 代码因子 hash（与原 code_store.code_hash 同口径） ----------------


def code_hash(code: str) -> str:
    """规范化（去空白行+strip）后 sha256 前 16 位。用于代码因子去重。"""
    normalized = "\n".join(line.strip() for line in code.strip().splitlines() if line.strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


# ---------------- 技术指标（纯 pandas） ----------------


def _rsi(close: pd.Series, n: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + gain / loss)


def _macd(close: pd.Series, fast: int, slow: int) -> pd.Series:
    return close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()


def _kdj(high: pd.Series, low: pd.Series, close: pd.Series, n: int) -> pd.Series:
    rsv = (close - low.rolling(n).min()) / (high.rolling(n).max() - low.rolling(n).min()) * 100
    return rsv.ewm(alpha=1 / 3, adjust=False).mean()


def _boll_pctb(close: pd.Series, n: int, k: float) -> pd.Series:
    return (close - close.rolling(n).mean()) / (k * close.rolling(n).std())


# ---------------- AST 白名单求值 ----------------

_BINOPS = {
    ast.Add: _op.add,
    ast.Sub: _op.sub,
    ast.Mult: _op.mul,
    ast.Div: _op.truediv,
    ast.Pow: _op.pow,
    ast.Mod: _op.mod,
}
_UNARY = {ast.UAdd: _op.pos, ast.USub: _op.neg}
_ALLOWED_COLS = {"open", "high", "low", "close", "volume", "quote_volume", "vwap", "amount", "tr"}
# 每个函数允许的 (序列参数个数, 整数窗口参数个数)
_FUNC_ARITY = {
    "Ref": (1, 1),
    "MA": (1, 1),
    "Std": (1, 1),
    "RSI": (1, 1),
    "MACD": (1, 2),
    "KDJ": (3, 1),
    "BBANDS": (1, 2),
    # 2026-12 扩展批次：覆盖 ATR/量价相关/OBV/BIAS 等业内常用因子的表达需求
    "EMA": (1, 1),
    "SUM": (1, 1),
    "MAX": (1, 1),
    "MIN": (1, 1),
    "DELTA": (1, 1),
    "CORR": (2, 1),
    "ABS": (1, 0),
    "LOG": (1, 0),
    "SIGN": (1, 0),
}


def _const_int(node: ast.AST) -> int:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        return -int(node.operand.value)
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return int(node.value)
    raise FactorExpressionError("函数窗口参数必须是整数常量")


def _apply_ts(fname: str, series_args: list[pd.Series], int_args: list[int]) -> pd.Series:
    """时序函数在单个品种（DatetimeIndex）序列上的计算。单品种与面板递归共用。"""
    if fname == "Ref":
        return series_args[0].shift(int_args[0])
    if fname == "MA":
        return series_args[0].rolling(int_args[0]).mean()
    if fname == "Std":
        return series_args[0].rolling(int_args[0]).std()
    if fname == "RSI":
        return _rsi(series_args[0], int_args[0])
    if fname == "MACD":
        return _macd(series_args[0], int_args[0], int_args[1])
    if fname == "KDJ":
        return _kdj(series_args[0], series_args[1], series_args[2], int_args[0])
    if fname == "EMA":
        # span 语义与 MACD 内部一致（adjust=False 递推式）
        return series_args[0].ewm(span=int_args[0], adjust=False).mean()
    if fname == "SUM":
        return series_args[0].rolling(int_args[0]).sum()
    if fname == "MAX":
        return series_args[0].rolling(int_args[0]).max()
    if fname == "MIN":
        return series_args[0].rolling(int_args[0]).min()
    if fname == "DELTA":
        return series_args[0].diff(int_args[0])
    if fname == "CORR":
        return series_args[0].rolling(int_args[0]).corr(series_args[1])
    if fname == "ABS":
        return series_args[0].abs()
    if fname == "LOG":
        # 对数变换：非正值产出 NaN/-inf，交给下游 cs 算子与分析链路处理（价格恒正，正常数据不触发）
        return np.log(series_args[0].where(series_args[0] > 0))
    if fname == "SIGN":
        return np.sign(series_args[0])
    return _boll_pctb(series_args[0], int_args[0], float(int_args[1]))


# 截面算子：在每个时间点跨品种变换（参数为 1 个序列表达式，0 个整数窗口参数）
_CS_FUNCS = {"cs_rank", "cs_zscore"}
_CS_ARITY = (1, 0)


def _cs_rank(wide: pd.DataFrame) -> pd.DataFrame:
    """逐时间点截面百分位排名（pandas pct rank：n 个品种最低 1/n、最高 1.0；单品种=1.0）。"""
    return wide.rank(axis=1, pct=True)


def _cs_zscore(wide: pd.DataFrame) -> pd.DataFrame:
    """逐时间点截面 Z-score（ddof=1）；单品种或截面无离散度时为 NaN。

    无离散度按相对极差判定（max-min ≤ 1e-12·max|x|），避免浮点求和误差
    （三值即使 bit 相同，x-mean 也可能是 ~1e-16）导致常数截面算出随机 z 值。
    """
    scale = wide.abs().max(axis=1).clip(lower=np.finfo(float).tiny)
    flat = (wide.max(axis=1) - wide.min(axis=1)) <= 1e-12 * scale
    std = wide.std(axis=1).where(~flat).replace(0.0, np.nan)
    return wide.sub(wide.mean(axis=1), axis=0).div(std, axis=0)


def _contains_cs(tree: ast.AST) -> bool:
    """AST 是否包含任意截面算子调用。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _CS_FUNCS:
            return True
    return False


def _eval_panel(node: ast.AST, envs: dict[str, dict]) -> pd.Series | float:
    """面板级递归求值，支持跨品种截面算子，返回 MultiIndex(datetime,symbol) Series 或标量。

    - Name/BinOp/UnaryOp/普通时序 Call：在每个品种的 env 上求值后拼回 MultiIndex；
      时序函数（MA/RSI…）按品种分组，不跨品种边界；
    - cs_rank/cs_zscore：参数子树先面板求值 → 宽表 → 逐时间点截面变换 → 回长表。
    """
    if isinstance(node, ast.Expression):
        return _eval_panel(node.body, envs)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in next(iter(envs.values())):
            raise FactorExpressionError(f"未知因子/列: {node.id}")
        pieces = []
        for symbol, env in envs.items():
            s = env[node.id]
            s = s.copy()
            s.index = pd.MultiIndex.from_arrays([s.index, [symbol] * len(s)], names=["datetime", "symbol"])
            pieces.append(s)
        return pd.concat(pieces).sort_index()
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return _BINOPS[type(node.op)](_eval_panel(node.left, envs), _eval_panel(node.right, envs))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval_panel(node.operand, envs))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fname = node.func.id

        if fname in _CS_FUNCS:
            if len(node.args) != 1:
                raise FactorExpressionError(f"{fname} 只接受 1 个序列表达式参数")
            inner = _eval_panel(node.args[0], envs)
            if not isinstance(inner, pd.Series):
                raise FactorExpressionError(f"{fname} 的参数必须是按时间对齐的序列表达式")
            wide = inner.unstack(level=1)
            transformed = _cs_rank(wide) if fname == "cs_rank" else _cs_zscore(wide)
            return transformed.stack().sort_index()

        if fname in _FUNC_ARITY:
            n_series, n_int = _FUNC_ARITY[fname]
            if len(node.args) != n_series + n_int:
                raise FactorExpressionError(f"{fname} 参数个数错误")
            int_args = [_const_int(a) for a in node.args[n_series:]]
            # 序列参数面板求值；再按品种分组各自应用时序函数（不跨品种）
            series_args = [_eval_panel(a, envs) for a in node.args[:n_series]]
            if not all(isinstance(a, pd.Series) for a in series_args):
                raise FactorExpressionError(f"{fname} 的序列参数必须是列字段或序列表达式")
            symbols = list(envs)
            pieces = []
            for symbol in symbols:
                single = [a.xs(symbol, level=1) for a in series_args]
                out = _apply_ts(fname, single, int_args)
                out = out.copy()
                out.index = pd.MultiIndex.from_arrays([out.index, [symbol] * len(out)], names=["datetime", "symbol"])
                pieces.append(out)
            return pd.concat(pieces).sort_index()

    raise FactorExpressionError(
        "表达式含不被允许的语法（仅支持列字段、Ref/MA/Std/RSI/MACD/KDJ/BBANDS/EMA/SUM/MAX/MIN/DELTA/CORR/ABS/LOG/SIGN、"
        "cs_rank/cs_zscore、四则运算）"
    )


def _eval(node: ast.AST, env: dict) -> pd.Series | float:
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return _BINOPS[type(node.op)](_eval(node.left, env), _eval(node.right, env))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand, env))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in (_FUNC_ARITY.keys() | _CS_FUNCS)
    ):
        fname = node.func.id
        n_series, n_int = _CS_ARITY if fname in _CS_FUNCS else _FUNC_ARITY[fname]
        if len(node.args) != n_series + n_int:
            raise FactorExpressionError(f"{fname} 参数个数错误")
        series_args = [_eval(a, env) for a in node.args[:n_series]]

        # 单品种下的截面算子：cs_rank 只有一个标的，恒为 1.0；cs_zscore 无法截面标准化，为 NaN
        if fname in _CS_FUNCS:
            if not series_args or not isinstance(series_args[0], pd.Series):
                raise FactorExpressionError(f"{fname} 的参数必须是列字段或序列表达式")
            base = series_args[0]
            return (
                pd.Series(1.0, index=base.index, dtype=float)
                if fname == "cs_rank"
                else pd.Series(np.nan, index=base.index, dtype=float)
            )

        if not all(isinstance(a, pd.Series) for a in series_args):
            raise FactorExpressionError(f"{fname} 的序列参数必须是列字段")
        int_args = [_const_int(a) for a in node.args[n_series:]]
        return _apply_ts(fname, series_args, int_args)
    raise FactorExpressionError(
        "表达式含不被允许的语法（仅支持列字段、Ref/MA/Std/RSI/MACD/KDJ/BBANDS/EMA/SUM/MAX/MIN/DELTA/CORR/ABS/LOG/SIGN、四则运算）"
    )


def _column_env(df: pd.DataFrame) -> dict:
    # 不同下载源列不全：旧采集 / 股票 / 期货的 parquet 没有 quote_volume
    # （provider 按 footer schema 投影，缺列直接被丢掉）。缺列时用
    # volume*close 合成成交额，vwap 随之退化为 close——比整个表达式
    # KeyError 更好，且与 sandbox.with_derived_columns 的口径一致。
    quote_volume = df["quote_volume"] if "quote_volume" in df.columns else df["volume"] * df["close"]
    return {
        "open": df["open"],
        "high": df["high"],
        "low": df["low"],
        "close": df["close"],
        "volume": df["volume"],
        "quote_volume": quote_volume,
        "vwap": quote_volume / df["volume"],
        "amount": df["volume"] * df["close"],
        # 真实波幅 True Range：max(高-低, |高-昨收|, |低-昨收|)，ATR 的原料；首行昨收为 NaN → tr 为 NaN
        "tr": np.maximum(
            np.maximum(df["high"] - df["low"], (df["high"] - df["close"].shift(1)).abs()),
            (df["low"] - df["close"].shift(1)).abs(),
        ),
    }


def evaluate_expression(expression: str, df: pd.DataFrame) -> pd.Series:
    """安全求值一个因子表达式。"""
    if not expression or not expression.strip():
        raise FactorExpressionError("表达式为空")
    expr = expression.strip()
    if "$" in expr:
        raise FactorExpressionError("不支持 $ 前缀，请直接使用列名（如 close）")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise FactorExpressionError(f"表达式语法错误: {e}") from e
    result = _eval(tree, _column_env(df))
    if not isinstance(result, pd.Series):
        raise FactorExpressionError("表达式必须返回按时间对齐的序列，而非标量")
    result.name = None
    return result


def evaluate_factor(name: str, df: pd.DataFrame, custom: dict[str, str] | None = None) -> pd.Series:
    """按因子名计算内置或自定义因子（输入单品种原始 K 线 DataFrame）。"""
    meta = FACTOR_META.get(name)
    if meta is not None:
        if not meta["supported"]:
            raise FactorExpressionError(
                f"因子 {name} 依赖行情外数据源（财务/情绪/宏观/另类），当前加密行情数据源不支持"
            )
        return evaluate_expression(meta["expression"], df)
    custom = custom or {}
    if name in custom:
        return evaluate_expression(custom[name], df)
    raise FactorExpressionError(f"未知因子: {name}")


# ---------------- parquet 取数与面板 ----------------


def _timestamps_to_datetime(ts: pd.Series) -> pd.Series:
    """把整数时间戳列转为 datetime64[ns] Series，按数值量级自适应 ns/us/ms/s。

    Binance 等源落盘的 K 线时间戳实测为微秒（int64），而 pd.to_datetime 对
    整数默认按纳秒解析，会把日期错位到 1970 年。不同下载源单位不一，故用整列
    最大绝对值的量级推断单位，再统一转回纳秒；列本身已是日期类型时走默认解析。
    """
    numeric = pd.to_numeric(ts, errors="coerce")
    if numeric.notna().any():
        magnitude = float(numeric.abs().max())
        if magnitude >= 1e17:
            unit = "ns"
        elif magnitude >= 1e14:
            unit = "us"
        elif magnitude >= 1e11:
            unit = "ms"
        else:
            unit = "s"
        return pd.to_datetime(numeric, unit=unit, errors="coerce").astype("datetime64[ns]")
    return pd.to_datetime(ts, errors="coerce").astype("datetime64[ns]")


_CRYPTO_ASSET_CLASS = "crypto"


def _kline_target(entry: str, candle_type: str) -> tuple[str, str, str, str | None]:
    """标的入口 → (面板键, raw symbol, 市场口径, Venue)。

    完整 ``SYMBOL.VENUE`` 走统一身份：面板键保持 ID，spot/future 由 ``-PERP``
    后缀决定，读盘按 Venue 分区定位，跨 Venue 同名代码不再歧义；
    历史 raw 入口保持原行为：键=raw、市场口径取请求的 ``candle_type``、
    Venue 交给读取端按唯一性判定。

    ponytail: 非加密 ID 直接拒绝——因子沙箱吃的是加密 OHLCV 列，股票/期货
    要等行情适配器和列口径一起接进来，别在这里用加密目录去猜。
    """
    text = str(entry or "").strip()
    if not text:
        raise FactorExpressionError("标的不能为空")
    if "." not in text:
        return text, text, candle_type, None
    try:
        compact, venue, instrument_class = crypto_identity(text)
        asset_class = infer_asset_class(venue)
    except (ValueError, MarketSelectionError) as exc:
        raise FactorExpressionError(f"标的 {text} 无法解析: {exc}") from None
    if asset_class != _CRYPTO_ASSET_CLASS:
        raise FactorExpressionError(f"因子研究当前只支持加密标的，收到 {text}")
    return str(InstrumentId(text)), compact, "spot" if instrument_class == "spot" else "future", venue


def load_raw_ohlcv(
    symbols: list[str],
    interval: str,
    candle_type: str,
    start: str | None,
    end: str | None,
    provider: ParquetDataProvider | None = None,
) -> dict[str, pd.DataFrame]:
    """读取多品种原始 K 线（每个标的读盘一次，供多因子复用）。

    ``symbols`` 每项可以是完整 ``SYMBOL.VENUE``（推荐）或历史 raw compact 代码；
    完整 ID 的 spot/future 由自身决定，此时请求的 ``candle_type`` 只对 raw 项生效。
    """
    provider = provider or ParquetDataProvider()
    raw_map: dict[str, pd.DataFrame] = {}
    for entry in symbols:
        key, raw_symbol, target_candle_type, venue = _kline_target(entry, candle_type)
        extra = {"venue": venue} if venue else {}
        raw = provider.get_kline_data(
            raw_symbol, interval, target_candle_type, start, end, columns=_KLINE_COLUMNS, **extra
        )
        if not raw.empty:
            raw_map[key] = raw
    if not raw_map:
        raise FactorExpressionError("所选品种在该周期/时间范围内无可用数据")
    return raw_map


def factor_panel_from_raw(
    name: str, raw_map: dict[str, pd.DataFrame], custom: dict[str, str] | None = None
) -> pd.Series:
    """从已读入的多品种 K 线计算因子，返回 MultiIndex(datetime, symbol) Series。

    自定义表达式含 cs_rank/cs_zscore 截面算子时走面板级递归（跨品种）；
    其余表达式（内置因子、纯时序/算术）走逐品种路径，行为不变。
    """
    expr = None
    if name not in FACTOR_META:
        custom = custom or {}
        if name in custom:
            expr = custom[name].strip()
        else:
            raise FactorExpressionError(f"未知因子: {name}")

    if expr is not None:
        try:
            tree = ast.parse(expr, mode="eval")
        except SyntaxError as e:
            raise FactorExpressionError(f"表达式语法错误: {e}") from e
        if _contains_cs(tree):
            # 面板 env 的列索引统一为真实 DatetimeIndex，保证与 close_panel_from_raw 对齐
            # （raw 的行索引是 RangeIndex，timestamp 在列中；不转换会导致 concat 后全 NaN）
            envs: dict[str, dict] = {}
            for symbol, raw in raw_map.items():
                env = _column_env(raw)
                dt_index = pd.DatetimeIndex(_timestamps_to_datetime(raw["timestamp"]))
                # copy 后重设索引，避免原地修改 LRU 缓存返回的 raw 列
                envs[symbol] = {k: v.copy() for k, v in env.items()}
                for col in envs[symbol].values():
                    col.index = dt_index
            panel = _eval_panel(tree, envs)
            if not isinstance(panel, pd.Series):
                raise FactorExpressionError("表达式必须返回按时间对齐的序列，而非标量")
            panel = panel.sort_index()
            panel.name = name
            return panel

    series_list = []
    for symbol, raw in raw_map.items():
        s = evaluate_factor(name, raw, custom)
        s.index = pd.MultiIndex.from_arrays(
            [_timestamps_to_datetime(raw["timestamp"]).values, [symbol] * len(raw)],
            names=["datetime", "symbol"],
        )
        series_list.append(s)
    panel = pd.concat(series_list).sort_index()
    panel.name = name
    return panel


def load_factor_panel(
    symbols: list[str],
    interval: str,
    candle_type: str,
    start: str | None,
    end: str | None,
    factor_name: str,
    custom_expressions: dict[str, str] | None = None,
    provider: ParquetDataProvider | None = None,
) -> pd.Series:
    """读盘 + 计算单因子面板。"""
    raw_map = load_raw_ohlcv(symbols, interval, candle_type, start, end, provider)
    return factor_panel_from_raw(factor_name, raw_map, custom_expressions)


def close_panel_from_raw(raw_map: dict[str, pd.DataFrame]) -> pd.Series:
    """从已读入的多品种 K 线构造收盘价 MultiIndex(datetime, symbol) 面板。"""
    series_list = []
    for symbol, raw in raw_map.items():
        s = raw["close"].copy()
        s.index = pd.MultiIndex.from_arrays(
            [_timestamps_to_datetime(raw["timestamp"]).values, [symbol] * len(raw)],
            names=["datetime", "symbol"],
        )
        series_list.append(s)
    panel = pd.concat(series_list).sort_index()
    panel.name = "close"
    return panel


def load_close_panel(
    symbols: list[str],
    interval: str,
    candle_type: str,
    start: str | None,
    end: str | None,
    provider: ParquetDataProvider | None = None,
) -> pd.Series:
    """读取多品种收盘价面板（与因子面板同索引约定）。"""
    raw_map = load_raw_ohlcv(symbols, interval, candle_type, start, end, provider)
    return close_panel_from_raw(raw_map)
