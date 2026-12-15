# 美股标的目录同步与行情采集设计

日期：2026-12-14
状态：已评审，Task 0 实测结论已回写（数据源改为 Nasdaq Trader 静态目录）
前置文档：
- `2026-12-08-us-equity-backtest-design.md`（美股日线回测：身份 / provider / 日历 / 回测门禁，已落地）
- `2026-12-14-instrument-directory-sync-design.md`（股票/期货目录同步：`InstrumentSyncManager` per-asset 状态机，已落地）

## 背景与问题

美股当前只有「回测数据准备」链路，没有「目录 + 采集」链路：

| 能力 | A 股（cn_a） | 美股（us） |
|------|--------------|-----------|
| 标的目录 | `stock_instruments`（`sync_stock` 全量 A 股） | **无**：`stock_instruments` 里没有 XNYS/XNAS 行 |
| 标的输入方式 | 目录下拉（`/data/instruments`） | 采集页 `InstrumentSelect mode="tags"` **手输 ticker** + 显式选 XNYS/XNAS |
| 行情采集 | `POST /data/download` → `download_stock` 任务，逐标的进度 | 单只同步接口 `POST /market/us/daily-klines/download`，**不建任务**、无进度、无批量 |
| 覆盖率/状态 | 归档页可读 | 无（列不出「哪些美股已采、最新到哪天」） |
| 能力矩阵 | `collection` 放行 XSHG/XSHE | **未放行**（`markets/capabilities.py` 会拒绝 XNYS/XNAS） |

结论：美股要把「手输 ticker 的单次下载」升级为「目录驱动的逐标的采集」，缺口集中在四处：
目录缺失、采集未任务化、能力矩阵未放行、前端无美股视图。

## 需求范围

- **目录**：全市场 NYSE（XNYS）+ NASDAQ（XNAS）普通股/ADR 当前上市清单，写入 `stock_instruments`
- **采集**：逐只（单只）/ 批量（选中或全市场）美股日线，任务化 + 逐标的进度 + 失败清单 + 可停止
- **口径**：与已落地回测一致 —— 新浪 `stock_us_hist_sina` **qfq 前复权**、日线 `1d`，落
  `stock/{XNYS|XNAS}/klines/1d/{ticker}.parquet`（`market.us.parquet_store` 已有）
- **前端**：股票资产下区分「A 股 / 美股」两个市场视图，目录列 + 采集状态列 + 行内采集 + 批量采集入口
- **不做**：AMEX（XASE）/ OTC 粉单、分钟线、实时行情、盘前盘后、paper/实盘、碎股/PDT、多币种组合

## 方案选择

| 方案 | 描述 | 结论 |
|------|------|------|
| A. 美股采集复用 cn_a 适配器 | 在 `stock_collection.py` 里按 venue 分支 | 否：`cn_a` 的「raw 不复权 + 主板身份 + 腾讯源」语义与美股 qfq/显式 venue 相反，混在一个文件里必然互相污染 |
| **B. 独立美股适配器 + 统一入口按市场分派（选定）** | `us_sync.py` / `us_collection.py` 各自实现，`/data/download` 与 `InstrumentSyncManager` 只做市场分派 | **选定**：与既有 `stock_sync` / `futures_sync` 插槽结构同构 |
| C. 另开一套「美股专用」API | `/market/us/*` 全套新入口 | 否：与上轮「一个手动入口」的收敛方向相反，前端要维护两套任务轮询 |

## 架构总览

```
POST /api/v1/system/sync-symbols?asset_class=stock&market=us   ← 目录同步（手动）
                │
                ▼
InstrumentSyncManager（services/instrument_sync.py）
  · 状态键从 asset_class 扩展为 asset_class[:market]
    ("crypto" / "stock:cn_a" / "stock:us" / "futures")
  · 调度、启动兜底、/sync-status 全部按目标键遍历
                │
        ┌───────┴────────┐
        ▼                ▼
 sync_stock(db, "cn_a")  sync_stock(db, "us")   ← collector/services/us_sync.py（新）
        │                │  Nasdaq Trader nasdaqlisted.txt / otherlisted.txt → Exchange 映射 venue
        └───────┬────────┘
                ▼
        stock_instruments（venue+raw 唯一，US 行 currency=USD、lot_size=1）

POST /api/v1/data/download {instrument_ids|scope:"market", market:"us"}
                │
                ▼
  resolve_collection_instruments → 按 venue 分派
        ┌───────┴────────┐
        ▼                ▼
 cn_a 适配器         us 适配器（collector/services/us_collection.py，新）
 (现有)             task_type="download_us" → 逐标的 market.us.service.download_us_daily
                    （全历史 qfq 覆盖写，单只失败不中断，进度写 task detail）
                │
                ▼
      stock/{XNYS|XNAS}/klines/1d/{ticker}.parquet + market_data_datasets
                │
                ▼
 GET /api/v1/data/stock/coverage（目录 join parquet footer）→ 前端「日线」列
```

