# 回测中心多资产发起设计（CR / ST / FU）

> **Status**: Draft（待用户评审）  
> **Created**: 2026-12-07  
> **Related**: `docs/architecture/multi-market-instruments.md`、`docs/design/2026-12-07-data-management-multi-asset-design.md`、`docs/design/2026-12-07-kline-storage-parquet-unified.md`

---

## 1. 背景

回测中心当前以加密为唯一资产类别：

- `BacktestConfig.trading_mode` 同时表示三件事：加密现货、加密永续、A 股股票；
- `validate_instrument_ids_for_trading_mode` 把 `futures` 当成加密永续，要求标的带 `-PERP`，`IF2512.CFFEX` 这类期货合约会被拒绝；
- 交易所选择只服务加密；A 股 `equity` 模式隐藏 Venue，且只能从自选组展开，不能直接选股；
- 前端详情页把 `trading_mode=equity` 显示成「现货」；
- 期货目录 `/data/instruments?asset_class=futures` 已有，但期货 K 线采集、乘数/保证金/每日盯市尚未接入。

数据管理页已经确立「资产类别是一级维度」；回测中心需要同一套心智模型，否则每增加一个资产类别都要在表单里再加一层分支。

## 2. 目标、范围与决策

### 2.1 目标

把「发起回测」改成以资产类别为一等维度的流程，并给出全项目交易所 / Venue / 交易模式相关入口的盘点与后续对齐顺序。

### 2.2 本轮范围（已确认）

| 资产类别 | 能力 | 入口表现 |
|---|---|---|
| CR 加密 | 现有能力不变：现货 / 永续、BINANCE / OKX、现有周期、保证金配置 | 完整可用 |
| ST 股票 | 现有边界：沪深主板、`1d`、`per_symbol`、单 Venue、T+1/整手/CNY/费用 | 完整可用；补直接选股 + Venue 筛选，保留自选组 |
| FU 期货 | 只建资产类别与能力声明；不接行情、不接账务、不建任务 | 资产类别卡整体置灰不可选 |

### 2.3 不变式

- 一次回测只能属于**一个资产类别 + 一个 Venue + 一个合约类别**；CR 不能混现货与永续，ST 不能混 XSHG 与 XSHE，跨资产组合不支持。
- `asset_class` = 资产类别（`crypto` / `stock` / `futures`）；`venue` = 具体交易所；`instrument_class` = 合约类别（`spot` / `swap` / `equity` / `futures`）。三者正交，不再压进一个 `trading_mode`。
- 合约类别由标的目录 / 完整 ID 推导，是服务端校验结果，不作为请求主字段。
- 未接入能力必须显示「缺什么」，不能提交后返回 501，也不能显示 0 行或假回测。

### 2.4 明确不做

- 期货 K 线采集、乘数/保证金/每日无负债结算、到期交割。
- 创业板 / 科创板、沪深混合 Venue、跨资产组合。
- Worker、模型中心、研究、指标提醒的页面改造（只盘点、给后续顺序）。
- 旧 `trading_mode` 请求兼容层。前端一次性切新契约，存量任务与任务 JSON 一次性迁移重写。

### 2.5 成功标准

1. CR 现有回测回归通过，旧任务能打开、能按新字段展示、能重跑。
2. ST 能直接选股或选自选组发起 `1d` 回测；非法板块 / 跨 Venue / 非 `1d` 在提交前被明确拒绝。
3. FU 卡置灰，接口和 UI 都不产生「已提交但没跑」的任务。
4. 回测链路不再以 `trading_mode` 作为资产 / 合约类别判断依据。

## 3. 领域模型

### 3.1 概念与取值

| 概念 | 取值 | 说明 |
|---|---|---|
| `asset_class` | `crypto` / `stock` / `futures` | 资产类别，一级维度 |
| `venue` | `BINANCE`、`OKX`、`XSHG`、`XSHE`、`CFFEX`、`SHFE`、`DCE`、`CZCE`、`INE` | 具体交易所，二级维度 |
| `instrument_class` | `spot` / `swap` / `equity` / `futures` | 合约类别，由目录 / ID 推导 |

### 3.2 新 `BacktestConfig`

保留：

- `instrument_ids` / `pool_id`（二选一）
- `interval`、`start_time`、`end_time`、`initial_cash`、`capital_mode`
- `commission`（CR）、`commission_rate` / `stamp_duty_rate` / `transfer_fee_rate`（ST）
- `margin_specs`（仅 CR swap）
- `engine_type`、`runner`、`factor_names`、`auto_download`、`ignore_missing`、`show_progress`

