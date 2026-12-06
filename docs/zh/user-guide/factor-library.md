---
title: 因子库
description: 内置因子清单、表达式语言、分析链路与接入规范
---

# 因子库

## 总体链路

```mermaid
flowchart LR
    A[Parquet 行情数据] --> B[ParquetDataProvider 标准化取数]
    B --> C[factor/engine AST 表达式求值]
    C --> D[因子面板 MultiIndex datetime×symbol]
    D --> E[FactorService.analyze IC/IR/分组/单调性/深度审查]
    C --> F[catalog_service.sync_builtins 灌入 factor_catalog 表]
    F --> G[前端因子分析 / LLM 挖掘 / 对比研究]
```

- **唯一真源**：`backend/factor/engine.py` 的 `FACTOR_META` dict。每个因子声明
  `category / label / expression / supported` 四项。
- **DB 为事实源**：服务启动与 CLI 同步时 `sync_builtins` 会把 `FACTOR_META` 全量灌入
  `factor_catalog` 表（kind=builtin，已存在则跳过），新增因子无需任何迁移脚本。
- **分析入口**：`FactorService().analyze(factor_name, symbols, interval, candle_type, start, end)`
  一站式产出 IC 序列、ICIR、分组收益、单调性、覆盖率、换手率、衰减与分位净值。

## 数据输入要求

因子引擎消费 provider 标准化后的 K 线 DataFrame（每品种一份 `raw_map`）：

| 列 | 说明 |
|---|---|
| `timestamp` | 时间戳列，纳秒整数（引擎自动兼容 us/ms/s 量级并转 datetime64[ns]） |
| `open/high/low/close` | 价格列（float） |
| `volume` | 成交量 |
| `vwap` | 成交均价，由 provider 侧提供（缺该列的数据源会自动跳过依赖它的因子） |
| `tr` | 引擎派生列：真实波幅 `max(high-low, |high-prev_close|, |low-prev_close|)`，首根无昨收为 NaN |
| `amount` | 引擎派生列：`volume * close`（近似成交额） |

> 注意：落盘 parquet 是历史原始形态，**不要直接 `pd.read_parquet` 喂给因子引擎**；
> 一律走 `load_raw_ohlcv` / `FactorService`，由 `ParquetDataProvider` 完成 schema 对齐、
> 缺列交集与 LRU 缓存。

## 表达式语言

因子表达式是 Python AST 的白名单子集，禁止任意调用、属性访问与赋值。

### 列字段

`open` `high` `low` `close` `volume` `vwap` `amount` `tr`（派生：TR 真实波幅）

### 时序函数（第 2 参数为窗口 n，须为整数常量）

| 函数 | 语义 |
|---|---|
| `MA(x, n)` / `Std(x, n)` | 滚动均值 / 滚动标准差（样本 std，ddof=1） |
| `Ref(x, n)` / `Delta(x, n)` | n 根前的值 / n 根一阶差分 |
| `MAX(x, n)` / `MIN(x, n)` / `SUM(x, n)` | 滚动最大 / 滚动最小 / 滚动求和 |
| `EMA(x, n)` | 指数移动平均（`ewm(span=n, adjust=False)`） |
| `CORR(x, y, n)` | 两列滚动相关（`rolling(n).corr`） |
| `RSI(x, n)` | Wilder RSI（Wilder 平滑） |
| `MACD(x, fast, slow)` | DIF 线（快慢 EMA 差） |
| `KDJ(h, l, c, n)` | KDJ 的 K 线（RSV 的 EMA 平滑，n 取 9 即经典口径） |
| `BBANDS(x, n, k)` | 布林 %B 指标（`(close-lower)/(upper-lower)`） |

### 一元函数

`ABS(x)` `LOG(x)`（仅正数，非正处为 NaN）`SIGN(x)`

### 截面算子（跨品种，面板级）

`cs_rank(x)` — 截面百分位 rank（0~1）；`cs_zscore(x)` — 截面标准化。
表达式含任一截面算子时走面板级递归求值，其余表达式逐品种独立计算。

### 算术

四则运算（`+ - * /`）与括号；分母为零的防除零项可加 `+ 1e-9`。

## 内置因子清单

共 **57 个**：48 个可用（`supported=True`）+ 9 个占位（`supported=False`，
依赖行情外数据源，分析/计算时抛 `FactorError` 可读提示）。
标记 ✦ 的为 2026-12 增补批次（26 个，其中 22 个可用 + 4 个占位）。

