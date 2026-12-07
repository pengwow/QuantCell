# 数据管理 · 多资产（crypto / stock / futures）设计说明

> 日期：2026-12-07　状态：设计已评审，5 项决策已确认（见 §1.1）  
> 产物：`docs/design/qc-data-management-demo.html`（独立静态页，零依赖）  
> 原则：本文件与 demo 只做设计与验证；评审已通过，生产改造按 §6.4 的 P1–P5 分阶段落地，未动正式代码。

## 1. 结论

**需要优化，而且现在就是最合适的时机。**

当前 `DataManagementPage.tsx` 是「加密现货工作台」：数据类型、市场、标的目录、采集入口、质量规则、归档路径全部按 crypto 写死。若只是给「市场」下拉再加一个 `stock` / `futures` 选项，会让 4 个页签里的每个控件都变成 `if (asset === 'stock') ... else if (asset === 'futures') ...` 的组合爆炸；等期货接入时还要再改一轮。

建议把**资产类别（Asset Class）提升为页面的一级维度**，而不是页面内的一个过滤器：

- 顶部三张资产类别卡（加密 / 股票 / 期货）切换后，标的、数据类型、交易所 / 板块、质量规则、归档路径、采集窗口全部随之切换；
- 四个页签（行情标的 / 数据采集 / 数据质量 / 历史行情浏览）保留，作为资产类别内部的二级结构；
- 每个资产类别由一份 **capability descriptor** 驱动，页面不再写死 crypto 分支；
- 规划中的数据类型明确标「规划 / 接入中」，**不编造数值、不显示 0 行占位**。

这样加密现有流程零改动，股票可以按「只接 K 线」先上线，期货后续只补 descriptor 和采集适配器，不需要再重写页面。

### 1.1 已确认决策（2026-12-07 评审）

| # | 决策 |
|---|---|
| 1 | 资产类别做一级维度，**不做「全部」聚合**；跨类别统计走存储报告。 |
| 2 | 股票先只上 K 线；复权因子 / 公司行动 / 财务 / 逐笔 / 五档标为规划。 |
| 3 | 规划项**展示但禁用**（虚线卡 / disabled option），不隐藏、不编造数值。 |
| 4 | 期货 K 线落**统一 `market_klines` 加 `asset_class`**，不再复用 `CryptoFutureKline`，也不建独立 `futures_klines`。 |
| 5 | 期货的二级维度叫**「品种」**（加密叫市场、股票叫板块）。 |
| 6 | 标的目录按资产分三张 **`*_instruments`** 表（`crypto_instruments` / `stock_instruments` / `futures_instruments`），共享 `instrument_id = SYMBOL.VENUE`；**不再新增 `stock_symbols` / `futures_symbols`**。详细 schema/迁移见 `2026-12-07-instrument-catalog-naming-design.md`。 |

> 前 5 条 demo 已按此实现；第 4、6 条只影响后端表设计。

## 2. 现状分析

### 2.1 前端：一个 4,168 行的加密专用页

`frontend/src/pages/data/DataManagementPage.tsx` 是单文件 4,168 行，核心假设散落在各处：

| 位置 | 现状 | 影响 |
|---|---|---|
| `DataManagementPage.tsx:155` | `SYSTEM_CONFIG.current_market_type = 'crypto'` | 市场类型是常量，不是页面状态 |
| `DataManagementPage.tsx:604` | `getDataPools({ type: 'crypto' })` | 自选组只取 crypto 池 |
| `DataManagementPage.tsx:749` | `getCryptoSymbols({ crypto_type: 'spot', quote: 'all' })` | 标的列表只有加密现货 |
| `DataManagementPage.tsx:276` | `dataTypeOptions` 三组共 10 个 crypto kind | 数据类型目录是全局常量，不区分资产类别 |
| `DataManagementPage.tsx:1300/1364/2615` | `downloadCryptoData(...)` | 采集入口只有 crypto |
| `frontend/src/types/data.ts:257` | `MarketType = 'spot' \| 'um' \| 'cm'` | 把「资产类别」和「加密市场」压成一个类型 |
| `frontend/src/types/data.ts:274` | `FUTURES_ONLY_KINDS` 指 markPrice / funding 等 | 「期货」在这里指加密永续，不是商品 / 股指期货 |
| `frontend/src/types/data.ts:291` | `DATA_KIND_LABEL` 10 个平铺 key | 股票 / 期货的 kind 无法加入，否则 key 冲突 |
| `frontend/src/types/data.ts:323` | `ARCHIVE_MARKETS = ['spot','um','cm']` | 归档市场只有加密三档 |
| `frontend/src/pages/data/ArchiveWatermarkStrip.tsx` | 固定 4 张水位卡（kline / fundingRate / markPriceKlines / aggTrades） | 股票 / 期货没有对应卡片 |
| `frontend/src/api/dataApi.ts:164` | `getStockData()` 调 `/data/stock` | 后端没有该路由，是死方法 |