新增：

- `asset_class: "crypto" | "stock" | "futures"`
- `venue: str`（必填，服务端统一大写）

删除：

- `trading_mode`
- `market`
- `base_currency`（由资产类别派生：CR→USDT，ST→CNY，不接受客户端覆盖）

请求模型 `extra="forbid"`；发送旧字段直接 422。

### 3.3 服务端补充的存储字段

校验通过后，任务配置中额外写入以下**派生字段**，供详情页审计与重跑；它们不接受客户端提交：

- `instrument_class`
- `base_currency`
- `settle`（仅 CR swap，默认 `usd_margin`）
- `migration_status`（仅迁移脚本写入）

## 4. 能力描述符

新增只读接口：

```text
GET /api/v1/backtest/capabilities
```

由后端 `backtest/markets.py` 的常量生成，路由、schema、前端共用同一份定义。

```json
{
  "asset_classes": [
    {
      "key": "crypto",
      "status": "ready",
      "venues": ["BINANCE", "OKX"],
      "instrument_classes": [
        {
          "key": "spot",
          "intervals": ["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
          "capital_modes": ["per_symbol", "shared"],
          "currency": "USDT",
          "supports_margin": false
        },
        {
          "key": "swap",
          "intervals": ["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
          "capital_modes": ["per_symbol", "shared"],
          "currency": "USDT",
          "supports_margin": true,
          "settle": "usd_margin"
        }
      ]
    },
    {
      "key": "stock",
      "status": "ready",
      "venues": ["XSHG", "XSHE"],
      "instrument_classes": [
        {
          "key": "equity",
          "intervals": ["1d"],
          "capital_modes": ["per_symbol"],
          "currency": "CNY",
          "supports_margin": false,
          "requires_active_spec": true
        }
      ]
    },
    {
      "key": "futures",
      "status": "disabled",
      "disabled_reason": "futures_backtest_not_ready",
      "venues": ["CFFEX", "SHFE", "DCE", "CZCE", "INE"],
      "instrument_classes": [
        {
          "key": "futures",
          "intervals": ["1d"],
          "currency": "CNY",
          "supports_margin": true,
          "requires_daily_settlement": true
        }
      ]
    }
  ]
}
```

约束：

- CR 的 Venue 仍与现有「已启用交易所」配置取交集；描述符给全集，前端沿用现有配置过滤。
- ST 的 `intervals` / `capital_modes` / `currency` 是硬约束，前端直接禁用其它选项。
- FU 的 `status=disabled` 是唯一禁用来源；前端整卡置灰，后端也拒绝该 `asset_class`。
- 描述符只放能力与约束，不放行情行数、价格或真实数据可用性；数据可用性仍由 `/precheck-data` 返回。

## 5. 请求校验与预检

### 5.1 校验顺序

`POST /api/v1/backtest/run` 按固定顺序校验：

1. `asset_class` 必须是已知类别；`futures` 直接 400「期货回测尚未接入」，不创建任务。
2. `venue` 必须属于该资产类别的可用 Venue；CR 还要与当前已启用交易所一致。
3. 解析 `pool_id`（现有逻辑提前到 try 之前）；组内成分必须全部属于请求的 `asset_class + venue`，否则 400，不做部分过滤。
4. 每个 `instrument_id` 必须：
   - 是合法 `SYMBOL.VENUE`；
   - Venue 与请求一致；
   - 资产类别与请求一致（ST 查 `stock_instruments` / `InstrumentSpecRecord`，FU 查 `futures_instruments`，CR 由 ID 与目录推导）；
   - `instrument_class` 与同批其它标的相同。
5. 资产专属约束：
   - ST：沪深主板、`interval=1d`、`capital_mode=per_symbol`、CNY、费用字段合法、规格已注册且 active；禁止保证金。
   - CR：swap 才允许 `margin_specs`；spot 不允许；币本位仍不支持，结算默认 `usd_margin`。
6. 策略参数覆盖、`margin_specs` 的标的归属检查沿用现有逻辑。

校验失败统一返回 400 + 可操作中文原因；不创建 `backtest_tasks` 行、不排作业。

### 5.2 预检接口

`POST /api/v1/backtest/precheck-data` 改为接收：

