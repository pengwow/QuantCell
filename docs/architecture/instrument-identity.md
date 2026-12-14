# 统一标的身份：symbol、instrument_id 与 Instrument

本文是 QuantCell 与 axon_quant 的标的命名和数据流基线。上一轮 `StrategyContext.instrument` 只是缺少 venue 的字符串，现已升级为 `instrument_id`；`Instrument` 专指结构化合约规格，不再用作普通字符串字段名。

## 1. 三层模型

| 概念 | 示例 | 责任 |
|---|---|---|
| `raw_symbol` / 协议 `symbol` | `BTCUSDT`、`600000`、`IF2512` | 交易所、数据源或柜台原生代码；只在采集、适配器、REST/WS、原始回报和下单边界使用 |
| `instrument_id` | `BTCUSDT.BINANCE`、`BTCUSDT-PERP.BINANCE`、`600000.XSHG`、`IF2512.CFFEX` | 跨模块唯一身份；用于策略 Context、回测、worker、订单/成交/持仓、参数覆盖、资金费、报告和前端筛选 |
| `Instrument` | spot(base/quote)、swap(base/quote/settle/contract_size)、equity(symbol/currency/lot/t_plus_one)；未来 future/option | 合约规格与能力元数据；包括资产类别、到期日、乘数、tick/lot、币种、保证金、交易时段等。当前 equity 仅用于沪深主板日线回测 |

`InstrumentId` 是 `Symbol + Venue`，不是 `Instrument`。字符串按**最后一个 `.`** 分隔：`BRK.B.XNYS` 的 symbol 是 `BRK.B`，venue 是 `XNYS`。解析器不推断中间点的业务含义，具体市场适配器负责拒绝无意义的 symbol。

加密永续的 canonical symbol 为 `RAW-PERP`，例如 `BTCUSDT-PERP.BINANCE`。`-PERP` 是身份后缀，不是交易所原始代码；反向映射必须同时使用 `raw_symbol` 和市场类型。

## 2. 端到端数据流

```text
Binance / OKX / 股票 / 期货数据源
  │  原始 symbol、exchange、market_type
  ▼
采集与交易适配器（保留 raw_symbol）
  │  显式映射：(venue, raw_symbol, instrument_class) -> instrument_id
  ▼
回测 / worker / 策略 / OMS / 内核（统一 instrument_id）
  │  仅在调用交易所或读原始数据时反查 raw_symbol
  ▼
数据库统一身份列、JSON 结果、API、WebSocket、前端（instrument_id）
```

禁止用 `BTCUSDT`、`BTC/USDT` 或首品种配置作为全局 fallback。参数、持仓、价格、资金费、缓存和同步游标的查找键必须是完整 `instrument_id`；原始数据幂等键仍可使用 `(exchange, raw_symbol, interval, timestamp)`。

## 3. QuantCell 修改矩阵

