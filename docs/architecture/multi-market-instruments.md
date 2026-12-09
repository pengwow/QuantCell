# 多市场标的与交易语义详细设计：股票、到期期货、加密永续

> 状态：设计草案；“沪深主板普通 A 股日线回测”已于 2026-12-07 完成首轮落地，“CFFEX 股指期货（IF/IH/IC/IM）到期日线回测”已于 2026-12-09 完成首轮闭环（初始仅 IF，同日扩展 IH/IC/IM）；其余市场与实盘能力仍按本文后续阶段推进。
>
> 已实现边界：`600000.XSHG` / `000001.XSHE` 等主板身份与规格、AKShare raw 日线下载/绑定/幂等、交易日完整性与公司行为门禁、axon Equity 的 T+1/整手/禁止 naked short/CNY 现金账、佣金/印花税/过户费、回测 API 与前端结果披露。CFFEX 股指期货已实现 `IF/IH/IC/IM{YYMM}.CFFEX` 精确身份与官方上市/最后交易日、AKShare 官方日线及 settle/pre_settle、dataset/日历门禁、Future 规格与品种乘数（IF/IH=300，IC/IM=200）/0.2 tick/整数手、per_symbol 独立资金池、固定保证金和开/平/平今/交割费、FIFO 今昨仓、每日无负债结算、日终减仓/强平、末日撤单/禁开仓和官方 settle 现金交割，以及 API、详情、HTML 报告和前端配置。**尚未实现**：A 股/股指期货实盘或券商交易、其他股票板块、历史涨跌停/停牌撮合、完整分红送转/配股会计、美股、国债/商品/其他 venue、连续合约和自动换月、共享组合保证金、历史真实费率、盘中/tick 追保强平。`trading_mode=futures` 仍只表示加密永续，不等于到期期货；股指期货使用独立的 `future_specs/future_account` 契约。内部 profile/`market` 标识沿用 `cffex_if`，它现在表示整个 CFFEX 股指期货集合，不代表只支持 IF。

## 1. 现状与必须补齐的能力

### 1.1 已经具备

- API、策略、回测、worker、订单/成交/持仓等外层链路已使用完整 `InstrumentId`，例如 `BTCUSDT-PERP.BINANCE`、`600000.XSHG`、`IF2512.CFFEX`。
- `InstrumentId` 按最后一个 `.` 分隔，能够容纳 `BRK.B.XNYS` 这类 symbol 内部点；venue 不再由 raw 代码猜测。
- axon 的 `InstrumentRegistry` 已支持完整 ID 到结构化 `Instrument`、raw symbol 的显式注册与反查；同 raw 多候选时，单会话反查会拒绝而不是取第一个。
- 加密永续已有资金费事件、结算方式和 `contract_size` 字段；回测支持逐标的资金费表。
- `LiveTradeSync` 已以本 worker 影子账本作为成交/持仓归属锚点，账户级持仓只用于展示富化；raw 映射歧义会在构造时拒绝。

### 1.2 关键缺口