此外，`docs/testing/pages/data-management.md` 的验收项 D1–D24 全部以 crypto 为前提（货币对、计价货币、现货 / U 本位 / 币本位、7×24 连续性）。这些不是「再加一列」能覆盖的。

### 2.2 后端：stock 只有 K 线存储，futures 只有骨架

| 层 | 现状 | 证据 |
|---|---|---|
| 股票 K 线 | 有 `stock_klines` 表，`/data/klines` / `/data/clean` 的 `market_type='stock'` 分支可查 | `backend/collector/db/models.py:343`、`backend/collector/api/data.py:336` |
| 股票标的目录 | `StockProductListFetcher` 查 `stock_symbol` 表，但仓库里没有该模型 / 迁移（这是待替换的旧命名，新目录统一用 `stock_instruments`）；没有 `/data/instruments` 路由 | `backend/collector/services/product_factory.py:116-137` |
| 股票采集 | `/data/download/crypto` 只走 `GetData` 的 spot/future 路径；`DownloadCryptoRequest` 没有 `asset_class` / `venue` | `backend/collector/api/data.py:526`、`backend/collector/schemas/data.py:119-147` |
| 期货 K 线 | `FuturesKlineFetcher` 的 `kline_model` 实际是 `CryptoFutureKline` | `backend/collector/services/kline_factory.py:413-418` |
| 期货标的目录 | `FuturesProductListFetcher` 查 `futures_symbol` 表，同样没有模型 / 迁移；期货是合约（contract），更不该用 `*_symbols` 命名 | `backend/collector/services/product_factory.py:149-170` |
| 数据池类型 | `DataPool.type` 的值域是 `^(stock|crypto)$`，没有 `futures` | `backend/collector/schemas_data_pool.py:33`、`backend/collector/api/data_pool.py:56` |
| 归档 / 水位 | `archive_service` 的路径硬编码 `crypto/{market}/klines/...` 与 `{fundingRate|openInterest}/{market}/...` | `backend/collector/services/archive_service.py:47-53, 490+` |
| 质量检查 | `KlineHealthChecker` 以 7×24 连续 bar 为连续性口径，没有交易日历 / 停牌 / 夜盘 / 换月 | `backend/collector/services/kline_health_service.py` |

**结论**：股票目前是「能按 market_type=stock 查库里的 K 线」，还不是「页面可发现、可采集、可质检、可归档」的一等资产类别；期货更靠后。前端设计可以先走，但后端 API / 表结构需要同步补，否则 demo 里的股票 / 期货交互无法落地。

### 2.3 为什么不是「再加一个市场下拉」

三个资产类别的差异不是枚举值，而是**能力集合**：

| 维度 | 加密 | 股票 | 期货 |
|---|---|---|---|
| 交易所 | Binance / OKX | 上交所 / 深交所 / 北交所 | 中金所 / 上期所 / 大商所 / 郑商所 / 上能源 |
| 市场 / 板块 | 现货 / U 本位 / 币本位 | 主板 / 创业板 / 科创板 | 股指 / 商品 / 国债 |
| 数据类型 | 10 类（K 线 / 成交 / 盘口 / 衍生指标） | K 线已接入；复权因子 / 公司行动 / 财务 / 逐笔 / 五档规划 | K 线接入中；主力连续 / 合约规格 / 持仓量 / 基差 / 仓单规划 |
| 标的身份 | `BTCUSDT.BINANCE`（现货）/ `BTCUSDT-PERP.BINANCE`（永续） | `600519.XSHG` | `IF2512.CFFEX` + 合约规格 |
| 交易时段 | 7×24 | 09:30–11:30 / 13:00–15:00 | 日盘 09:00–15:00 + 夜盘 21:00–02:30 |
| 质量口径 | 相邻 bar 无缝隙 | 交易日历 / 停牌 / 涨跌停 / 复权 | 日盘夜盘 / 换月 / 结算价 / 最小变动 |
| 归档路径 | `crypto/{spot\|future}/klines/...` | `stock/{venue}/klines/...` | `futures/{venue}/klines/...` |