| 位置 | 当前/目标 | 结论与原因 |
|---|---|---|
| `strategy/base.py`、`strategy/rust_adapter.py` | `instrument` → `instrument_id` | 策略看到的是统一身份；构造时与 config/ctx 同源。旧 `symbol`/`instrument` 构造参数和只读 property 均已删除；纯策略单测的 config 可留空，但进入 Rust 适配器前必须显式提供完整 ID，不默认 BINANCE |
| `backtest/schemas.py::BacktestConfig` | `symbols` → `instrument_ids` | 请求选择的是跨市场合约；池成员在加载时展开为带 venue 的 ID |
| `SymbolMarginSpec` | `symbol` → `instrument_id` | 杠杆/保证金按完整合约归属，spot/perp 或不同 venue 不能共用 |
| `strategy_params_by_symbol`、`params_by_symbol` | `strategy_params_by_instrument`、`params_by_instrument` | 参数覆盖键是统一 ID；旧键只在历史数据迁移器中识别 |
| `selected_symbol`、`skipped_symbols`、报告中的 per-symbol 键 | `selected_instrument_id`、`skipped_instrument_ids`、`*_by_instrument` | 这些是引擎/报告身份，不是交易所请求 |
| `BacktestResult.trades/positions/final_positions/funding` | 统一 `instrument_id` | 成交、持仓、资金费必须跨品种隔离 |
| `Worker.symbols_config`、`SymbolsConfig.symbols` | `instruments_config`、`instrument_ids` | 表达 worker 交易哪些合约；venue 还必须与 worker 的 exchange 一致 |
| worker 价格计划、参考价、启动确认、同步游标 | `by_instrument_id` / `instrument_id` | 防止多品种价格、恢复水位和确认状态串用 |
| `worker_trades.symbol`、`worker_orders.symbol`、`worker_positions.symbol`、`worker_fill_evidence.symbol` | `instrument_id` 列 | 用于跨模块关联和账务查询；迁移时由所属 worker 的 exchange/market_type 补 venue |
| `worker_sync_cursor` 中表示合约的 JSON/字段 | `instrument_id` | 同上；若某游标实际是交易所原始水位，则保留 raw 并明确命名 |
| RL/HPO/研究/共享回测/agent/swarm 的标的配置 | 统一 `instrument_id` | 它们只是回测/策略编排层，不是交易所协议层 |
| 前端回测/worker/报告 URL、类型、表格、筛选 | `instrument_id(s)` | 与 API 一致；交易所原始行情组件的 `symbol` 不改 |
| `collector/db/models.py::CryptoSymbol` | 保留 `symbol`，可新增 `instrument_id` | 这是交易所交易对目录；唯一来源是 exchange + raw symbol |
| `crypto_spot_klines`、`crypto_future_klines`、`stock_klines`、`market_data` | 保留 `symbol`，可新增 `instrument_id` 索引 | 原始行情事实数据；改名会破坏采集幂等、SQL 和已有数据。统一 ID 由 exchange + raw symbol + 市场类别推导 |
| `indicator_alert_rules` | 新增 `instrument_id`，`symbol`/`market_type`/`crypto_type` 降级为派生字段 | 提醒评估要按 venue 取行情（OKX 与永续此前会拉到 Binance 现货价）；旧行留 NULL 不猜 venue，仍按 Binance 现货口径评估并在 UI 标「待迁移」，删旧建新即完成迁移 |
| `task_details.symbol`、采集任务进度、数据池原始资产 | 保留 `symbol` | 描述“某交易所某原始代码”的下载/池成分，不是策略身份 |
| `leverage_brackets.symbol` | 当前保留 raw；跨所使用时新增 venue/instrument_id | 当前唯一键和查询来自交易所规则缓存；只改列名会丢失 venue 语义 |
| `services/instrument_sync.py`、CCXT/axon exchange adapter | 保留/显式 `raw_symbol` | 与交易所接口同步的是原生市场代码 |
| 数据文件路径、下载文件名 | 保留 raw 命名 | 文件是原始采集产物；规范 ID 含 `.`，直接做文件名会引入新的路径/兼容性问题。通过元数据或加载映射关联 |

## 4. axon_quant 修改矩阵

| 位置 | 结论与原因 |
|---|---|
| `axon-core::InstrumentId` | 新增统一 ID 值对象，字符串序列化；与 `Instrument` 规格分离 |
| `portfolio::Position.symbol` | 实际是持仓身份/人类可读键，迁移为 `instrument_id`；`instrument` 结构化规格保留 |
| kernel host positions/last_price/books、funding、frame states | 键迁移为 `instrument_id`；这些 map 被策略、资金费和多品种屏障共同使用 |
| `BacktestRunner`/`PyKernel` 的 `bars_by_symbol`、`states_by_symbol`、`funding_by_symbol` | 改为 `*_by_instrument_id`；PyO3 参数、dict key、文档和测试同步 |
| `add_strategy(..., symbol=)`、RL `symbol=` | 改为 `instrument_id=`；值先解析 ID，再由当前 crypto InstrumentMode 生成交易规格 |
| 订单/成交已有 `instrument_id` | 保持；旧 JSON 的 serde alias 只能用于恢复历史 journal/snapshot，新序列化只写新键 |
| `ExchangeSymbol`、exchange session、Binance/OKX market/order API | 保留原生 symbol；这里改名不会带来跨市场能力，反而破坏协议 |
| `Kline`/`OrderUpdate` 等交易所原始事件 | 保留 raw symbol；进入内核时由映射生成/查找 instrument_id |
| `Instrument::Spot/Swap` | 保留并扩展；它负责 base/quote/settle/contract_size，不能退化成 ID 字符串 |
| paper/live driver 的 `symbols` 配置 | 若表示引擎交易合约列表则改 `instrument_ids`；若直接构造交易所订阅，则在 driver 边界转 raw 后再调用 session |