| 缺口 | 当前事实 | 后果 |
|---|---|---|
| `Instrument` 只有 Spot/Swap/Equity | 已增加最小 `EquityInstrument`（symbol/currency/lot/T+1），但尚无期货到期日、期权、美股交易时段等完整规格 | 完整 ID 可解析不等于具备该市场全部交易能力 |
| 乘数未进入完整账务 | `contract_size` 已用于风险 delta/gamma 等指标，但撮合名义价值、保证金和盈亏仍需逐项审计；既有注释明确其尚未完整计入引擎账务 | 不能直接用“价格变动 × 数量”计算期货盈亏 |
| 本地行情缺 venue 维度 | 新 `cn_a_daily_klines` 与 `market_data_datasets` 已含 venue/raw/source 并做唯一绑定；旧 crypto 表与旧 `stock_klines` 仍无完整 venue 维度，且旧股票表不参与 A 股回测 | 旧链路同 raw 跨场所仍可能串数据；新 A 股数据不得回退到旧表 |
| 全局 `trading_mode` 过粗 | 已为 A 股增加 `market=cn_a` + `trading_mode=equity` + CNY/1d/per_symbol 校验；加密 `spot/futures` 语义不变，但尚不是通用多市场能力表单 | 股票、到期期货不能套同一开关 |
| 缺少统一市场日历与公司行为模型 | A 股已实现交易日历覆盖/缺失 bar 校验，以及分红送转/配股“发现或无法验证即拒绝”；尚无统一事件流、自动公司行为会计、到期/交割模型 | 不能把门禁通过表述为已处理公司行为，也不能正确处理其他市场生命周期 |
| 实时事件缺 venue/account 信封 | Rust `PositionUpdate` 等事件主要带 raw symbol；REST 回报也没有独立 venue 字段 | 同 raw 多 venue 时只能拒绝，不能安全自动归属 |
| 单币种资金模型 | 现有回测初始资金和盈亏主要按单一计价/结算币种处理 | 跨市场、多币种组合需要汇率与现金币种台账 |
| 历史对账仍有旧键 | 部分 `reconcile`、组合或旧恢复路径仍以 `Instrument`/`BASE/QUOTE` 为键 | 同 label 的 spot/perp、跨 venue 记录可能碰撞，需逐项收敛到完整 ID |

因此，下一阶段不是“增加几个交易所适配器”，而是把**身份、合约规格、行情来源、交易规则、账务和事件归属**一起升级。

## 2. 设计原则

1. **ID 是身份，Instrument 是规格，raw symbol 是协议编码**。三者不得互相替代。
2. **未知即拒绝**。不能从 `600000`、`IF2512` 或 `BTCUSDT` 猜测市场、币种、乘数和交易日历。
3. **raw 数据保持不可变，身份通过显式映射获得**。不通过改写原始 K 线来“补 venue”。
4. **交易所规则由数据源/适配器注册，并带生效时间**。不得把固定经验值硬编码成所有股票或所有期货的规则。
5. **交易、行情、账户能力分别声明**。能下载日线不等于能实时交易，能交易不等于支持持仓/资金费/交割查询。
6. **账务使用精确十进制**。价格、数量、乘数、费用、资金费和已实现盈亏不使用二进制浮点作为最终账本表示。
7. **先单市场、单币种、可审计，再扩多市场组合**。跨币种、跨场所组合不能靠隐含汇率或默认 venue 拼出来。
8. **失败必须可见且可恢复**。无法归属的事件进入死信/对账异常，不得静默丢弃后继续宣称账务完整。

## 3. 元数据模型

### 3.1 Venue 与 Market

新增独立的 Venue 注册表，而不是把 MIC、交易所品牌和数据源混在一个字符串中：

```text
Venue
- venue: XSHG / XNYS / CFFEX / BINANCE
- mic: XSHG / XNYS / CFFEX（如有）
- display_name
- timezone: Asia/Shanghai / America/New_York
- country_or_region
- default_currency
- adapter_name
- status
```

`BINANCE` 是当前系统使用的 venue 名；是否另设 `BINANCE_USDT_M` 作为账户/市场域，需要由适配器能力表达，不能把 venue 名称悄悄改成数据源名称。现货、USDT-M 永续、币本位合约通过 `market_type`/`account_type` 区分。

### 3.2 Instrument 规格

建议将“稳定身份”和“随时间变化的规格”分开：

```text
InstrumentIdentity
- instrument_id: 600000.XSHG
- venue: XSHG
- raw_symbol: 600000
- instrument_class: equity | future | swap | spot
- underlying: 可选
- status: listed | suspended | delisted | expired
- first_trade_at / last_trade_at
```

