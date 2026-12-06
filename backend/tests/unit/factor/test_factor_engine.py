# 因子引擎单测：全部用合成 OHLCV，不依赖真实 parquet。
import numpy as np
import pandas as pd
import pytest

from factor.engine import (
    FACTOR_META,
    UNSUPPORTED_FACTORS,
    FactorExpressionError,
    _timestamps_to_datetime,
    evaluate_expression,
    evaluate_factor,
    load_factor_panel,
)


def _synth_df(n: int = 80, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    return pd.DataFrame(
        {
            "open": close + rng.normal(0, 0.2, n),
            "high": close + abs(rng.normal(0.5, 0.3, n)),
            "low": close - abs(rng.normal(0.5, 0.3, n)),
            "close": close,
            "volume": rng.uniform(100, 1000, n),
            "quote_volume": close * rng.uniform(100, 1000, n),
            "timestamp": np.arange(n, dtype="int64") * 3_600_000_000_000,
        }
    )


def test_builtin_meta_complete_and_unsupported():
    assert len(FACTOR_META) == 57
    assert UNSUPPORTED_FACTORS == {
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
    for _name, meta in FACTOR_META.items():
        assert {"category", "label", "expression", "supported"} <= set(meta)
        if meta["supported"]:
            assert meta["expression"].strip()
        assert "$" not in meta["expression"]  # 表达式只允许裸列名，不允许 $ 前缀
    # UNSUPPORTED_FACTORS 与 supported=False 必须一一对应，防止只改一处造成漂移
    meta_unsupported = {name for name, meta in FACTOR_META.items() if not meta["supported"]}
    assert meta_unsupported == UNSUPPORTED_FACTORS


def test_price_and_amount():
    df = _synth_df()
    pd.testing.assert_series_equal(evaluate_factor("close", df), df["close"], check_names=False)
    pd.testing.assert_series_equal(evaluate_factor("amount", df), df["volume"] * df["close"], check_names=False)
    pd.testing.assert_series_equal(evaluate_factor("vwap", df), df["quote_volume"] / df["volume"], check_names=False)


def test_momentum_and_ma_and_std():
    df = _synth_df()
    pd.testing.assert_series_equal(
        evaluate_factor("momentum_5d", df), df["close"] / df["close"].shift(5) - 1, check_names=False
    )
    assert evaluate_factor("ma_20d", df).iloc[:19].isna().all()
    assert evaluate_factor("volatility_20d", df).iloc[:19].isna().all()


def test_rsi_range_and_bollinger():
    df = _synth_df(300)
    rsi = evaluate_factor("rsi_14d", df).dropna()
    assert ((rsi >= 0) & (rsi <= 100)).all()
    assert evaluate_factor("bollinger", df).iloc[:19].isna().all()


def test_macd_kdj_return_series():
    df = _synth_df(80)
    assert isinstance(evaluate_factor("macd", df), pd.Series)
    assert isinstance(evaluate_factor("kdj", df), pd.Series)


# ---------------------------------------------------------------------------
# 2026-12 因子增补批次：新函数与全部新增因子的数值级验证（对照 pandas 直算口径）
# ---------------------------------------------------------------------------


def test_new_ts_functions_match_pandas():
    df = _synth_df(120)
    pd.testing.assert_series_equal(
        evaluate_expression("EMA(close, 12)", df), df["close"].ewm(span=12, adjust=False).mean(), check_names=False
    )
    pd.testing.assert_series_equal(
        evaluate_expression("SUM(volume, 10)", df), df["volume"].rolling(10).sum(), check_names=False
    )
    pd.testing.assert_series_equal(
        evaluate_expression("MAX(high, 14)", df), df["high"].rolling(14).max(), check_names=False
    )
    pd.testing.assert_series_equal(
        evaluate_expression("MIN(low, 14)", df), df["low"].rolling(14).min(), check_names=False
    )
    pd.testing.assert_series_equal(evaluate_expression("DELTA(close, 5)", df), df["close"].diff(5), check_names=False)
    pd.testing.assert_series_equal(
        evaluate_expression("CORR(close, volume, 20)", df),
        df["close"].rolling(20).corr(df["volume"]),
        check_names=False,
    )
    pd.testing.assert_series_equal(
        evaluate_expression("ABS(close - open)", df), (df["close"] - df["open"]).abs(), check_names=False
    )
    pd.testing.assert_series_equal(evaluate_expression("LOG(close)", df), np.log(df["close"]), check_names=False)
    pd.testing.assert_series_equal(
        evaluate_expression("SIGN(close - open)", df), np.sign(df["close"] - df["open"]), check_names=False
    )


def test_volatility_batch():  # 波动率批次：hv / atr / 振幅 / 期限结构
    df = _synth_df(200)
    prev = df["close"].shift(1)
    # skipna=False 与引擎 np.maximum 口径一致：首根无昨收，TR 必须为 NaN 而非退化为高-低
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(
        axis=1, skipna=False
    )
    logret = np.log(df["close"] / prev)
    pd.testing.assert_series_equal(evaluate_factor("atr_14", df), tr.rolling(14).mean(), check_names=False)
    pd.testing.assert_series_equal(
        evaluate_factor("atr_ratio_14", df), tr.rolling(14).mean() / df["close"], check_names=False
    )
    pd.testing.assert_series_equal(evaluate_factor("hv_20", df), logret.rolling(20).std(), check_names=False)
    pd.testing.assert_series_equal(evaluate_factor("hv_60", df), logret.rolling(60).std(), check_names=False)
    pd.testing.assert_series_equal(
        evaluate_factor("amplitude_20", df),
        df["high"].rolling(20).max() / df["low"].rolling(20).min() - 1,
        check_names=False,
    )
    term = logret.rolling(20).std() / (logret.rolling(60).std() + 1e-9)
    pd.testing.assert_series_equal(evaluate_factor("vol_term_20_60", df), term, check_names=False)


def test_momentum_batch():  # 动量批次：波动率调整 / 高点距离 / 加速度 / 路径平滑度
    df = _synth_df(150)
    logret = np.log(df["close"] / df["close"].shift(1))
    adj = (df["close"] / df["close"].shift(20) - 1) / (logret.rolling(20).std() + 1e-9)
    pd.testing.assert_series_equal(evaluate_factor("vol_adj_mom_20", df), adj, check_names=False)
    pd.testing.assert_series_equal(
        evaluate_factor("dist_high_60", df), df["close"] / df["high"].rolling(60).max() - 1, check_names=False
    )
    accel = df["close"] / df["close"].shift(5) - df["close"].shift(5) / df["close"].shift(10)
    pd.testing.assert_series_equal(evaluate_factor("mom_accel_20", df), accel, check_names=False)
    path = (df["close"] / df["close"].shift(20) - 1) / (
        (df["close"] / df["close"].shift(1) - 1).abs().rolling(20).mean() + 1e-9
    )
    pd.testing.assert_series_equal(evaluate_factor("mom_path_20", df), path, check_names=False)


def test_volume_price_batch():  # 量价批次：量价相关 / OBV / ILLIQ / 量能波动 / 均价偏离 / 上涨量占比
    df = _synth_df(150)
    ret = df["close"] / df["close"].shift(1) - 1
    sig = np.sign(df["close"] - df["close"].shift(1))
    pd.testing.assert_series_equal(
        evaluate_factor("pv_corr_20", df), df["close"].rolling(20).corr(df["volume"]), check_names=False
    )
    pd.testing.assert_series_equal(
        evaluate_factor("obv_20", df), (sig * df["volume"]).rolling(20).sum(), check_names=False
    )
    pd.testing.assert_series_equal(
        evaluate_factor("illiq_20", df),
        (ret.abs() / (df["volume"] * df["close"])).rolling(20).mean(),
        check_names=False,
    )
    pd.testing.assert_series_equal(
        evaluate_factor("vol_cv_20", df),
        df["volume"].rolling(20).std() / (df["volume"].rolling(20).mean() + 1e-9),
        check_names=False,
    )
    pd.testing.assert_series_equal(
        evaluate_factor("close_vwap_dev", df), df["close"] / (df["quote_volume"] / df["volume"]) - 1, check_names=False
    )
    up_vol = ((sig + 1) / 2 * df["volume"]).rolling(26).mean()
    pd.testing.assert_series_equal(
        evaluate_factor("vol_up_ratio_26", df), up_vol / df["volume"].rolling(26).mean(), check_names=False
    )


def test_technical_batch():  # 技术批次：BIAS / WR / PSY / 区间位置 / 短周期 RSI
    df = _synth_df(150)
    pd.testing.assert_series_equal(
        evaluate_factor("bias_6", df), df["close"] / df["close"].rolling(6).mean() - 1, check_names=False
    )
    pd.testing.assert_series_equal(
        evaluate_factor("bias_20", df), df["close"] / df["close"].rolling(20).mean() - 1, check_names=False
    )
    hi, lo = df["high"].rolling(14).max(), df["low"].rolling(14).min()
    pd.testing.assert_series_equal(
        evaluate_factor("wr_14", df), (hi - df["close"]) / (hi - lo + 1e-9), check_names=False
    )
    psy = ((np.sign(df["close"] - df["close"].shift(1)) + 1) / 2).rolling(20).mean()
    pd.testing.assert_series_equal(evaluate_factor("psy_20", df), psy, check_names=False)
    hi20, lo20 = df["high"].rolling(20).max(), df["low"].rolling(20).min()
    pd.testing.assert_series_equal(
        evaluate_factor("close_pos_20", df), (df["close"] - lo20) / (hi20 - lo20 + 1e-9), check_names=False
    )
    rsi6 = evaluate_factor("rsi_6", df).dropna()
    assert len(rsi6) > 0 and ((rsi6 >= 0) & (rsi6 <= 100)).all()


def test_new_batch_categories():  # 新批次因子归属类别核对（与文档因子库清单一致）
    expected = {
        "hv_20": "volatility",
        "hv_60": "volatility",
        "atr_14": "volatility",
        "atr_ratio_14": "volatility",
        "amplitude_20": "volatility",
        "vol_term_20_60": "volatility",
        "vol_adj_mom_20": "momentum",
        "dist_high_60": "momentum",
        "mom_accel_20": "momentum",
        "mom_path_20": "momentum",
        "pv_corr_20": "volume_price",
        "obv_20": "volume_price",
        "illiq_20": "volume_price",
        "vol_cv_20": "volume_price",
        "close_vwap_dev": "volume_price",
        "vol_up_ratio_26": "volume_price",
        "bias_6": "technical",
        "bias_20": "technical",
        "wr_14": "technical",
        "psy_20": "technical",
        "close_pos_20": "technical",
        "rsi_6": "technical",
        "funding_premium": "sentiment",
        "margin_balance": "sentiment",
        "market_breadth": "macro",
        "social_buzz": "alternative",
    }
    for name, cat in expected.items():
        assert FACTOR_META[name]["category"] == cat
    supported = [n for n, m in FACTOR_META.items() if m["supported"]]
    assert len(supported) == 48


def test_all_supported_builtin_factors_end_to_end():
    # 全量内置因子冒烟：每个因子都能在合成数据上求值，尾部（窗口已滚满）无 NaN、全程无 inf。
    # 新增因子表达式里任何拼写/窗口错误都会在这里暴露。
    df = _synth_df(300)
    for name, meta in FACTOR_META.items():
        if not meta["supported"]:
            continue
        out = evaluate_factor(name, df)
        assert isinstance(out, pd.Series), name
        assert not np.isinf(out.dropna()).any(), name
        assert out.tail(10).notna().all(), name


@pytest.mark.parametrize("name", ["pe", "funding_premium", "market_breadth", "social_buzz"])
def test_unsupported_factor_raises(name):
    # 情绪/宏观/另类占位因子与基本面因子走同一兜底报错路径
    with pytest.raises(FactorExpressionError):
        evaluate_factor(name, _synth_df())


@pytest.mark.parametrize(
    "expr",
    [
        "close / Ref(close, 5) - 1",
        "MA(close, 10) + Std(close, 10) * 0",
        "(close - open) * volume",
        "RSI(close, 14)",
        "MACD(close, 12, 26)",
        "KDJ(high, low, close, 9)",
        "BBANDS(close, 20, 2)",
        # 2026-12 扩展批次新增函数
        "EMA(close, 12)",
        "SUM(volume, 10)",
        "MAX(high, 14)",
        "MIN(low, 14)",
        "DELTA(close, 5)",
        "CORR(close, volume, 20)",
        "ABS(close - open)",
        "LOG(close)",
        "SIGN(close - open)",
        "MA(tr, 14)",  # tr 派生列
    ],
)
def test_evaluate_expression_accepts(expr):
    df = _synth_df(300)
    assert isinstance(evaluate_expression(expr, df), pd.Series)


@pytest.mark.parametrize(
    "bad",
    [
        "$close",  # $ 前缀：拒绝（只接受裸列名）
        "__import__('os')",  # 拒绝内置名
        "close.open.__class__",  # 拒绝属性访问
        "unknown_col",  # 拒绝未授权列
        "Foo(close, 3)",  # 拒绝未授权函数
        "close +",  # 语法错误
        "Ref(close, close)",  # 窗口必须是整数常量
        "ABS(close, 5)",  # 新函数同样受参数个数校验
        "MAX(close, close)",  # 滚动窗口函数不接受序列窗口
    ],
)
def test_evaluate_expression_rejects(bad):
    with pytest.raises(FactorExpressionError):
        evaluate_expression(bad, _synth_df())


class _FakeProvider:
    def get_kline_data(self, symbol, interval, candle_type, start, end, columns=None):
        return _synth_df(80, seed=abs(hash(symbol)) % 100)


def test_load_factor_panel_multiindex():
    panel = load_factor_panel(
        ["BTCUSDT", "ETHUSDT"],
        "1h",
        "spot",
        None,
        None,
        "momentum_5d",
        {},
        provider=_FakeProvider(),
    )
    assert panel.index.names == ["datetime", "symbol"]
    assert set(panel.index.get_level_values("symbol")) == {"BTCUSDT", "ETHUSDT"}
    assert str(panel.index.get_level_values("datetime").dtype) == "datetime64[ns]"


def test_timestamps_to_datetime_unit_inference():
    # 真实落盘时间戳单位可能是 ns/us/ms/s（实测 Binance K 线为微秒），需按量级还原到同一时刻
    base = pd.Timestamp("2026-07-01 00:00:00")
    ns = int(base.value)
    cases = {
        "ns": [ns, ns + 3_600_000_000_000],
        "us": [ns // 1_000, ns // 1_000 + 3_600_000_000],
        "ms": [ns // 1_000_000, ns // 1_000_000 + 3_600_000],
        "s": [ns // 1_000_000_000, ns // 1_000_000_000 + 3_600],
    }
    for vals in cases.values():
        idx = _timestamps_to_datetime(pd.Series(vals, dtype="int64"))
        assert idx[0] == base
        assert idx[1] == base + pd.Timedelta(hours=1)

    # 已经是 datetime 的列应能原样解析
    idx = _timestamps_to_datetime(pd.Series(pd.to_datetime(["2026-07-01", "2026-07-02"])))
    assert idx[0] == base