```text
asset_class, venue, instrument_ids, intervals, start_date?, end_date?
```

不再接收 `candle_type`。服务端映射：

| asset_class | instrument_class | 预检分支 |
|---|---|---|
| crypto | spot | 加密 parquet（`spot`） |
| crypto | swap | 加密 parquet（`future`） |
| stock | equity | `market/cn_a` 数据集 + 交易日历 / 公司行为 |
| futures | futures | 直接拒绝 |

同时修正股票预检的 `expected_path`：从已退役的 `cn_a_daily_klines` 改为 `stock/{venue}/klines/1d/{code}.parquet`。

## 6. 引擎、任务与存量迁移

### 6.1 引擎与任务服务

- `EventDrivenBacktestService.run_backtest` 不再接收 / 读取 `trading_mode`、`market`；改为读取 `asset_class` + 推导的 `instrument_class`。
- A 股分支条件：`trading_mode == "equity"` → `asset_class == "stock"`。
- 加密 swap 分支：`trading_mode == "futures"` → `instrument_class == "swap"`；`_make_rust_runner(futures=...)` 等内部参数保留，但只由推导结果驱动。
- `backtest/service.py` 的数据完整性检查从 `config["trading_mode"] / ["market"]` 改为 asset class 推导。
- `backtest/report_service.py` 的 A 股费用 / 市场行改用 `asset_class`。
- `backtest/cli.py` 移除 `--trading-mode` / `--market` / `--base-currency`：从 `--instrument-ids` 推导资产类别 / Venue / 合约类别 / 币种，混类直接报错；非 K 线数据类型所需的加密 `market` 由 `instrument_class` 推导（spot→spot，swap→um），旧的 `--mode` / `--trading-mode` 不再接受。
- `BacktestDetail`、列表、结果文件中的 `trading_mode` 展示全部改为 `asset_class + venue + instrument_class`。

### 6.2 存量任务迁移

新增脚本 `backend/collector/scripts/migrate_backtest_configs.py`，复用 `instrument_migration`：

- 扫描 `backtest_tasks.backtest_config` 与 `data/backtest_tasks/task_*.json`；
- 从旧 `trading_mode` / `market` / `instrument_ids` 推导：
  - `equity` 或 `market=cn_a` → `asset_class=stock`；
  - `spot` / `futures` + 加密 ID → `asset_class=crypto`，`instrument_class` 由 `-PERP` 决定；
  - 旧 `market=um/cm` → `settle`；
- Venue 只从记录本身取：`instrument_ids` 的 Venue，或旧 `venue`（忽略 `SIM`）；缺失 / 冲突时**不猜**，列入 `unresolved`；
- 删除 `trading_mode` / `market` / `base_currency`，写入 `asset_class` / `venue` / 派生字段；
- 先 `--dry-run` 输出报告，`--apply` 才改 DB 与任务文件；幂等，重复执行 0 改动；
- 无法无歧义迁移的任务保留原 JSON，打 `migration_status=unresolved`；详情页显示「旧配置待迁移」并禁用重跑。

本地当前 `backtest_tasks` 为 0 条；迁移主要为其它部署 / 任务文件准备。执行前备份 DB 与 `data/backtest_tasks/`。

## 7. 前端设计

### 7.1 表单结构

「回测配置」卡按以下顺序：

```text
策略
资产类别   [CR 加密] [ST 股票] [FU 期货(置灰)]
Venue      [BINANCE / OKX] [XSHG / XSHE] [CFFEX… 仅展示]
合约类别   [现货] [永续]        ← 仅 CR 显示；ST 固定 equity；FU 不进入表单
标的       直接选股 / 自选组（ST）；交易对 / 自选组（CR）
时间范围 / 周期
资金与费用
```

- 切换资产类别：清空 Venue、标的、参数覆盖、保证金；恢复该类别默认周期、币种、费用。
- 切换 Venue：清空标的与参数覆盖；ST 重新加载该 Venue 的主板 active 股票。
- 合约类别（CR）：切换后清空标的；永续才显示保证金区块。
- FU 卡：`aria-disabled="true"`，整卡不可点击，常驻原因「期货回测未接入：缺期货 K 线与每日盯市」。

### 7.2 标的来源