```text
InstrumentSpecVersion
- instrument_id
- valid_from / valid_to（或 exchange_rule_version）
- currency: 报价/交易币种
- settlement_currency: 结算币种
- multiplier: 精确十进制，股票/现货通常为 1
- price_increment / quantity_increment
- min_order_qty / max_order_qty
- lot_size / board_lot
- order_types / time_in_force
- margin_mode / leverage_cap
- settlement_type: cash | physical | none
- settlement_cycle: 如 T+1；与“当日买入不可卖”分别建模
- price_limit_rule_id
- calendar_id
- corporate_action_profile
- funding_schedule（Swap）
- expiration / last_trade / delivery（Future）
- source / source_updated_at / fetched_at
```

`valid_from/to` 用于历史回测：2018 年的合约不能使用 2026 年的乘数、保证金或涨跌停规则。交易所只提供当前规则时，必须标记“历史规格未知”，不能伪造完整的时间有效性。

### 3.3 股票扩展字段

股票不是“乘数为 1 的加密现货”，至少还需要：

- 市场与板块：主板、科创板、创业板、北交所等；不同板块的最小申报数量、涨跌幅和准入规则可以不同。
- 交易单位与零股规则：买入单位、卖出时零股是否必须一次性申报。
- 可卖数量：总持仓与 `available_quantity` 分离；A 股 T+1 是股票可卖约束，不等同于资金交收周期。
- 涨跌停：普通股票、ST、新股上市初期、科创板/创业板等规则由 `price_limit_rule_id` 决定；还需处理无涨跌幅时段。
- 交易费用与税费：佣金、印花税、过户费等由费用模型按市场、方向和日期计算，不能混入 Instrument 乘数。
- 公司行为：现金分红、送股、转增、拆并股、配股、停牌、退市。
- 沽空与证券借贷：是否可融券、券源和 locate 属于账户/券商能力，不是股票静态属性。
- 美股等市场的碎股、盘前盘后、PDT、借券能力由相应 adapter/capability 声明。

### 3.4 到期期货扩展字段

以 `IF2512.CFFEX` 为例，至少需要：

- `underlying=IF` 及标的指数来源；
- `expiration_date`、`last_trade_time`、`delivery_date`；
- `multiplier`：指数点到合约名义价值的换算系数；
- `tick_size`、最小/最大下单量、限价与市价单支持范围；
- `margin_ratio` 或分档保证金规则，以及交易所/券商追加保证金口径；
- `settlement_type=cash`，结算币种 CNY；
- 每日无负债结算、结算价、追保、强平和交割规则；
- 到期前禁止开新仓、到期日撤单/平仓/现金交割等生命周期动作。

不同品种的最后交易日、交割日、保证金和手续费不能仅由 `IF2512` 字符串推导。连续主力合约应是**独立的派生行情序列**，不能冒充某个可交易的到期合约 ID；主力切换和移仓必须由策略显式处理。

### 3.5 加密永续字段

保留并完善现有：

- `settle=usd_margin|coin_margin`；
- `contract_size` 与数量单位：张、币或 base 数量；
- 计价、保证金和结算币种；
- funding interval、funding 结算时点、利率/资金费上限；
- mark/index price 来源；
- 杠杆、保证金分档、强平与减仓规则；
- 单向/双向持仓模式及 `position_side`。

当前 `trading_mode=futures` 只能继续解释为“加密永续 Swap 模式”。新 API 应以每个 ID 的 `instrument_class` 为准，不再用一个全局 `futures` 同时决定所有标的的账务和交易规则。

## 4. 注册、映射与能力声明

### 4.1 精确映射键

建议统一映射键：

```text
(venue, market_type/account_type, raw_symbol, instrument_class) -> instrument_id
```

为什么不只使用 `(venue, raw_symbol)`：

- 币安同一 raw `BTCUSDT` 可同时存在现货和 USDT-M 永续；
- 同一 venue 的不同账户域可能有不同合约；
- 股票可能存在同一代码的不同板块或退市历史记录。

交易所请求仍只发送 raw symbol；完整 ID 只在系统内部使用。事件进入系统后，由**事件来源会话**提供 venue、account、market type，再结合 raw symbol 精确反查。

### 4.2 注册时机