### 量价类 price（7 个）

数据输入：OHLCV + vwap。价格与成交原始量，多为表达式基础件，供组合/embedding 复用。

| 因子 | 展示名 | 表达式 | 逻辑定义 |
|---|---|---|---|
| close | 收盘价 | `close` | 原始收盘价 |
| open | 开盘价 | `open` | 原始开盘价 |
| high | 最高价 | `high` | 原始最高价 |
| low | 最低价 | `low` | 原始最低价 |
| volume | 成交量 | `volume` | 原始成交量 |
| vwap | 成交均价(VWAP) | `vwap` | 当根成交均价 |
| amount | 成交额 | `volume * close` | 近似成交额（量×收） |

### 动量类 momentum（8 个）

数据输入：close（部分用 high）。捕捉趋势方向、加速度与路径质量。

| 因子 | 展示名 | 表达式 | 逻辑定义 |
|---|---|---|---|
| momentum_5d | 动量(5) | `close / Ref(close, 5) - 1` | 5 根区间收益率 |
| momentum_10d | 动量(10) | `close / Ref(close, 10) - 1` | 10 根区间收益率 |
| momentum_20d | 动量(20) | `close / Ref(close, 20) - 1` | 20 根区间收益率 |
| momentum_60d | 动量(60) | `close / Ref(close, 60) - 1` | 60 根区间收益率 |
| vol_adj_mom_20 ✦ | 波动率调整动量(20) | `(close / Ref(close, 20) - 1) / (Std(LOG(close / Ref(close, 1)), 20) + 1e-9)` | 20 根动量除以对数收益波动，即单位风险动量（Sharpe 型） |
| dist_high_60 ✦ | 距区间高点(60) | `close / MAX(high, 60) - 1` | 距 60 根区间最高价的回撤幅度，越接近 0 越接近新高 |
| mom_accel_20 ✦ | 动量加速度(5-10) | `close / Ref(close, 5) - Ref(close, 5) / Ref(close, 10)` | 近 5 根收益减去次近 5 根收益，趋势二阶差分 |
| mom_path_20 ✦ | 动量路径平滑度(20) | `(close / Ref(close, 20) - 1) / (MA(ABS(close / Ref(close, 1) - 1), 20) + 1e-9)` | 净涨幅与日均绝对波动的比值，衡量趋势是否「走一路」 |

### 波动类 volatility（10 个）

数据输入：OHLC + tr 派生列。

| 因子 | 展示名 | 表达式 | 逻辑定义 |
|---|---|---|---|
| volatility_5d | 波动率(5) | `Std(close, 5)` | 价格 5 根标准差 |
| volatility_10d | 波动率(10) | `Std(close, 10)` | 价格 10 根标准差 |
| volatility_20d | 波动率(20) | `Std(close, 20)` | 价格 20 根标准差 |
| volatility_60d | 波动率(60) | `Std(close, 60)` | 价格 60 根标准差 |
| hv_20 ✦ | 历史波动率(20) | `Std(LOG(close / Ref(close, 1)), 20)` | 对数收益 20 根标准差，业内标准年化前口径 |
| hv_60 ✦ | 历史波动率(60) | `Std(LOG(close / Ref(close, 1)), 60)` | 对数收益 60 根标准差（长窗） |
| atr_14 ✦ | 真实波幅ATR(14) | `MA(tr, 14)` | 经典 Wilder 口径的 ATR（14 根 TR 均值） |
| atr_ratio_14 ✦ | ATR相对值(14) | `MA(tr, 14) / close` | ATR 占价比，跨品种可比 |
| amplitude_20 ✦ | 区间振幅(20) | `MAX(high, 20) / MIN(low, 20) - 1` | 20 根内高低点全振幅 |
| vol_term_20_60 ✦ | 波动率期限结构(20/60) | `Std(LOG(close/Ref(close,1)),20) / (Std(LOG(close/Ref(close,1)),60) + 1e-9)` | 短窗波动 / 长窗波动，>1 表示波动放大（事件驱动） |

### 量价交互类 volume_price（9 个）

数据输入：OHLCV + vwap + amount 派生列。流动性与量价背离。