- CR：沿用 `SymbolSelect` 的 `instrumentMode`，传 `exchange=Venue`、`marketType=spot|futures`；自选组仍走 `/data-pools/collection/symbols` 的 crypto 池。
- ST：
  - 直接选股：按当前 Venue 从 `/data/instruments?asset_class=stock&venue=XSHG&status=active&board=主板` 分页拉取（最多约 3k 条），映射为 `600519.XSHG` 后交给 `SymbolSelect`；本地搜索 / 虚拟滚动。
  - 自选组：`getDataPools({ type: 'stock' })`，组内代码按当前 Venue 过滤；不支持板块 / 其它 Venue 的代码不渲染、不静默转换，并提示「已忽略 N 个当前 Venue 不可回测的标的」。
- 所有资产类别：选中值始终是完整 ID，不允许 raw code 提交。

### 7.3 费用与账户区

| 资产类别 | 周期 | 资金方式 | 币种 | 费用字段 | 保证金 |
|---|---|---|---|---|---|
| CR spot | 现有周期 | per_symbol / shared | USDT | `commission` | 不显示 |
| CR swap | 现有周期 | per_symbol / shared | USDT | `commission` | 显示现有 margin_specs |
| ST | 固定 1d，其它档位 disabled | 固定 per_symbol，隐藏切换 | CNY | 佣金 / 印花税 / 过户费 | 不显示 |
| FU | — | — | — | — | — |

- ST 初始资金 label 改为「初始资金（CNY）」；CR 维持 USDT。
- 切换类别时清空不适用字段，避免 USDT 手续费 / 杠杆残留。

### 7.4 提交与预检

- 提交前用能力描述符做客户端约束校验；服务端仍完整校验。
- 预检请求改传 `asset_class + venue + instrument_ids + intervals`：
  - ST 缺数据 → 逐标的调用现有 AKShare 日线下载，完成后重新走完整回测；
  - CR 缺数据 → 走现有加密采集任务；
  - FU 不可达。
- 预检缺失列表按完整 ID 展示，不再显示 raw symbol；下载任务的反解只在显式边界做 raw + venue 转换。

### 7.5 结果页与草稿

- 详情配置区显示：资产类别、Venue、合约类别、周期、币种、资金方式、费用模型；修掉 `equity` 显示成「现货」的错误。
- ST 结果继续复用 `CnAResultPanel` 的 CNY / T+1 / 整手 / 费用披露；CR 结果不显示 A 股字段。
- 列表不改筛选结构；行内完整 ID 已含 Venue。旧配置未迁移时，详情显示「旧配置待迁移」并禁用重跑。
- `lastBacktestConfig` 升为 v2：只保存 `assetClass/venue/instrumentClass/...`；读到 v1 草稿直接丢弃并提示，不再读取 `tradingMode`。

### 7.6 组件边界

- 新增 `frontend/src/pages/backtest/marketCapabilities.ts`：拉取 / 缓存能力描述符，提供 `getAssetSpec(assetClass)`、`validateSelection(...)` 纯函数。
- 表单只消费能力描述符与纯函数，不在 JSX 里堆 `if (assetClass === ...)` 业务分支。
- `SymbolSelect` 不新增资产语义，只接收页面准备好的 `source` / `instrumentMode`；ST 直接选股映射在页面层完成。

## 8. 全项目盘点

「本轮改」与「只盘点」分开：

| 入口 | 现状 | 本轮动作 | 后续对齐 |
|---|---|---|---|
| 数据管理 · 行情标的 | 已按 `asset_class` 分 CR/ST/FU，期货目录可读 | 不改 | — |
| 数据管理 · 采集/质量/归档 | ST 已接 K 线，FU 多为占位 | 不改 | 期货采集接入时补 `futures_instruments` 选择 |
| **回测中心** | `trading_mode=spot/futures/equity`，Venue 只服务 CR，ST 不能直接选股 | **重构** | — |
| 回测 CLI | `--trading-mode` / `--market` / `--base-currency` | **同步改**：从 ID 推导，三个旧参数全部移除 | — |
| 回测报告 | 用 `trading_mode=equity` 判断 A 股费用/市场 | **同步改**为 `asset_class` | — |
| Worker 创建/编辑 | `exchange + market_type(spot/futures/margin) + trading_mode(live/testnet/paper)`；仅加密实盘/paper | 只盘点 | 接 ST/FU 实盘前，改为 `asset_class + venue + instrument_id`，保留执行环境 `trading_mode` |
| 模型中心 Ensemble 回测 | `exchange + market_type(spot/futures)`、单 `instrument_id`；加密 | 只盘点 | 复用 `asset_class + venue`，`market_type=futures` 统一改名为加密永续 |
| 研究 / 因子实验 | `exchange + candle_type(spot/future)`，加密 ID | 只盘点 | 同上；研究入口不需要账户/保证金字段 |
| 指标提醒 / 价格计划 | `market_type='crypto'` 或 worker 交易配置 | 只盘点 | 跟 Worker 契约迁移 |
| 图表 / 回放 | `/data/klines` 已按 crypto/stock 读 parquet，futures 未接 | 不改 | 期货行情接入后再放开 `market_type=futures` |

