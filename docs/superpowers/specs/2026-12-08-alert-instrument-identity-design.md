# 指标提醒身份迁移（阶段 3）设计

> 前置：阶段 1（回测/Worker/研究/Ensemble）、阶段 2（数据采集）已完成。
> 本文同时充当设计与实施计划（阶段 3 范围小，不拆两份）。

## 1. 问题

`indicator_alert_rules` 用 `symbol + market_type + crypto_type` 定位行情：

- `symbol` 是 raw（`BTCUSDT`），无法区分 BINANCE / OKX；
- `market_type` 只到 `crypto`，`crypto_type` 只有 `spot|future`，表达不了 Venue；
- 评估时 `fetch_live_klines` 写死 `ccxt.binance()` 且按现货请求——
  **对永续标的会拉到现货价**，对 OKX 标的会拉到 Binance 同名现货。

结果：提醒规则无法对 OKX 标的或永续合约正确触发。

## 2. 身份模型

与阶段 1/2 一致：`instrument_id = SYMBOL.VENUE` 是唯一身份。

- 新增列 `indicator_alert_rules.instrument_id`（nullable，带索引）。
  旧行留 NULL = 「未迁移」，不猜 Venue；
- `symbol / market_type / crypto_type` **保留并继续写入**，但降级为派生字段：
  `symbol = to_raw_symbol(instrument_id)`、`market_type='crypto'`、
  `crypto_type = swap ? 'future' : 'spot'`。用途只有两个：图表/通知深链回退、
  旧客户端展示。身份判断一律读 `instrument_id`。
- 评估口径：
  - `instrument_id` 非空 → 解析 Venue + 类别，按 Venue 选 ccxt 交易所，
    swap 用 `BTC/USDT:USDT` 形式的合约符号；
  - `instrument_id` 为空（旧规则）→ 保持旧行为（Binance 现货），不静默改写。

## 3. 接口

`POST /api/v1/indicators/alerts`：

- 请求体改收 `instrument_id`（必填），`symbol/market_type/crypto_type` 由服务端派生，
  客户端传了直接 422（`extra="forbid"`）；
- 合法性：标的目录存在 + `active` + `ensure_supported("alert", asset_class, venue, class)`；
- 响应保留 `symbol` 字段（派生）并新增 `instrument_id`，旧列表页不用改也能看。

`PUT /alerts/{id}`：只允许改 `instrument_id`（另加原有非身份字段）；
`symbol/market_type/crypto_type` 不再接受。

`POST /alerts/preview`：请求体与创建同形（`instrument_id`）。

## 4. 能力矩阵

新增 feature `alert`：crypto BINANCE/OKX × spot/swap 为 ready，其余 disabled。
前端复用 `MarketSelectionFields(feature="alert")` + `InstrumentSelect`。

## 5. 前端

- `IndicatorAlertTab`：标的字段换成市场三元组 + `InstrumentSelect`（单选），
  提交 `instrument_id`；列表「标的」列显示 `instrument_id`，旧规则回退 `symbol`
  并打「待迁移」chip；
- 新建规则默认值：图表当前 raw + `SYSTEM_CONFIG.exchange` + 现货拼成 ID
  （用户可在表单里改 Venue/类别）；
- 通知正文用 `instrument_id`，旧规则仍用 `symbol`。

## 6. 不做什么

- 不写存量规则迁移脚本：raw 推不出 Venue，猜错等于把提醒指到别人的行情上。
  列表页无编辑入口，迁移路径是「删除旧规则 → 按新标的重建」（重建后 `instrument_id` 落库）。
- 不支持股票/期货提醒（指标沙箱按加密 OHLCV 口径，且行情源未接）。

## 7. 任务

1. `indicators/models.py` 加 `instrument_id`（nullable + index，复用
   `add_missing_columns` 自动补列）；
2. `alerts_routes.py`：请求/响应契约 + 目录与能力校验 + 派生字段；
3. `alerts.py`：快照带 `instrument_id`、通知正文、旧规则回退；
4. `collector/services/live_klines.py`：按 `instrument_id` 选 Venue 与合约符号；
5. `markets/capabilities.py`：新增 `alert` feature + 测试；
6. 前端 `IndicatorAlertTab` / `IndicatorAlertsModal`；
7. 测试与文档（`docs/testing/pages/chart.md` 或提醒所在页）。

## 8. 验收

- 新建 OKX 永续提醒 → 规则行 `instrument_id=BTCUSDT-PERP.OKX`，评估走 OKX 合约行情；
- 新建 BINANCE 现货提醒 → 走 Binance 现货；
- 旧规则（`instrument_id=NULL`）仍按旧口径触发，列表标「待迁移」，删旧建新即完成迁移；
- 传 `symbol/market_type/crypto_type` → 422；
- 前端 tsc/eslint/vitest/build、后端定向测试、docs 门禁全绿。