## 关键决策

### 1. 目录数据源：Nasdaq Trader 官方符号目录（静态 txt）

东财方案已实测否决：`ak.stock_us_spot_em()` 走 push2 接口，本机 IP 被限流，且 akshare 固定 `pz=100`
翻约 85 页，必然中途被拒；换代理也只能治标。改用 Nasdaq Trader 官方静态目录文件（2026-12-14 实测，
无 token、无需翻页，`requests` + `pandas` 解析，均为已有依赖）：

| 文件 | URL | 作用 |
|------|-----|------|
| nasdaqlisted.txt | `https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt` | NASDAQ 上市证券 → XNAS |
| otherlisted.txt | `https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt` | 其他交易所，只取 `Exchange=N`（NYSE）→ XNYS |

格式：`|` 分隔的管道符文本，末尾有一行 `File Creation Time: ...` 汇总行，必须剔除（否则会当成一行脏数据）；
全列按 `dtype=str` 读，避免 ticker 被 pandas 转成数值；`Test Issue=Y` 的测试证券排除。
注意两文件代码列名不同：nasdaqlisted 是 `Symbol`，otherlisted 是 `ACT Symbol`（解析时统一改名）。

实测规模（2026-12-14）：nasdaqlisted 非 Test Issue 5585（其中 ETF 1300）；otherlisted 非 Test Issue 7696，
Exchange 分布 N=2858（NYSE，ETF 81）/ P=2797 / Z=1712 / A=312（AMEX）/ F=31 / V=3 / M=1。

**收录档 2 过滤规则**（三条叠加）：
1. 排除 ETF（`ETF` 列 = `Y`）；
2. 名称含 `warrant` / `unit` / `right` / `preferred` / `depositary` / `notes`（不区分大小写）→ 跳过；
3. 不满足 `market.us.share.us_share_spec` 的 ticker（典型是 `ABR$D` 这类 `$` 优先股，共 350 个）→ 跳过。

过滤后 **5232 只**（XNYS 2006 + XNAS 3226），作为 `_MIN_US_ROWS = 3000` 的拒写下限依据。

ticker 形态实测：1-5 位字母 + 可选 `.` + 1-2 位后缀（`BRK.A` / `BRK.B` / `AAC.U` / `AAC.W` / `AIIA.R`），
无 `-`；`$` 形式不满足 `us_share_spec`，**跳过而不放宽正则** —— 权证 `AAC.U`/`AAC.W` 实测在新浪无日线
数据（`IndexError`），佐证档 2 排除权证/unit/right 是正确取舍。OTC 粉单不进目录。

**采集源实测（Task 0）**：`ak.stock_us_hist_sina(period="daily", adjust="qfq")` 可用 —— AAPL 返回
10094 行（1984-09-07 ~ 2026-12-11，耗时 0.5s），BRK.B 返回 7697 行（0.3s）。

**代理处理（必做）**：本机 shell 存在失效代理变量，akshare 直接跑会 `ProxyError`。实测需要
`NO_PROXY='*'` 环境变量 + `akshare.utils.context.set_proxies({})`。实现要求：美股同步/采集在发起请求前
统一设置代理（`InstrumentSyncManager` 有代理配置时透传，关闭时显式置空），并顺带修 `sync_stock`（A 股）
同类隐患；该坑记入 `docs/testing/pages/data-management.md` 历史雷区。

### 2. 目录落库：复用 `stock_instruments`，不建新表

- `asset_class='stock'`、`instrument_class='equity'`、`venue ∈ {XNYS, XNAS}`、`currency='USD'`、
  `lot_size=1`、`board=NULL`（美股无 A 股板块语义）