### 8.1 旧概念 → 新概念

| 旧值 | 真实含义 | 新表达 |
|---|---|---|
| 回测 `trading_mode=spot` | 加密现货 | `asset_class=crypto`, `instrument_class=spot` |
| 回测 `trading_mode=futures` | 加密永续 | `asset_class=crypto`, `instrument_class=swap` |
| 回测 `trading_mode=equity` | A 股股票 | `asset_class=stock`, `instrument_class=equity` |
| Worker `trading_mode=paper/live` | 执行环境 | 保持 `trading_mode`，与回测资产类别无关 |
| `market_type=futures`（Worker/模型/研究） | 加密永续 | 后续统一为 `instrument_class=swap` |
| 数据管理 `asset_class` | 资产类别 | 已经正确，保持 |

## 9. 错误处理

- 能力接口失败：前端显示阻断式错误 + 重试，不降级成「只有 CR」继续提交；服务端仍是最终防线。
- 非法组合：统一 400，detail 给出可操作原因；不创建任务行。
- FU 提交：即使绕过前端也返回 400（原因：「期货回测尚未接入」），不落任务、不排作业。
- 预检下载失败：只对缺失 ID 重试；失败品标明示，不静默用不完整数据继续。
- 旧任务未迁移：详情页黄条「旧配置待迁移」，禁用重跑；不猜测资产类别。
- 迁移失败：默认 dry-run；任何无歧义失败都整体中止、不改文件；apply 前备份 DB + 任务目录。

## 10. 测试与验收

### 10.1 后端

- schema：`trading_mode` / `market` / `base_currency` 输入被 422 拒绝；`asset_class + venue` 校验。
- resolver 矩阵：CR spot / CR swap / 混合 spot+swap / Venue 冲突 / ST 主板 1d / ST 创业板 / ST 非 1d / ST shared / FU。
- API：FU 400 且不建任务；ST 成功创建并走 A 股分支；CR 现有回归；预检按 asset_class 映射。
- 迁移：旧 equity / 旧 crypto spot / 旧 crypto futures / `SIM` venue / Venue 歧义 / 幂等 / 任务文件与 DB 同步。
- 报告与 CLI：A 股费用行、`asset_class` 展示；CLI 推导与旧 `--trading-mode` 拒绝。
- 现有 A 股门禁、T+1/整手、加密回测测试全部回归。

### 10.2 前端

- `marketCapabilities` 纯函数单测：资产类别 → Venue / 周期 / 资金方式 / 费用 / 禁用原因。
- 表单：切类别清空、ST 只允许 1d/per_symbol、FU 不可点击、旧 v1 草稿被丢弃。
- 结果页：ST 不再显示「现货」；旧配置未迁移时禁用重跑。
- 门禁：`tsc -b`、eslint、vite build、i18n audit；更新 `docs/testing/pages/backtest.md`（B 系列验收项）。

## 11. 实施顺序与风险

1. 后端能力模块 + 契约/校验 + 迁移脚本 + 报告/CLI（先保证旧任务可迁移）。
2. 前端表单/结果页 + localStorage v2 + 单测。
3. 文档、验收项、全量回归；部署时先跑迁移 dry-run/apply，再同时发布前后端。

主要风险：

- `trading_mode` 在 `backtest/service.py`、`report_service.py`、`backtest/cli.py` 和测试里都有残留，必须一次 grep 清零，不能只改 schema。
- `instrument_migration` 目前按 `spot/futures` 校验，需扩展为 `asset_class + instrument_class`，否则旧任务迁移会误拒 A 股。
- ST 直接选股约 3k/venue，必须分页聚合 + 本地搜索，不能一次请求超限。
- 破坏性 API 变更，没有旧请求兼容层；发布说明必须明确旧前端 / 外部调用需同步升级。