1. 启动 worker 或创建回测时，根据 `instrument_ids` 向 InstrumentProvider 请求规格。
2. Provider 可以来自交易所规则缓存、券商查询或经审核的静态元数据包。
3. 注册表校验：ID 唯一、raw 映射无歧义、规格完整、在回测日期内有效、adapter 支持所需能力。
4. 缺少规格或规格冲突时，在创建/启动阶段返回可读错误，不进入撮合后才隐式失败。
5. 回测结果保存本次使用的规格版本、数据来源和调整方式，保证结果可解释、可复现。

### 4.3 能力声明

```text
InstrumentCapabilities
- historical_bars: none | daily | minute | tick
- live_market_data
- order_execution
- account_positions / account_balances
- trade_fills / order_updates
- funding_history
- corporate_actions
- trading_calendar
- expiration_and_delivery
- short_selling
- fractional_quantity
- margin_trading
```

前端和 API 根据能力禁用不支持的入口。例如：

- 只有日线数据时，不允许宣称支持分钟级回测；
- 只有行情和元数据时，允许研究/回测，不显示实盘交易按钮；
- 不支持资金费完整历史时，不得把缺失资金费当成 0 并输出“精确净值”；
- 不支持公司行为时，股票回测必须明确提示“未处理除权除息”，或直接拒绝跨除权日的回测。

## 5. 行情数据与交易日历

### 5.1 数据隔离

为行情增加统一的 `instrument_id`、`venue`、`market_type` 和 `source` 索引。短期可通过独立身份映射表实现，避免一次性重写所有原始表：

```text
market_data_binding
- instrument_id
- venue
- raw_symbol
- market_type
- source
- dataset / table / path
- valid_from / valid_to
- mapping_confidence
```

查询回测数据时必须先由完整 ID 找到唯一数据集。不能再只按 `symbol=BTCUSDT` 跨表、跨目录取第一份数据。

旧 K 线处理原则：

- raw 行情本身保留，不做字符串改写；
- 有权威来源清单（下载目录、交易所、market 类型、采集任务）的，可建立 venue 绑定；
- 无法证明来源的旧数据标记为 `unassigned`，不参与新 ID 回测，更不能默认补 `BINANCE`；
- 需要时重新下载，而不是把猜测的 venue 写入唯一键。

`unique_kline` 也必须纳入 venue/source 维度，或改用独立绑定表加新唯一约束；否则同一时间戳的两所数据仍会互相覆盖。

### 5.2 时间与日历

- 存储和内部事件时间统一为 UTC 纳秒时间戳；同时保留 venue 本地交易日/session 标签。
- 每个 venue 提供 `TradingCalendar`：时区、交易日、开收盘、午休、节假日、临时休市、半日市。
- 回测主循环使用统一优先队列按时间排序，但“某标的是否可交易”由该标的 session 决定。
- 日线、分钟线和 tick 的收盘时间语义必须明确：不能把交易所本地日期简单当作 UTC 日期。
- 非交易时段不制造成交；订单在收盘后进入等待、拒单或下一交易日集合竞价，取决于 adapter 与订单类型。
- 多市场回测不能假设所有 venue 共用 7×24 时间轴，也不能用加密周末 bar 驱动股票策略。

### 5.3 复权与公司行为

股票原始行情与复权行情分开：

- raw 价格用于下单、成交、持仓和真实资金；
- adjusted 价格用于指标、信号和历史收益连续性；
- 保存复权因子、复权方式（前复权/后复权）、因子来源和计算时间；
- 策略请求必须显式声明使用 raw 还是 adjusted，不能在引擎内部暗中切换。

公司行为以事件流进入回测：

```text
CorporateActionEvent
- instrument_id
- ex_date / record_date / pay_date
- type: dividend | split | reverse_split | rights | suspension | delisting
- ratio / cash_amount / currency
- source_version
```

拆股/送转调整持股数量与单位成本，现金分红进入现金账本，配股需要显式认购决策，停牌禁止成交，退市按规则结束持仓。缺失公司行为数据时，跨除权日的收益可能出现虚假暴跌，必须在回测报告中披露数据完整性。