- 唯一键 `(venue, raw_symbol)` 与 upsert 键一致；ticker 原样保留大小写（Nasdaq Trader/新浪均为大写）
- 退市：本次列表里没有、库里仍 `active` 的 XNYS/XNAS 行 → `status='delisted'`，`delisted_at` 留空
  （Nasdaq Trader 目录不提供退市日期，与北交所同口径）；**不物理删除**
- 校验/过滤不通过的 ticker（ETF、名称关键词命中、`$` 优先股、格式非法）→ 跳过并计数，同步结果返回
  `skipped` 与前 5 个样例，**不静默丢弃**

### 3. 美股采集是「全历史覆盖写」，不提供 inc

`stock_us_hist_sina(adjust="qfq")` 每次返回**全历史**并现场重算复权因子。若只把最近 N 天写进 parquet，
同一文件里会出现「旧行的旧复权基准 + 新行的新基准」的混合数据，回测无法自洽。

因此美股采集**只允许 full 语义**：

- 请求永远按 `1900-01-01 ~ 今天` 抓全历史（provider 内部会 clamp 到真实上市日）；
- 落库走 `parquet_bars.save_bars`（按 timestamp 去重 keep=last），整段覆盖，幂等；
- 调用方传 `start/end` 或 `mode=inc` → 400 `us_collection_full_only`，不给「看起来像增量」的假入口；
- 代价是单只 2 次请求（历史 + 复权因子）、全市场约 5200 只 → 小时级任务；用「仅未采集」范围
  与协作式停止控制规模。

### 4. 能力矩阵与币种

- `markets/capabilities.py::_READY["collection"]` 增加 `("stock", "XNYS"|"XNAS", "equity")`
- `markets/catalog.py` 的 `InstrumentClassSpec.currency` 是资产级单值（stock=CNY），无法表达美股 USD。
  最小改动：新增 `VENUE_CURRENCY = {"XNYS": "USD", "XNAS": "USD"}`，`get_asset_catalog()` 的每个
  venue 项输出 `currency` 字段；前端展示优先用目录行 `attributes.currency`，能力矩阵只做放行。
  不重构成「market 维度能力 entry」（Phase 3 讨论过，本次改动面太大且非必要）。

### 5. 覆盖率 = 目录 join parquet footer，不新建状态表

- 单页批量：`GET /data/stock/coverage?market=us&instrument_ids=...`（≤200 个/次），按页查询，
  **不逐行发请求**
- 全市场汇总：`GET /data/stock/coverage/summary?market=us`（目录 count + `get_storage` + 已采集集合，
  进程内 60s TTL 缓存）
- 「采集中 / 失败」来自最近一次 `download_us` 任务的 task detail（已有 `task_details` 表），
  任务记录删除后自然回到「未采集 / 已采集」两态 —— 事实源仍是 parquet，过程状态只是日志

## 采集任务契约

| 字段 | 值 |
|------|-----|
| `task_type` | `download_us` |
| `params.asset_class` / `params.market` | `stock` / `us` |
| `params.symbols` | 本次标的完整 ID 列表（含 scope=market 展开后的清单） |
| `params.scope` | `symbols`（选中）/ `market`（全市场按目录展开） |
| `params.only_missing` | `scope=market` 时是否只取「未采集」标的（用覆盖率服务的一次扫描减去已采集集合） |
| `params.venue` | 单市场任务记 `XNYS`/`XNAS`；跨两所（`scope=market` 或同时选中）记 `null`（同一数据源同一适配器）；A 股 + 美股混选 → 422 `mixed_stock_market` |
| 进度 | `update_progress(current=instrument_id, completed, total, failed, interval="1d")` |
| 失败 | 单只失败记 `failed` + 原因进 task detail，不中断整批；全部失败才 `fail_task` |
| 停止 | `POST /api/v1/data/tasks/{id}/cancel` 协作式取消：置内存标志，循环在每只标的前检查并 `fail_task("用户取消")` |
| 通知 | `task_manager._describe_task` 增加 `download_us` → 「美股日线」标签，避免通知里出现内部类型名 |

## 前端显示形式

### 1. 「行情标的」页签（`?asset=stock&tab=symbols`）