| 因子 | 展示名 | 表达式 | 逻辑定义 |
|---|---|---|---|
| turnover_rate | 量比(20) | `volume / Ref(volume, 20)` | 当前量对 20 根前量的比值 |
| volume_change | 量变(1) | `volume / Ref(volume, 1) - 1` | 相邻两根量的变化率 |
| price_volume | 价量相关 | `(close - open) * volume` | 当根涨跌与量同向放大（资金流近似） |
| pv_corr_20 ✦ | 量价相关性(20) | `CORR(close, volume, 20)` | 20 根内价格与量的滚动相关 |
| obv_20 ✦ | 能量潮OBV(20) | `SUM(SIGN(close - Ref(close, 1)) * volume, 20)` | 20 根带符号成交量累计，量能方向累积 |
| illiq_20 ✦ | Amihud非流动性(20) | `MA(ABS(close / Ref(close, 1) - 1) / amount, 20)` | 单位成交额推动的价格波动，越大越不流动 |
| vol_cv_20 ✦ | 量能波动(20) | `Std(volume, 20) / (MA(volume, 20) + 1e-9)` | 成交量变异系数，量能稳定度 |
| close_vwap_dev ✦ | 均价偏离 | `close / vwap - 1` | 收盘对当根 VWAP 的偏离，日内强弱信号 |
| vol_up_ratio_26 ✦ | 上涨量占比(26) | `MA((SIGN(close - Ref(close, 1)) + 1) / 2 * volume, 26) / MA(volume, 26)` | 26 根内上涨根的成交量占总量比例 |

### 技术类 technical（14 个）

数据输入：OHLC。经典技术指标的因子化表达。

| 因子 | 展示名 | 表达式 | 逻辑定义 |
|---|---|---|---|
| ma_5d | MA(5) | `MA(close, 5)` | 5 根均线 |
| ma_10d | MA(10) | `MA(close, 10)` | 10 根均线 |
| ma_20d | MA(20) | `MA(close, 20)` | 20 根均线 |
| ma_60d | MA(60) | `MA(close, 60)` | 60 根均线 |
| macd | MACD(DIF) | `MACD(close, 12, 26)` | 快慢 EMA 差（DIF 线） |
| rsi_14d | RSI(14) | `RSI(close, 14)` | 经典 Wilder RSI |
| kdj | KDJ-K(9) | `KDJ(high, low, close, 9)` | KDJ 的 K 值 |
| bollinger | 布林%B(20,2) | `BBANDS(close, 20, 2)` | 布林带 %B 位置 |
| bias_6 ✦ | 乖离率BIAS(6) | `close / MA(close, 6) - 1` | 短期乖离率 |
| bias_20 ✦ | 乖离率BIAS(20) | `close / MA(close, 20) - 1` | 中期乖离率 |
| wr_14 ✦ | 威廉WR(14) | `(MAX(high,14) - close) / (MAX(high,14) - MIN(low,14) + 1e-9)` | 14 根区间内收盘位置（0=最高、1=最低） |
| psy_20 ✦ | 心理线PSY(20) | `MA((SIGN(close - Ref(close, 1)) + 1) / 2, 20)` | 20 根内上涨根占比 |
| close_pos_20 ✦ | 价格区间位置(20) | `(close - MIN(low,20)) / (MAX(high,20) - MIN(low,20) + 1e-9)` | 20 根区间内的相对位置（0~1） |
| rsi_6 ✦ | RSI(6) | `RSI(close, 6)` | 短窗 RSI，加密短线常用 |

### 基本面类 fundamental（5 个，占位）

依赖财务数据（A 股场景：季度财报公司因子）。加密行情数据源不支持，分析/计算抛可读错误。

| 因子 | 展示名 | 逻辑定义 | 状态 |
|---|---|---|---|
| pe | 市盈率 | 价格 / EPS | 占位 |
| pb | 市净率 | 价格 / 每股净资产 | 占位 |
| roe | 净资产收益率 | 净利润 / 净资产 | 占位 |
| roa | 总资产收益率 | 净利润 / 总资产 | 占位 |
| profit_growth | 净利润增速 | 净利润同比 | 占位 |

### 情绪类 sentiment（2 个，占位）✦

依赖交易所情绪/杠杆数据（期货资金费率历史、两融余额），当前行情 K 线源不含。

| 因子 | 展示名 | 逻辑定义 | 状态 |
|---|---|---|---|
| funding_premium | 永续资金费率溢价 | 永续资金费率水平与极性，衡量多头拥挤度 | 占位 |
| margin_balance | 两融余额(杠杆资金) | 杠杆资金规模变化，A 股情绪风向标 | 占位 |

### 宏观类 macro（1 个，占位）✦