### 5.4 到期期货行情与换月

- 每个到期合约独立绑定行情和规格，不能将 `IF2512` 与 `IF2601` 合并到同一个连续身份。
- 主力连续序列只用于研究信号，必须记录换月规则、换月时间、价差处理和复权方式。
- 回测若交易连续序列，应映射到当时的真实可交易合约；否则只能做研究，不能生成可成交订单。
- 到期日之前的行情、结算价和最后交易日必须按交易所时区处理。

## 6. 撮合、账务与结算

### 6.1 统一持仓与订单键

建议统一为：

```text
account_id + instrument_id + position_side
```

订单、成交、持仓、同步游标、资金费和对账记录均保存完整 `instrument_id`。`raw_symbol` 只保留在交易所回报审计字段中。

同一 worker 可代表一个逻辑策略账户，但真实交易所共享账户下仍需同时使用：

1. `account_id`/API key 标识；
2. worker 与策略的成交归属锚点；
3. `instrument_id`；
4. `position_side`（如适用）。

账户级持仓数量不能直接归给某个 worker；它只能用于富化或对账差异提示。

### 6.2 数量、名义价值与盈亏

先区分三种数量：

- 下单数量；
- 持仓数量；
- 合约张数与 base 数量。

统一换算：

```text
base_quantity = contract_quantity × multiplier
notional = price × base_quantity
```

对股票/现货，`multiplier=1`，但仍需检查 lot、零股和可用持仓。

对线性期货（以计价币种结算）：

```text
价格变动盈亏 = (exit_price - entry_price) × direction × contract_quantity × multiplier
```

对反向/币本位合约，不能套用上述公式，应按结算币种和合约面值重新推导；当前币本位近似账务必须明确标注，不能在未验证时宣称精确。

费用、资金费、已实现盈亏和未实现盈亏分别入账。平仓采用移动加权平均、FIFO 还是指定平仓，应按市场和账户模式确定，并保持回测与 live 一致。

### 6.3 保证金与每日盯市

到期期货和加密永续都需要：

- 初始保证金、维持保证金、可用保证金；
- 杠杆与分档保证金率；
- 未实现盈亏对权益的影响；
- 强平、减仓和追保事件；
- 手续费、资金费、交割结算的独立流水。

到期期货额外执行每日无负债结算：按交易所结算价划转盈亏，而不是只在平仓时一次性计算。回测的日终权益、保证金和强平判断必须使用同一结算价。

### 6.4 现金币种与多币种

短期建议：

- 单个回测只允许一个账户计价/结算币种；
- 跨市场组合若币种不同，必须提供显式 FX 数据和换算规则；
- 现金账本按币种保存，不能把 CNY、USD、USDT 直接相加。

后续多币种组合再增加：

```text
CashBalance(account_id, currency)
FXRate(base_currency, quote_currency, timestamp, source)
```

并定义保证金折算、盈亏折算和报表展示币种。没有 FX 数据时应拒绝跨币种组合回测，而不是使用固定汇率 1。

### 6.5 资金费数据完整性

加密永续的 `fundingRate` 特征列与资金费现金结算是两条通道，不能重复计费：

- `data_type=fundingRate` 作为策略特征时，只提供因子；
- `funding_by_instrument_id` 才用于账务结算；
- 每个 ID 的资金费表按时间排序并校验完整性；
- 启用永续账务但缺少资金费数据时，报告必须标记“资金费不完整”，严格模式下拒绝回测；
- 不允许把缺失时段默认成 0 后输出无警告的精确收益。

## 7. 交易所适配器与实时事件归属

### 7.1 适配器职责

每个市场适配器分为四层，可独立启用：

1. **Metadata**：交易对、合约规格、交易日历、公司行为；
2. **MarketData**：历史/实时行情、raw 与 ID 映射；
3. **Execution**：下单、撤单、改单、订单与成交回报；
4. **Accounting**：余额、持仓、保证金、资金费、结算和交割。