## 5. 历史数据迁移原则

1. 新 Python 构造函数、API 和前端请求不保留旧 `symbol=`/`instrument=` 别名。
2. 数据库列改名与 JSON 版本迁移只处理“统一身份”字段，不碰采集 raw 数据。
3. 能从所属 worker 的 exchange、market_type 确定 venue/class 的记录自动迁移；独立回测没有来源时，必须提供 `--default-venue` 或逐项映射。
4. 无法映射、同一 raw 在 spot/perp 间有歧义、或映射会产生重复 ID 时，迁移中止并给出表/行/任务 ID；不得默认 BINANCE，不得覆盖原值。
5. 迁移默认 dry-run；正式执行在事务中完成，并核对订单、成交、持仓数量、价格、pnl、fill_id/position_id 和关联数。
6. 历史 journal/snapshot 的读取 alias 仅用于恢复，必须在代码注释中写明存储兼容原因和移除条件。

## 6. 股票与期货接入清单

新增一个市场适配器时，至少提供：

- venue 与交易所代码/MIC 的映射；
- `raw_symbol ↔ instrument_id` 的精确映射，不使用包含匹配或全局 fallback；
- `asset_class`、`instrument_class`（spot/equity/futures/option/swap）；
- 计价/结算币种、价格与数量精度、`price_increment`、`size_increment`、lot size；
- 期货：underlying、expiration、multiplier、margin、settle、交割/最后交易日；
- 股票：币种、lot size、交易时段、交易日历，以及 T+1、涨跌停等市场规则的实现位置；
- 行情时间戳、order/fill/position 的原生代码到统一 ID 的转换；
- 账户、持仓和资金费/保证金的市场语义。

**ID 可解析、可存储和可展示不等于可交易。** 当前加密内核遇到未注册的股票/期货 ID，必须报告缺少对应 Instrument 规格或市场适配器，不能按 BTC/USDT 或加密永续静默撮合。

当前数据源与加密撮合器还有两个已知上限：

- 本地 K 线/采集数据主要按 `raw symbol + interval` 定位，没有 venue 隔离。同一 raw code 同时映射到不同 venue 时，`raw_instrument_map` 和回测启动期会明确拒绝；前端也要求一次回测使用单一 venue。要支持多场所同代码，必须先给数据源增加 venue 维度。
- axon 的结构化 `Instrument` 仍是撮合、保证金和持仓的内部键。`InstrumentRegistry` 会拒绝同一 `Instrument` 规格对应多个完整 ID，避免跨 venue 持仓/价格串号；要支持真正的跨 venue 同规格交易，需要先把撮合器内部键迁移为 `InstrumentId`，而不只是改 Python 请求字段。
- 签名 REST 的成交/持仓回报仍只有交易所 raw `symbol`，没有独立 venue 字段。`LiveTradeSync` 构造时通过 `raw_instrument_map` 检测歧义：同一 raw 映射到多个完整 ID（包括 `BTCUSDT.BINANCE` 与 `BTCUSDT-PERP.BINANCE`）会直接拒绝启动，不再由字典覆盖静默选择。该保护只覆盖当前“单 worker、单 Binance 账户、raw 可唯一映射”的边界；Rust `PositionUpdate` 同样不含 venue，不能据此宣称已支持跨 venue 同 raw 的实时事件归属。下一阶段应在 exchange session/account 事件信封中携带 venue，并把 venue 作为持仓/成交同步键。

## 7. 下一阶段设计

股票、到期期货、合约规格版本、行情 venue 隔离、公司行为/交割、乘数账务和多币种结算的详细方案见 [multi-market-instruments.md](./multi-market-instruments.md)。该文档是实施设计，不代表这些市场已经接入。

## 8. 不采用的做法

- 不全仓把 `symbol` 替换为 `instrument`：这会把交易所协议字段改坏，也会让字符串 ID 与结构化 Instrument 混淆。
- 不把 venue 硬编码为 BINANCE：OKX、传统交易所和多场所共存都要求显式来源。
- 不用 `CFFEX:IF2512` 与 `IF2512.CFFEX` 双格式并存：新代码只接受后者。
- 不通过修改原始 K 线文件或采集表来“完成统一”：统一身份应通过映射与索引获得，原始数据保持可审计。