| 因子 | 展示名 | 逻辑定义 | 状态 |
|---|---|---|---|
| market_breadth | 市场宽度(涨跌家数) | 全市场上涨/下跌家数比，A 股择时常用 | 占位 |

### 另类数据类 alternative（1 个，占位）✦

| 因子 | 展示名 | 逻辑定义 | 状态 |
|---|---|---|---|
| social_buzz | 社媒热度指数 | 社交媒体讨论量/热度，事件驱动情绪 | 占位 |

## 新增因子的分析与验证

新因子栈不需要单独注册：`sync_builtins` 自动灌库后，前端因子分析、因子对比、
LLM 挖掘与 `analyze` 链路即刻可用。

**回测验证标准**（增补批次执行口径，后续新因子沿用）：

1. **面板完整性**：真实 parquet 数据（多品种、>2000 根）逐因子计算，
   尾部 10 根有效率 == 1.00、无 inf、单品种耗时 < 2s；
2. **全链路 analyze**：单品种（时序分位路径）+ 双品种（截面分组路径）各跑代表因子，
   校验 `ic.mean / ic.ir / ic.positive_rate / monotonicity / inspection.coverage` 字段齐备；
3. **口径守卫**：单元测试对每个新表达式函数（EMA/SUM/MAX/MIN/DELTA/CORR/ABS/LOG/SIGN）
   与 pandas 直算结果逐值一致（`tests/unit/factor/test_factor_engine.py`）；
4. **占位因子兜底**：`supported=False` 的因子在 analyze 与 calculate 中抛
   `FactorError`（依赖行情外数据源提示），不静默返回空值。

**增补批次实测**（2026-12-04，15m/future BTCUSDT/ETHUSDT/SOLUSDT/LTCUSDT 共 12,096 行）：
22 个新因子全部通过面板校验（单因子 3.7~7.3ms），analyze 六因子全链路通过，
IC/单调性/覆盖率输出正常（coverage 97%~99.7%，符合 60 窗口因子的早期 NaN 预期）。

## 接入规范：如何新增一个内置因子

1. **定义**：在 `backend/factor/engine.py` 的 `FACTOR_META` 追加条目：
   `name: {"category": "...", "label": "中文名", "expression": "...", "supported": True}`。
   表达式只能引用上文的列字段/函数白名单；类别必须是
   `schemas.EDITABLE_FACTOR_CATEGORIES` 中的一员。
2. **依赖规则**：类别属于 sentiment/macro/alternative/fundamental 且当前无数据源时，
   置 `supported=False` 并同步加入 `UNSUPPORTED_FACTORS` 集合（两处一一对应，有测试守卫）。
3. **新增表达式能力**：需要新的时序函数时在 `_apply_ts` 注册实现 + `_FUNC_ARITY` 声明
   元数，并在两处 `FactorExpressionError` 提示文案补函数名。
4. **灌库**：无需迁移——启动时 `sync_builtins` 自动 seed 新条目（已存在则跳过）。
5. **测试**：`tests/unit/factor/test_factor_engine.py` 中补充表达式计算用例
   （accepts/rejects 参数化或 pandas 对照），并跑 `uv run pytest tests/unit/factor/ -q`。
6. **前端**：新类别才需要动 `frontend/src/pages/factor/factorMeta.ts`（CATEGORY_COLOR、
   EDITABLE_CATEGORIES）与 `i18n/zh-CN.json`、`i18n/en-US.json` 的
   `factor_lib_cat_*` 词条；同类别新增因子前端零改动。

## 注意事项

- **数据量下限**：窗口 n 的因子需要至少 n+1 根数据才能产出非 NaN；`analyze` 要求
  有效行数 ≥ `max(分组数×2, 滚动窗+2, 10)`，短样本会抛「有效数据不足」。
- **防除零约定**：分母可能为零的表达式统一加 `+ 1e-9`（如量能、波动类分母），
  这样才能保证下游 IC 计算不产生 inf/NaN。
- **`fundingRate` 不是情绪因子通道**：它是 DerivAdapter 产出的特征列（回测 data_type），
  与 `funding_premium` 情绪因子无关，混用会双重计费（详见回测文档）。
- **LLM 挖掘边界**：挖掘链路复用同一表达式引擎与目录，占位因子不可作为挖掘种子。
- **自定义表达式**：用户自建因子走 `factor/add` 接口，表达式与内置因子同一求值器；
  只是用 `custom` dict 传入而非查 `FACTOR_META`，优先级高于同名内置因子。