- 顶部新增市场 Segmented：`A 股`（`market=cn_a`）/ `美股`（`market=us`），默认 A 股；切换即改
  `/data/instruments?asset_class=stock&market=...` 重新拉目录（互不混排）
- 美股列：`ticker`（+ 名称副行）/ `交易所`（XNYS·XNAS chip）/ `货币`（USD）/ `状态` / **`日线`** /
  `★` 自选组
  - `日线` 列 = 状态 chip + 最新日期：`已采集 · 2026-12-11`（绿）/ `未采集`（灰）/
    `采集中`（蓝，脉冲）/ `失败`（红，hover 显示原因）
  - 数据来自 `GET /data/stock/coverage`，**每页一次**批量请求；任务运行中按 5s 静默重查当前页
- 工具栏：`同步标的`（`asset_class=stock&market=us`）/ `采集未采集` / `刷新`
- 筛选 chips：`全部 / 已采集 / 未采集 / 失败`；**只过滤当前页**（页脚注明），服务端不做全量排序筛选；
  批量入口固定为工具栏「采集未采集」（由后端按目录差集展开，前端不自己算数量）
- 行内动作：`采集`（单只，直接创建 `download_us` 任务并跳转/提示，不弹表单）
- 空态：目录为空时提示「先同步美股标的」，并给按钮；不得伪造标的

### 2. 「数据采集」页签（`?asset=stock&tab=collection`）

现有「A 股 / 美股」市场分段保留，美股分支改为**目录驱动**：

- 标的来源：目录搜索下拉（`/data/instruments?asset_class=stock&market=us&q=`），值为完整 ID；
  **不再要求手输 ticker**（手输仅保留在 `/market/us/daily-klines/download` 单只接口，不在本页）
- 范围 Segmented：`选中标的` / `全部美股` / `仅未采集`
- 口径条：`日线 · qfq 前复权 · 全历史覆盖`（说明不提供增量）
- 开始后：顶部「本次任务」条按 2s 轮询（复用现有轮询逻辑），展示 `已完成/总数 · 当前 ticker`
- 「采集任务」表只列 `download_us`：任务（首个 ticker 等 N 只 · qfq）/ 状态 / 进度 /
  备注 / 操作（停止、删除）；行可展开失败明细（task details），带「重试失败项」按钮
  （把失败 ID 重新提交为一个新任务）
- A 股分支（cn_a）行为零改动

### 3. 「数据质量」与「历史行情浏览」页签

- 均增加市场 Segmented（A 股 / 美股），默认 A 股
- 归档：后端 `stock_archive_service` 按 `market` 分派 parquet store（US 用 `US_TZ` 还原交易日）；
  美股归档列与 A 股一致（timestamp / OHLCV / amount 为空显示 `—`）
- 质量：`GET /data/quality/kline?market_type=stock&market=us`，连续性用美股节假日日历
  （`market/us/calendar.py::us_trade_days_between`），不再按工作日近似；一致性维仍 `skipped`（只有 qfq 一种口径）

### 4. 首屏水位卡（`AssetWatermarkStrip`）

股票水位卡按市场拆两行 KPI（`A 股` / `美股`：行数 · 标的数 · 日期区间），数据来自
`GET /data/archive/watermark?asset_class=stock&market=cn_a|us`；**不得把美股行数算进 A 股卡**。

## 错误处理与边界

- 目录空/行数低于下限 → 视为数据源异常，拒写并报错（防把目录刷空）
- 单个 ticker 格式非法 → 跳过 + 计数 + 样例，不中断同步
- 采集标的必须在目录内（`resolve_collection_instruments` 既有约束）；目录外 ticker 走单只接口，
  不进任务
- 上游新浪失败（空数据/网络/复权因子异常）→ 单只 `failed` + 原因，不写空 parquet，不覆盖既有文件
- A 股（含北交所）+ 美股混选同任务 → 422 `mixed_stock_market`（两套数据源/复权口径不能混）；
  XNYS + XNAS 可同任务（同一新浪源），`params.venue` 记 `null`
- 美股请求带 `start/end` 或显式 `mode=inc` → 400 `us_collection_full_only`（默认 mode 视为 full）
- 服务重启：任务置 failed（现有补偿扫描），用户用「仅未采集」重跑，幂等覆盖

## 测试计划

全部 mock 网络，不真联网：