适配器输入输出统一使用完整 ID；只有协议序列化和签名请求层使用 raw symbol。适配器不得把交易所原生枚举直接泄漏到策略层。

### 7.2 实时事件信封

建议所有账户事件包装为：

```text
VenueEventEnvelope
- venue
- account_id
- market_type / account_type
- session_id
- raw_symbol
- instrument_id（能精确映射时）
- event_type
- event_time / exchange_time
- receive_time
- sequence / cursor
- payload
```

`instrument_id` 最好在 adapter/session 入口解析并附上；无法解析时保留 raw 和来源三元组，进入显式异常通道。不能在后续某一层默认填 `BINANCE`。

### 7.3 歧义与异常处理

- 未注册、多个候选、venue 不匹配：事件不进入账本；
- 同 raw 但 market type 不同：由 session 的 market type 消歧；
- 无法证明 worker 归属：不写该 worker 的订单/成交/持仓；
- 持仓快照缺失：本轮跳过归属和收口，不能把 `None` 当空仓；
- 交易所确认空仓：使用 `{}` 收口 OPEN 行；
- 无法归属的事件持久化到 dead-letter/对账异常表，并触发健康状态与告警；
- 影响连续性的游标不得在未处理歧义事件时无提示越过。

不同 venue 的独立 driver/registry 可以继续隔离运行；本设计要解决的是**同一 registry/账户内同 raw 多 venue、以及共享账户事件归属**，不是要求所有 worker 合并成一个全局 registry。

## 8. 回测编排与结果契约

### 8.1 创建回测的校验顺序

1. 校验完整 ID 格式；
2. 加载元数据与 adapter capability；
3. 校验 ID 与账户/交易模式、市场、币种和日期匹配；
4. 校验行情绑定、覆盖率、复权方式、资金费/公司行为/交割数据；
5. 校验策略支持的标的类别与参数覆盖；
6. 构造引擎 Instrument、日历、费用、保证金和结算模型；
7. 冻结本次配置与规格版本后开始执行。

错误应区分：

- 不支持的市场/合约类别；
- 缺少元数据；
- 缺少行情或行情跨越不可用时段；
- 数据 venue 冲突；
- 缺少资金费/公司行为等必要事件；
- 策略或引擎不支持的订单/账务能力。

### 8.2 策略与执行

策略只接收完整 `instrument_id` 和该 ID 的行情、持仓、账户视图。目标仓位、下单、撤单、参数覆盖和风控键均使用完整 ID。

执行前再由 adapter 转换为 raw symbol，并检查：

- 交易时段；
- 可卖/可平数量；
- lot/tick/min notional；
- 涨跌停、停牌、到期状态；
- 保证金与可用资金；
- 是否允许做空、杠杆和 offset。

### 8.3 结果可复现

回测结果除现有指标外，增加：

- 每个 ID 的规格版本、乘数、币种和费用模型；
- 行情来源、数据范围、复权方式和缺失区间；
- 公司行为、资金费、每日结算和交割流水；
- 未处理事件/近似账务警告；
- 期末按币种的现金、持仓和负债；
- 数据完整性与成交假设（bar 成交、滑点、流动性）说明。

结果导出和分享不得把 raw symbol 当作唯一身份；筛选、详情和再次回测都必须保留完整 ID。

## 9. API 与前端调整方向