这些差异必须由**每类一份 descriptor** 描述，页面只消费 descriptor。否则每加一个资产类别，4 个页签都要改。

## 3. 设计目标

1. **资产类别是一级维度**：顶部切换，四个页签全部 scope 到当前类别；不在页签内再放一个「市场类型」去混装资产类别。
2. **capability-driven**：数据类型、交易所、列、详情字段、质量维度文案、归档列模板都来自 descriptor；页面没有 `if (crypto)`。
3. **诚实可用性**：已接入 / 接入中 / 规划三态；规划项禁用、虚线卡、不编造数值；无源字段显示「—」。
4. **加密零回归**：加密仍是默认类别，10 类数据、10 个 kind、4 张水位卡、7 维质量、归档 / 回放路径保持现有口径。
5. **可扩展到更多类别**：未来加期权 / 基金 / 宏观时，只加一份 descriptor 和对应采集适配器。

## 4. 页面设计（demo 已实现）

### 4.1 顶部：资产类别条

三张等宽卡，每张包含：

- 类别标识（CR / ST / FU，单色字母块）；
- 类别名 + 接入状态 chip（已接入 / 接入中）；
- 副行：交易所 · 标的数 · 数据类数 / 规划数；
- 右侧：交易状态点（实时 / 盘中 / 日盘）。

选中态 = 主色 45% 边框 + 6% tint + 左侧 3px 主色条。切换后整页重渲染，不保留上一个类别的筛选状态（避免「股票列表 + 加密筛选」串味）。

### 4.2 首屏水位 + 存储

- 四张水位卡按当前类别渲染：加密 4 张真实卡；股票 2 张真实 + 2 张规划虚线卡；期货 1 张真实 + 3 张规划虚线卡。
- 规划卡只写「接口未接入 / 规划 / 建议路径」，不显示 0 行。
- 存储卡保持默认折叠（约 46px），展开显示当前类别的 kind 占用；卡脚「查看全部资产存储」打开跨类别存储报告。

### 4.3 页签 1 · 行情标的

- 左侧自选组按类别隔离（股票组只装股票代码，期货组只装合约）；「全部标的」+ 组 + 新建组。
- 工具栏：搜索 + 状态 chips（全部 / 数据齐 / 未更新 / 暂无）+ 类别内二级过滤（加密：市场；股票：板块；期货：品种）+ 排序 + 计数。
- 表格列按类别切换（**真实实现只出目录字段，行情列等采集接入**——demo 的「最新价 / 涨跌幅 / 成交额 / 持仓量」是 seed 值，生产不摆假数）：
  - 加密：标的 / 最新价 / 24h 涨跌 / 24h 成交量 / 市值 / 本地数据 / 自动更新 / 操作
  - 股票（已落地）：代码 / 名称（作次行）/ 交易所 / 板块 / 上市日期 / 每手 / 状态；最新价 · 涨跌幅 · 成交额待 K 线采集接入
  - 期货（已落地）：合约 / 名称（作次行）/ 品种 / 交易所 / 乘数 / 最小变动 / 状态；最新价 · 涨跌幅 · 持仓量 · 成交量待 K 线采集接入
  - 二级过滤：加密 = 计价货币 chips；股票 = 板块 + 交易所 + 状态；期货 = **品种**（选项取自目录 `underlying` 去重）+ 交易所 + 状态
- 行 / 卡就地展开「标的简况」：加密看市场 / 市值 / 累计 bar / 口径；股票看交易所 / 板块 / 上市日期 / 复权 / 涨跌停；期货看交易所 / 品种 / 乘数 / 最小变动 / 保证金 / 最后交易日。
- 底部「批量数据采集」：已选标的 × 数据类型 × 模式；期货专属 kind 会提示「市场自动切到 U 本位」。

### 4.4 页签 2 · 数据采集

- 表单字段：资产类别（只读 chip）/ 数据类型 / 交易所 / 市场或板块 / 标的 / 周期 / 日期范围 / 模式 / 并发。
- 数据类型下拉按类别加载，规划项 disabled 并带「（规划）」后缀；加密的 markPrice / funding 等期货专属 kind 会禁用现货市场并自动切到 U 本位。
- 交易所 / 市场组合不合法时自动纠正：上交所 + 创业板 → 深交所，中金所 + 商品 → 上期所；标的弹窗按当前交易所 + 板块 / 品种过滤。
- 表单下方三张「采集规则」卡：采集窗口 / 增量水位 / 数据源，内容按类别切换。
- 任务表增加 kind chip + venue chip；任务次行展示范围；展开显示 symbol × kind 子任务。
- 「立即同步」按当前类别生成全量同步任务，进度条 2.6s 后模拟完成。