- `us_sync`：两个 txt 文件解析、Exchange 映射、ETF/名称关键词/`$` 优先股跳过计数、空列表拒写、
  退市标记不清库、请求前代理置空
- `sync_stock(market=)` 分派 + `InstrumentSyncManager` per-target 状态互斥、调度/兜底遍历目标键
- `us_collection`：单只失败不中断、全失败才 fail_task、整段覆盖幂等、dataset 唯一、拒绝 start/end/inc
- `/data/download`：美股分派、混市场 422、scope=market 展开目录、crypto 仍走原链路
- coverage：缺失返回未采集、footer 统计正确、summary 缓存
- 归档/质量 market=us：交易日按 ET 还原、qfq 口径披露
- 前端：`bun run build`；`node docs/testing/check-coverage.mjs` 全绿

## 对现有代码的影响面

| 层 | 改动 |
|----|------|
| 目录 | `collector/services/us_sync.py`（新）；`stock_sync.py` 拆 `sync_stock_cn_a` / 按 market 分派 |
| 同步管理 | `services/instrument_sync.py` 状态键扩为 `asset_class[:market]`；`settings/routes.py` 增 `market` 参数；`core/scheduler.py` / `core/lifespan.py` 目标遍历 |
| 采集 | `collector/services/us_collection.py`（新）；`collector/api/data.py` 市场分派 + `scope`；`schemas/data.py` 请求模型扩展 |
| 覆盖 | `collector/services/stock_coverage_service.py`（新）+ `collector/api/data.py` 两个只读端点 |
| 能力矩阵 | `markets/capabilities.py`（collection 放行 XNYS/XNAS）；`markets/catalog.py` venue 增加 currency |
| 归档/质量 | `collector/services/stock_archive_service.py` 按 market 分派；`quality/stock_quality_service.py` 按 venue 分派 spec/日历 |
| 前端 | `StockSymbolsPane`（市场切换 + 日线列 + 行内采集）、`StockCollectionPane`（美股目录化 + 失败重试 + 停止）、`StockQualityPane`/`StockArchivePane`（市场切换）、`AssetWatermarkStrip`（按市场）、`dataApi.ts`、i18n |
| 文档 | `docs/testing/pages/data-management.md` 验证项 + 历史雷区 |

## 验收标准

1. `POST /api/v1/system/sync-symbols?asset_class=stock&market=us` 后，`GET /data/instruments?asset_class=stock&market=us` 返回数千条 XNYS/XNAS 标的（ticker/名称/交易所/状态）
2. 「行情标的 · 美股」页显示目录 + 每只的 `日线` 状态与最新日期；筛选「未采集」后能看到真实缺口
3. 单只「采集」与「全部美股 / 仅未采集」都产生 `download_us` 任务，进度逐标的推进，失败明细可查看并可重试
4. 采集落盘 `stock/{XNYS|XNAS}/klines/1d/{ticker}.parquet`，`market_data_datasets` 中
   `source=akshare_sina_us / adjust=qfq / 1d` 每只唯一
5. 任务终态通知显示「美股日线」而非内部类型名；运行中任务可停止（停止后已采数据保留）
6. 归档/质量页切美股市场可用；股票水位卡把 A 股与美股分开统计
7. 回归：A 股采集、目录、归档、质量行为不变；加密/期货零改动；`pytest` 全绿、`bun run build` 通过、
   `node docs/testing/check-coverage.mjs` 全绿

## 风险

- **Nasdaq Trader 目录格式**：管道符文本可能新增列 / 改列名 / 调整 `File Creation Time` 行位置；
  解析按列名取值而非列序，缺关键列时抛错拒写，不猜。若接口改版只改解析，不动架构
- **新浪 qfq 全历史重算**：价格会随下载时点整体平移（既有 Phase 1 已披露）；本设计用「全量覆盖」避免
  同一文件内基准混杂，代价是每次都要整段重下
- **全市场规模**：约 5200 只 × 2 请求，小时级；用「仅未采集」+ 协作式停止控制，不承诺预估耗时
- **流动性差的小票**：新浪返回空/异常时单只失败并保留原因，不写空文件、不伪造成功
- **ticker 形态**：份额类后缀（`BRK.B`）已实测可用；`$` 优先股一律跳过并计数，避免脏 ID 进目录后采集必然失败