1. **标的选择器**：按市场、venue、类别筛选，展示名称与完整 ID；选中值始终是 `instrument_id`。已落地共享实现：`GET /markets/catalog` 提供资产类别/Venue/instrument class 与 feature 能力矩阵；前端 `src/market/` 的 `MarketSelectionFields` 负责三元组，交易/研究链路用 `InstrumentSelect`（只产出完整 ID），数据采集/提醒/因子/RL 等 raw 链路用 `RawSymbolSelect`。页面不再各自硬编码交易所或 `market_type` 选项。
2. **动态能力表单**：根据 Instrument 显示交易时段、币种、乘数、到期日、T+1 等；不再由一个全局 `futures` 开关控制全部标的。
3. **数据管理**：显示每个数据集的 venue、source、market type、覆盖区间和映射状态；未绑定数据不能被误选为某 ID。
4. **回测配置**：显示复权方式、资金费完整性、公司行为和到期处理选项；不支持的组合在提交前说明原因。
5. **worker**：创建时校验 venue/account 与 adapter；持仓、订单、成交按完整 ID 展示，同 raw 多 ID 不得合并成一行。
6. **错误提示**：直接展示“缺少 CFFEX 合约规格”“该数据源未按 venue 隔离”“资金费覆盖不完整”等可操作原因。
7. **兼容策略**：新 API 不重新接受裸 symbol。旧请求若需要兼容，只能在明确的迁移/导入入口由用户提供 venue 与映射，不能在普通业务请求中隐式补默认值。

## 10. 分阶段实施与验收

### 阶段 0：身份与安全边界收口

**范围**

- 审计并消除剩余 `BASE/QUOTE`/`Instrument` 旧键的账务、对账和组合路径；
- 为事件信封补 venue/account/market type 的设计接口；
- 建立 raw 歧义、未知事件和无法归属事件的失败用例；
- 将本设计中的“当前不支持”同步到 API 和 UI 提示。

**验收**

- 同 raw 两个 venue、现货/永续同 raw、同 venue 两个 account 的事件不会串仓；
- 未知映射不会默认 BINANCE；
- 现有加密回测、paper/live 回归不退化。

### 阶段 1：Instrument 元数据、数据绑定与乘数账务

**范围**

- 建立 Venue、InstrumentIdentity、InstrumentSpecVersion 和精确 raw 映射；
- 建立行情绑定与来源清单，未归属旧数据不参与新回测；
- 将 `contract_size/multiplier` 纳入名义价值、费用、保证金、盈亏和持仓数量；
- 先覆盖现有加密 Spot/Swap，不引入股票交易规则；
- 增加资金费完整性报告和缺失严格模式。

**验收**

- `BTCUSDT` 现货与永续可在元数据层区分，raw 请求正确；
- 乘数不为 1 的合约有黄金用例：名义价值、手续费、已实现盈亏、保证金和风险指标一致；
- 同一 raw 的两份不同 venue 数据不会被同一回测读取；
- 资金费缺失时报告明确警告，严格模式拒绝。

### 阶段 2：首个股票市场的只读研究与回测

首个市场建议选择数据来源最可靠、公司行为可获得的市场；若优先 A 股，则以 `XSHG`/`XSHE` 为候选，具体由数据源和券商可用性决定。

**范围**

- 股票元数据、lot/tick、交易日历；
- raw/adjusted 行情绑定与复权因子；
- T+1 可卖数量、现货现金账户、涨跌停和停牌的基础规则；
- 现金分红、拆股/送转的基本公司行为；
- 先做历史研究/回测，不接真实股票下单。

**验收**

- `600000.XSHG` 与 `AAPL.XNAS` 这类 ID 不会再落入加密 quote 推断；未注册市场仍明确报错；
- 买入当日卖出被 T+1 拒绝，次日可卖数量正确；
- 100 股、价格 10→11 的毛利为 100（费用另计），乘数不会被错误放大；
- 2:1 拆股后数量翻倍、价格减半，总成本不变且不产生虚假收益；
- 现金分红进入现金账，含分红总收益与价格收益可区分；
- 节假日、半日市和时区用例通过；
- 跨公司行为但缺事件数据时明确拒绝或警告。

### 阶段 3：现金交割的到期期货回测

优先选择金融期货且只支持现金交割，例如 `IF2512.CFFEX`；实物交割商品期货另立阶段。

**范围**

- Future Instrument 变体、到期/最后交易日/交割日；
- 乘数、整数手、保证金、每日结算和现金交割；
- 期货交易日历、到期撤单/禁止开仓/强平或交割流程；
- 主力连续序列与真实合约的映射边界；
- 可选接入只支持行情/交易测试环境的适配器。

**验收**