### 4.5 页签 3 · 数据质量

- 6 个 KPI：评分 / 数据齐 / 未更新 / 暂无 / 未知 / 上次检测（与现网标签一致）。
- 交易日历条：
  - 加密：7×24 · UTC 对齐；
  - 股票：09:30–11:30 / 13:00–15:00，下一交易日，停牌 / 节假日跳过；
  - 期货：日盘 + 夜盘，临近交割，换月检查。
- 7 维页签的**文案和证据按类别切换**：
  - 股票连续性：「仅交易时段；按交易日历校验；停牌 = 合法空档」，证据区分节假日合法空档与异常缺失交易日；
  - 股票一致性：「不复权 / 前复权 / 后复权可互相还原」，除权日偏差单独列；
  - 期货连续性：换月拼接缺口 + 日盘 / 夜盘；
  - 期货有效性：最小变动价位 + 涨跌停；
  - 期货一致性：结算价 / 收盘价 / 持仓量口径。
- 「运行检查」0.9s 模拟，评分与证据填充；「清理数据」打开危险确认弹窗。

### 4.6 页签 4 · 历史行情浏览

- 检索：数据类型 / 交易所 / 市场或板块 / 标的 / 周期 / 日期范围。
- 摘要：起止时间 / 条数 / 文件数 / 损坏日期 / 本次查询行数 / 交易日历（股票 / 期货）。
- 明细列模板按 kind 切换：
  - 加密 K 线：时间 / 开 / 高 / 低 / 收 / 成交量；
  - 加密 aggTrades / trades：时间 / 价格 / 数量 / 方向 / trade_id；
  - 加密 bookDepth：时间 / 买一 / 卖一 / 档位数；
  - 加密 fundingRate：时间 / 资金费率 / 年化；
  - 股票：交易日 / 开 / 高 / 低 / 收 / 成交量 / 成交额 / 前复权收；
  - 期货：时间 / 开 / 高 / 低 / 收 / 成交量 / 持仓量 / 结算价。
- 脚注显示当前 kind 的归档路径模板（实际符号用 raw code，如 `crypto/spot/klines/1h/BTCUSDT.parquet`、`stock/XSHG/klines/1d/600519.parquet`）。
- 「浏览」跳市场回放（原型 toast），「删除数据」二次确认。

### 4.7 交互 / 状态

- URL：`?asset=crypto|stock|futures&tab=symbols|collection|quality|archive&vt=list|card`，可深链、可刷新恢复。
- 亮 / 暗主题共用 `qc-proto-theme`；列表 / 卡片共用 `qc_proto_viewtype`；首帧预应用避免双形态闪烁。
- 自选组管理弹窗、批量添加穿梭框、存储报告、清理弹窗、删除确认均沿用主原型 modal 原语。
- ≤1100px 自选组折到主列上方；≤900px 资产类别条纵排；表格在容器内横向滚动，整页不出横向滚动条。

## 5. 能力矩阵（demo 的 seed 口径）

| 数据类别 | 加密 | 股票 | 期货 |
|---|---|---|---|
| K 线 | 已接入（4 类） | 已接入 | 接入中 |
| 归集 / 逐笔成交 | 已接入 | 规划 | 规划 |
| 深度 / 最优挂单 | 已接入 | 规划 | 规划 |
| 资金费率 / 持仓量 | 已接入 | — | 持仓量规划 |
| 复权因子 / 公司行动 | — | 规划 | — |
| 财务快照 | — | 规划 | — |
| 主力连续 / 合约规格 / 基差 / 仓单 | — | — | 规划 |

> 表中「已接入」只表示前端可配置且后端有对应入口；股票目前后端只有 K 线，期货 K 线仍是骨架。生产落地前需按下节补 API。

## 6. 生产改造建议

### 6.1 前端：descriptor + 拆分 4,168 行单文件

建议目录：

```
frontend/src/pages/data/
  DataManagementPage.tsx        // 壳：assetClass 状态、URL、四个 pane 的挂载
  assetCatalog.ts               // AssetClassSpec: venues / markets / kinds / columns / detail / quality / archive
  SymbolsTab.tsx                // 自选组 + 工具栏 + 表格/卡片 + 批量采集
  CollectionTab.tsx             // 采集表单 + 规则条 + 任务表
  QualityTab.tsx                // 6 KPI + 7 维结果
  ArchiveTab.tsx                // 检索 + 摘要 + 明细
  symbolColumns.ts              // 按 assetClass 返回列描述
  archiveColumns.ts             // 按 assetClass + kind 返回列描述
```

