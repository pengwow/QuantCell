# 多资产数据管理页 · 后端契约设计

> 状态：草案（2026-12-07）。前端已按本文的口径留好版式；后端按 §5 顺序接入，
> 接入时前端只换数据源，不改版式。

> 目标：股票 / 期货三个页签（采集 / 质量 / 归档）从「口径占位」切成真实数据时，
> 前端不改版式、后端不改调用形状。所有新端点都复用现有任务 / 归档基础设施，
> 不新起一套。

### 0. 通用约定

- 身份统一用 `instrument_id = SYMBOL.VENUE`（股票 `600519.XSHG`，期货 `RB2605.SHFE`），
  API 入参一律 `instrument_id`（不再用裸 symbol），加密保留旧 `symbol` 入参做兼容。
- 资产类别是显式参数 `asset_class=crypto|stock|futures`，缺省不推断（禁止按代码格式猜）。
- 读接口空集必须能区分「没数据」与「不支持」：返回 `supported: bool`（本轮已落在
  `GET /data/archive/watermark` 上，别用空数组表达不支持）。
- 写操作返回 `task_id`，任务生命周期沿用现有 `tasks` 表 + WS 进度 + 5s 轮询兜底。

### 1. 采集

| 端点 | 语义 | 实现要点 |
|---|---|---|
| `POST /api/v1/data/download` | 统一采集入口，`asset_class` 路由 | 现有 `/data/download/crypto` 迁入；股票 / 期货先返回 501 `{code, detail: "adapter_not_ready"}`；复用 `tasks`、`max_workers`、`mode=inc|full` |
| `GET /api/v1/data/tasks?asset_class=` | 任务列表按类别过滤 | `tasks.params.asset_class` 落库，不新加表 |

股票适配器落地顺序：日线（已有回测侧 `downloadCnADaily`，先抽成适配器）→ 分钟线 → 复权因子 → 公司行动。
期货：日盘夜盘 → 主力连续 → 换月标记 → 持仓量 / 结算价。

### 2. 质量

`GET /api/v1/data/quality/kline?market_type=&symbol=&interval=&start=&end=`

- 加密（`market_type` 缺省 `crypto`）：读 parquet，7 维扫描器现状不变。
- 股票（`market_type=stock`，`symbol=600519.XSHG`，只支持 `interval=1d`，其它周期 400）：
  读 parquet（`stock/{venue}/klines/1d/{code}.parquet`），复用 `KlineQualityService` 的完整性 / 有效性 / 唯一性；
  连续性按**工作日近似**（无交易日历，节假日会算缺口，`calendar=weekday_approx`）；
  一致性维显式 `status=skipped`（只有 raw 不复权，复权因子 / 公司行动未接），
  不参与 `checks_passed` / `checks_total`，`summary.skipped` 列出未评分维度。
  无数据返回 `status=empty`（前端引导先去采集），不渲染空表。
- 期货：`supported=false` + `status=unsupported`，不产出假分数。
- 时间口径：parquet 的 `timestamp` 是「交易日 00:00 CST」的 UTC 纳秒；日期区间
  按市场时区（`Asia/Shanghai`）解释，避免边界被 8 小时偏移挤掉。

### 3. 归档（读路径）

`GET /api/v1/data/archive/{symbols,data,meta/...}?asset_class=`

- `crypto`：现有 parquet 分支不变（`kind=kline` 走 `kline_browse_service`，7 种归档走
  `ArchiveService`）。
- `stock`：数据在 parquet（`stock/{venue}/klines/1d/{code}.parquet`），`collector/services/stock_archive_service.py`：
  - `market` 固定 `cn_a`，`symbol` 用 `instrument_id`（`600519.XSHG`）；
  - 只支持 `kind=kline` + `interval=1d`（其它 kind 400、其它周期返回空集）；
  - symbols = 库里有日线的 `instrument_id`；meta 现算（`file_count:0`、`storage_type:'sqlite'`，
    日期按 `Asia/Shanghai` 交易日）；data 按毫秒窗口分页，行字段
    `timestamp(ms)/open/high/low/close/volume/amount`；
  - 无数据 → `supported:true` + `meta:null`，与「确实没有这个标的」一致，不伪造。
- `futures`：归档根未接，`supported:false` + 空集。

`GET /api/v1/data/archive/watermark?asset_class=stock`

- 返回行数 / 标的数 / 交易日区间（真实 DB 聚合）；
- `storage` 为真实 parquet 文件体积、`storage_supported:true`、`total_bytes>0`；
  股票与加密同口径，不再有「SQLite 不统计字节」的特例。
- K 线统一存 parquet 的整体约定见 `2026-12-07-kline-storage-parquet-unified.md`。

### 4. 存储报告

前端已按类别分别请求 watermark（三次调用）。股票 / 期货的 `supported: false`
直接渲染「归档未接入」，无需新增端点；接入后同一弹窗自动出体积明细。

### 5. 迁移顺序（建议）

1. 统一 `instrument_id` 入参（已有目录为事实源）；
2. 归档 watermark / meta 的 `asset_class` 参数（本轮完成）；
3. 股票日线采集适配器 + 任务 params.asset_class；
4. 股票 7 维质量（交易日历先落，其余维复用加密实现）；
5. 期货同理，`market_klines` 直接带 `asset_class='futures'`。