- `IF2512.CFFEX`、multiplier=300、价格 4000、2 手时，名义价值为 `2,400,000`；4000 买入、4010 卖出的毛利为 `6,000`，手续费另行扣除；
- 每日结算后现金/权益、持仓均价和已实现盈亏符合既定会计口径；
- 到期后不能开新仓，未平仓按规则现金交割；
- 不同到期合约的行情、持仓和订单不串号；
- 保证金不足时不会生成超出账户能力的订单；
- 换月研究不会把连续序列当作可交易合约。

### 阶段 4：实时多 venue、多账户与多币种组合

**范围**

- 所有账户事件携带 venue/account/market type；
- 多 session 注册与精确映射；
- 死信、对账差异、游标连续性和恢复工具；
- 多币种现金账本与显式 FX；
- 在前面回测语义与 testnet/仿真验证完成后，再逐步开放实盘。

**验收**

- 同 raw、多 venue、多账户并发回报可准确归属；
- 断线恢复、重复事件、乱序事件和未知事件不破坏幂等与对账；
- 无 FX 数据的跨币种组合被拒绝；
- 实盘小流量与回测/paper 的订单、成交、费用、资金费和持仓差异可解释。

## 11. 测试与发布门禁

### 11.1 必补测试层级

1. **纯领域单元测试**：ID 解析、raw 映射、Decimal 换算、lot/tick、T+1、日历、公司行为、到期、资金费、保证金。
2. **黄金账务用例**：固定成交价、数量、乘数、费用和结算价，逐笔核对现金、持仓、已实现/未实现盈亏、保证金和权益。
3. **数据完整性测试**：同 raw 跨 venue、重复 unique key、缺口、时区、复权和资金费缺失。
4. **适配器契约测试**：使用交易所原始报文快照验证 raw → ID、事件时间、订单状态和异常码；不依赖实时网络。
5. **集成/API 测试**：创建回测、worker、参数覆盖、详情、导出、分享和筛选均保留完整 ID。
6. **一致性测试**：同一策略和行情在 Python 参考账本、Rust 回测、paper 中得到相同成交与账务结果。
7. **故障注入**：未知 venue、重复事件、乱序、断线、cursor 回退、账户级仓位无法归属。
8. **前端构建与文档门禁**：`bun run build`、`node docs/testing/check-coverage.mjs`，新页面同步验证文档。

### 11.2 发布原则

- 每个 venue/市场独立灰度：元数据只读 → 数据研究 → 回测 → paper/仿真 → 小流量实盘。
- 任何市场只要乘数、结算、公司行为或日历未验证，就不得显示“账务精确”或开放实盘。
- 新能力必须带 capability 开关和明确错误；不通过隐藏降级来维持“看起来能跑”。
- 修改 axon Rust 后，按项目规则执行 `uv sync --frozen --reinstall-package axon-quant`，先跑 `tests/conformance/`，再跑全量相关测试。

## 12. 实施前需要拍板的问题

1. **首个股票市场**：A 股（XSHG/XSHE）、美股（XNYS/XNAS）还是两者只先做元数据/研究？可用历史数据、复权数据和券商接口分别是什么？
2. **首个期货品种**：是否先限定 CFFEX 现金交割金融期货？是否明确不做商品实物交割？
3. **账务口径**：股票分红、期货每日结算、平仓成本方法和税费采用哪一套会计规则？
4. **多币种范围**：第一版是否坚持单币种回测？若需要跨市场组合，FX 数据源和报表折算币种是什么？
5. **实盘边界**：下一阶段是否只做回测与 paper，还是包含券商真实下单？后者需要单独的合规、风控和小流量验收方案。
6. **旧行情绑定**：现有 K 线中哪些有可信来源清单可补 venue？无法证明来源的数据是否统一标记为不可用于新身份回测？

在上述问题确定前，可以先实施阶段 0 和阶段 1 中与市场选择无关的身份、元数据、数据隔离及乘数账务修正；不应提前承诺具体股票或期货已经可交易。