核心类型：

```ts
type AssetClass = 'crypto' | 'stock' | 'futures';
type KindStatus = 'ready' | 'wip' | 'plan';

interface AssetClassSpec {
  key: AssetClass;
  label: string;
  venues: VenueSpec[];
  markets: MarketSpec[];
  kinds: DataKindSpec[];       // id / label / group / status / interval / markets
  symbolColumns: ColumnSpec[];
  detailRows: (s: Symbol) => KvRow[];
  qualityDims: Record<DimKey, { desc: string; render: (q: Quality) => Evidence[] }>;
  archiveColumns: (kind: string) => ColumnSpec[];
  collectionWindows: string[];
}
```

`DataKindLabel` 从平铺 map 改为 `catalog[assetClass].kinds`；`MarketType` 拆成 `AssetClass` + `CryptoMarket` / `Board` / `ProductCategory`；`ArchiveWatermarkStrip` 接收 `assetClass` 与 `kinds`，不再固定 4 张卡。

### 6.2 后端 API（建议形状）

```
GET  /api/v1/data/catalog                       # 可选：前端静态 descriptor 的后端校验
GET  /api/v1/data/instruments?asset_class=&venue=&board=&product=&status=
                                                 # 统一目录；crypto 过渡期由 crypto_symbols 适配
POST /api/v1/data/download                      # body 增 asset_class / venue / market
GET  /api/v1/data/tasks?asset_class=&venue=
GET  /api/v1/data/quality/{asset_class}/...
GET  /api/v1/data/archive/watermark?asset_class=
GET  /api/v1/data/archive/symbols?asset_class=&venue=&kind=
GET  /api/v1/data/archive/symbol-coverage?asset_class=&venue=
GET  /api/v1/data/trading-calendar?venue=&year=
```

关键是 `asset_class` + `venue` 成为下载、任务、水位、覆盖、归档的显式参数；不要让前端再用 `market_type=stock` 这种半资产类别、半市场的字段猜。

### 6.3 数据模型 / 采集

- **三张物理目录表**：`crypto_instruments` / `stock_instruments` / `futures_instruments`，公共列含 `instrument_id`、`asset_class`、`instrument_class`、`venue`、`raw_symbol`、`name`、`status`、`listed_at` / `delisted_at`；类型字段各自保留（crypto 的 base/quote/precision/limits、stock 的 board/lot_size/currency、futures 的 underlying/multiplier/tick_size/expiry/is_main）。
- **跨资产读模型**：只读视图 `instruments` 只 UNION 公共列；列表/搜索走视图，类型字段按 `asset_class` 回物理表取。
- **`instrument_id = SYMBOL.VENUE`**，由 `instrument_ids.InstrumentId` 生成：`600519.XSHG` / `IF2512.CFFEX` / `BTCUSDT.BINANCE` / `BTCUSDT-PERP.BINANCE`。
- **存量迁移**：`crypto_symbols` 数据迁入 `crypto_instruments`，旧表降级 `crypto_symbols_legacy`；具体字段映射、API 适配、CSV 导入以 `2026-12-07-instrument-catalog-naming-design.md` 为准。
- `DataPool.type` 值域扩 `futures`（若要跨类别自选组，再加 `mixed` 并改唯一约束）。
- 采集：`DataCollector` 里按 asset_class 注册适配器；股票走交易日历 + 收盘后窗口，期货走日盘 / 夜盘 + 换月规则。
- 质量：抽出 `QualityChecker` 接口；加密 7×24、股票交易日历、期货日盘夜盘 + 换月三套实现，共用 7 维输出形状。
- 归档：路径加 `asset_class/venue`；`archive_service` 的 watermark / symbols / coverage / delete 全部透传。

### 6.4 迁移顺序

> 实施进度（2026-12-07）：P1 第一刀已落生产——`assetCatalog.ts` + `AssetClassBar` + 非加密「接入中」占位；
> 加密四页签 / 水位 / 任务全量保留，URL 支持 `?asset=crypto|stock|futures`。四个 pane 的物理拆分
> 推迟到 P2 接股票真实数据时一起做（当前无页面级测试，先搬 4k 行风险高于收益）。

1. **P1 · 前端 IA**：抽 descriptor + 资产类别条 + 非加密「接入中」占位；加密默认、行为不变（pane 物理拆分并入 P2，见上方进度注）。
2. **P2 · 股票只读**：`stock_instruments` + CSV 导入 + K 线读取/归档 + 水位；页面股票页签从「演示」变真实，采集适配器待数据源确定。
3. **P3 · 股票质量**：交易日历 + 复权一致性 + 涨跌停校验。
4. **P4 · 期货骨架**：`futures_instruments` + `market_klines(asset_class='futures')` + 日盘夜盘采集 + 换月。
5. **P5 · 期货质量 / 主力连续 / 基差**：按需。

每一步都在 `docs/testing/pages/data-management.md` 增加对应验收项，并跑 `node docs/testing/check-coverage.mjs`。

## 7. Demo 使用说明

打开：

```bash
cd docs/design && python3 -m http.server 8800
# → http://localhost:8800/qc-data-management-demo.html
# 主原型 #data 页顶部也已加「多资产版已拆分」入口
```

可验证：

- 三个资产类别切换，标题 / 水位 / 表格列 / 数据类型 / 规则条 / 质量文案 / 归档路径全部变化；
- 股票、期货的「规划」项显示为虚线卡 / disabled option，不显示假数值；
- 「行情标的」点行 / 卡展开简况；勾选后底部批量采集；
- 「数据采集」选标的、选类型、提交任务、展开子任务、点「立即同步」；
- 「数据质量」运行检查，切 7 维页签看股票 / 期货专属证据；
- 「历史行情浏览」切 kind 看不同列模板；选标的看摘要与路径；
- 列表 / 卡片、亮 / 暗、1280 / 1024 / 760 宽度；
- URL 深链：`?asset=stock&tab=quality&vt=card`。

已知原型简化（评审时请按设计意图看，不当缺陷）：

- 所有数值是静态 seed，不连真实接口；
- 质量检查 / 采集任务 / 同步是 0.9–2.6s 的模拟；
- 归档明细 40 行 seed，真实条数见摘要；
- 自选组 / 批量添加只改内存，不写库；
- 「浏览」只 toast，正式页跳 `/data-management/market-replay`。

## 8. 评审状态

### 8.1 已确认（2026-12-07）

见 §1.1。原型按此口径冻结，不再调整 IA。

### 8.2 实施前待定

1. **股票标的目录来源（已选 B，命名已收口）**：不建 `stock_symbols`，统一写 `stock_instruments`，CSV 导入脚本按 `instrument_id` upsert。CSV 表头：
   `symbol,venue,name,board,listed_at,status`
   - `symbol`：6 位代码（`600519`）；
   - `venue`：`XSHG` / `XSHE` / `BJSE`（导入时与 symbol 拼成 `600519.XSHG`）；
   - `board`：主板 / 创业板 / 科创板 / 北交所（写 `stock_instruments.board`）；
   - `listed_at`：`YYYY-MM-DD`，可空；
   - `status`：`active` / `suspended` / `delisted`，缺省 `active`。

   示例：
   ```csv
   symbol,venue,name,board,listed_at,status
   600519,XSHG,贵州茅台,主板,2001-08-27,active
   300750,XSHE,宁德时代,创业板,2018-06-11,active
   ```
   导入脚本按 `instrument_id` upsert `stock_instruments`（`lot_size` 缺省 100、`currency` 缺省 CNY）；数据源 / CSV 文件由使用方提供。
   （备选 A 从 `stock_klines` 去重只作兜底，缺名称 / 交易所，不采用；C 需新增依赖，暂不采用。）

   > 2026-12-07 实测本地后端（`:8000`）：
   > - `GET /data/products?market_type=stock` 返回 500（`KeyError: 'total'`；`_fetch_from_database` 对非 crypto 表只返回 `products`，没有 `total`）。
   > - `GET /data/klines?symbol=600519&market_type=stock` 正常返回 `data: []`：表存在、查询链路通，只是没有数据。
   > - `stock_klines` 只有 `symbol/interval/ohlcv`，没有名称 / 交易所 / 板块列。
   > 结论：股票「读」链路已通，「目录」是唯一缺口；补目录前页面只能显示空列表。
2. **P1 拆分粒度**：一次拆完四个 pane，还是先落 descriptor + 资产类别条、pane 暂留单文件（降低首个 diff 风险）。
3. **加密 4 张固定水位卡**：原型已按 kind 动态生成，加密仍 4 张真实卡；是否接受后续随 kind 扩展而增减。
