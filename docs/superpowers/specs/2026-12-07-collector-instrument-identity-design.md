# 数据采集身份迁移设计（阶段 2）

> **Status**: Approved（实施中）  
> **Created**: 2026-12-07  
> **Depends on**: `2026-12-07-shared-market-foundation-design.md`（阶段 1）  
> **Related**: `docs/architecture/multi-market-instruments.md`、`docs/testing/pages/data-management.md`

---

## 1. 背景

阶段 1 已把回测、Worker、research、Ensemble 的标的身份统一为完整 `instrument_id`，并建立
`backend/markets/` 的目录与能力矩阵。数据采集仍停留在旧契约：

- 前端采集表单提交 `symbols + exchange + market`，自选组展开为 raw symbol；
- `DownloadCryptoRequest` 同时有 `symbols / exchange / candle_type / market / asset_class`；
- 任务落库 `tasks.params` 只保存 raw symbols 与单个 exchange；
- Parquet 路径 `crypto/{spot|future}/klines/{interval}/{raw}.parquet` 没有 Venue 维度，
  `BTCUSDT` 在 BINANCE 与 OKX 会写同一文件；
- 自选组 `data_pool_assets.asset_id` 存 raw，跨 Venue 同名无法区分；
- 归档查询按 raw symbol 扫目录，无法证明文件属于哪个 Venue。

阶段 2 的目标是把采集链路迁到 `instrument_id`，并为存储补 Venue 维度，避免同名跨 Venue
串号。旧的 Parquet 只读兼容，无法证明 Venue 的文件隔离为 legacy。

## 2. 目标与非目标

### 目标

1. 采集请求只接受 `instrument_ids`，旧 `symbols / exchange / candle_type / market` 返回 422。
2. 一个采集任务可包含多个 Venue；后端按 Venue 分组执行，进度按完整 ID 汇总。
3. Parquet 新路径包含 Venue：`crypto/{VENUE}/{market}/klines/{interval}/{raw}.parquet`，
   衍生数据同口径。
4. 数据池成分改存 `instrument_id`，支持跨 Venue 同名。
5. 前端采集表单使用 `MarketSelectionFields` + `InstrumentSelect`。
6. 提供存量任务、明细、数据池与 Parquet 的迁移脚本（dry-run/apply/幂等）。
7. 归档读取兼容旧路径，但旧文件不能冒充某个 Venue。

### 非目标

- 不扩展 futures/stock 的采集能力；futures 仍为 `adapter_not_ready`。股票沿用现有适配器，
  只是身份改为 `instrument_id`。
- 不改变交易所下载器（Binance/OKX）的 raw 协议；只在边界反解。
- 不迁移定时任务调度器（`ScheduledTask`）的执行模型；其请求字段随采集契约一起改，
  但 cron/下次执行逻辑不动。
- 不做 Parquet 内容重写；只按 manifest 移动文件。

## 3. 市场能力与请求契约

### 3.1 `collection` feature

`backend/markets/capabilities.py` 增加 `collection` feature。矩阵仍为完整笛卡尔积，
只把下列组合标 ready：

| 资产类别 | Venue | instrument class | 状态 |
|---|---|---|---|
| crypto | BINANCE / OKX | spot / swap | ready |
| stock | XSHG / XSHE | equity | ready |
| futures | 全部 | futures | disabled，reason=`futures_collection_not_ready` |

采集页只从 `GET /api/v1/markets/catalog` 取选项，不硬编码交易所。

### 3.2 下载请求

`DownloadCryptoRequest` 改为：

```python
instrument_ids: list[str]          # 至少 1 个，完整 ID
data_type: str = "kline"
interval: list[str] = []
start: str | None
end: str | None
mode: str = "inc"
max_workers: int = 4
```

删除 `symbols / exchange / market / candle_type / asset_class`，`model_config = ConfigDict(extra="forbid")`。
`save_dir` 作为内部参数保留但不接受外部传入。

校验规则：

- 每个 ID 必须能被 `InstrumentId` 解析，且在 `crypto_instruments` / `stock_instruments` 中存在且 active；
- 一个任务内 `asset_class` 必须一致（crypto 或 stock）；混合返回 400 `mixed_asset_class`；
- crypto 的 `market` 由 instrument class + settle 推导：spot → `spot`，swap settle=USDT → `um`，
  settle=coin → `cm`；
- stock 仅允许 `data_type=kline` + `interval=1d`，沿用现有 `validate_stock_request`；
- futures → 400 `adapter_not_ready: futures`，不建任务。

### 3.3 API 路由

`POST /api/v1/data/download` 与 `POST /api/v1/data/download/crypto` 共用新 schema。
`/download/crypto` 保留路径兼容，但请求体同样只接受 `instrument_ids`；旧字段 422。
响应仍返回 `task_id`，额外带 `asset_class` 与 `venues` 供前端展示。

`GET /api/v1/data/tasks`、`/tasks/{id}/details` 的 `symbols` 字段改为返回
`instrument_ids` 与 `symbols`（raw，供展示/兼容），不再返回 `exchange`。

## 4. 存储布局

### 4.1 新路径

数据池 K 线：

```
{data_root}/crypto/{VENUE}/{spot|future}/klines/{interval}/{RAW}.parquet
{data_root}/crypto/{VENUE}/{fundingRate|openInterest}/{market}/{RAW}/*.parquet
```

股票：

```
{data_root}/stock/{VENUE}/klines/1d/{RAW}.parquet
```

`VENUE` 统一大写；`RAW` 为反解后的 raw symbol（永续去掉 `-PERP`）。路径由唯一模块
`backend/collector/services/storage_paths.py` 构造，禁止页面或下载器自行拼路径。

### 4.2 旧路径与只读兼容

旧路径：

```
{data_root}/crypto/{spot|future}/klines/{interval}/{RAW}.parquet
{data_root}/crypto/{fundingRate|openInterest}/{market}/{RAW}/*.parquet
```

- 读取端优先新路径；新路径不存在时才看旧路径。
- 旧路径文件只有在迁移 manifest 中能证明 Venue 时，才按该 Venue 参与完整性判断；
  否则标记 `legacy=true`、`venue=null`，归档页允许浏览，但 `precheck`/回测/采集覆盖判断
  不得使用它。
- 采集任务写新路径，不删除旧文件；迁移脚本负责移动/登记。

### 4.3 迁移 manifest

`data/migrations/collector_parquet_manifest.json`：

```json
{
  "version": 1,
  "files": [
    {"old": "crypto/spot/klines/1h/BTCUSDT.parquet", "new": "crypto/BINANCE/spot/klines/1h/BTCUSDT.parquet", "venue": "BINANCE", "reason": "task_history", "status": "planned"}
  ],
  "unresolved": [
    {"old": "...", "reason": "ambiguous_venue"}
  ]
}
```

- `planned` 文件在 apply 时移动；目标已存在且内容不同则冲突，保持原文件并标 `conflict`。
- 无法判定 Venue 的文件进入 `unresolved`，不移动。

## 5. 任务与明细

- `tasks.params` 以 `instrument_ids` 为事实源，同时记录 `venues`、`asset_class`、`data_type`；
  `symbols` 字段仅作为迁移期展示缓存，不再作为输入。
- `task_details` 新增 `instrument_id` 列（nullable，迁移期），新任务必填；`symbol` 列保留
  raw 供旧查询兼容。唯一约束从 `(task_id, symbol, interval)` 改为
  `(task_id, instrument_id, interval)`；迁移期用单独索引 + 迁移脚本校验重复。
- 进度汇总：同一任务内按 `instrument_id` 聚合；跨 Venue 分组并行，组内沿用现有并发限制。
- 任务列表/详情返回 `instrument_ids`、`symbols`、`venues`、`asset_class`，不再返回单一
  `exchange`。

## 6. 数据池

- `data_pool_assets.asset_id` 改存完整 `instrument_id`；`data_pools` 增加
  `migration_status` / `migration_error`（nullable）。
- `GET /api/data-pools/collection/symbols` 改为返回：
  - `data_pools[].instrument_ids`（完整 ID）；
  - `direct_instruments[]`（完整 ID）；
  旧的 `symbols` / `direct_symbols` 保留一个版本供未迁移调用方读取，但新前端不再使用。
- 自选组创建/编辑的成员接口只接受 `instrument_ids`；旧 raw 成员 422。

存量迁移规则：

| 池 type | 映射 |
|---|---|
| `spot` | raw → crypto spot；若 raw 在多个 active Venue 存在 → unresolved |
| `future` | raw → crypto swap（`-PERP`）；多 Venue → unresolved |
| `stock` | 六位代码 → `XSHG/XSHE` |
| 其它/未知 | unresolved |

## 7. 前端

- `CollectionPane` 使用 `MarketSelectionFields`（feature=`collection`）+ `InstrumentSelect`
  （多选）。股票请求沿用 `source`（目录 + 自选组），crypto 用 `query` 按 Venue 取标的。
- 提交 `instrument_ids`，不再提交 `symbols/exchange/market/candle_type`。
- 自选组选择直接展开为完整 ID，不经过 raw 二次转换。
- 提交前显示跨 Venue 提示（后端允许，但 UI 明示会分组执行）。
- `CollectionPane` 的任务表/详情从 `instrument_ids` 展示；旧任务回退 raw `symbols`。
- 股票采集 `StockCollectionPane` 已用 `InstrumentSelect`，阶段 2 只把提交从 raw 反解改为
  直接提交 ID（股票适配器内部反解）。

## 8. 迁移工具

新增 `backend/collector/scripts/migrate_collector_instrument_identity.py`：

```bash
cd backend
DB_FILE=$PWD/data/quantcell_sqlite.db python -m collector.scripts.migrate_collector_instrument_identity --dry-run
DB_FILE=$PWD/data/quantcell_sqlite.db python -m collector.scripts.migrate_collector_instrument_identity --apply
```

步骤：

1. 备份检查：拒绝在未提供 `--backup` 时 apply（脚本打印建议命令）。
2. 任务：`tasks.params.symbols + exchange + candle_type` → 生成 `instrument_ids`；
   `task_details` 回填 `instrument_id`；重复 ID/未知映射记 unresolved。
3. 数据池：按池 type + 目录映射 `asset_id`；多 Venue 同名记 unresolved。
4. Parquet：生成 manifest，apply 时移动文件；重复执行 `changed=0`。
5. 输出 `scanned/changed/unchanged/unresolved/conflicts`。

## 9. 测试与验收

### 后端

- `tests/unit/markets/test_capabilities.py`：`collection` 矩阵与 reason。
- `tests/unit/collector/test_download_contract.py`：新 schema、旧字段 422、混合资产类别 400、
  futures 400、跨 Venue 任务。
- `tests/unit/collector/test_storage_paths.py`：spot/swap/stock、新老路径、legacy。
- `tests/unit/collector/test_task_identity.py`：任务参数、明细列、进度聚合。
- `tests/unit/collector/test_migrate_collector_identity.py`：dry-run/apply/幂等/unresolved/文件冲突。
- 归档：旧路径只读、manifest 证明 Venue 后才参与覆盖。

### 前端

- `CollectionPane` 表单与提交单测；`InstrumentSelect` 跨 Venue 选择。
- `tsc -b`、`eslint src`、`vitest run`、`vite build`、i18n 审计。

### 验收

- 采集页只出 `collection` ready 组合；旧字段请求 422。
- 同一任务选 BINANCE + OKX 的 BTCUSDT，落两个 Venue 目录，进度分别可见。
- 旧 Parquet 只能在归档页以 legacy 浏览，不参与新任务覆盖判断。
- 迁移脚本 dry-run/apply/再次 apply 输出 changed=0，unresolved 可读。

## 10. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 移动 Parquet 丢数据 | 先生成 manifest + 目标存在冲突检测；apply 前强制备份；不覆盖 |
| 旧任务参数缺失 | 迁移脚本 unresolved，不默认 BINANCE；任务详情显示待迁移 |
| 跨 Venue 同名 raw | 路径含 Venue；数据池 unresolved 阻止静默合并 |
| 股票适配器仍收 raw | 只在适配器边界反解 `instrument_id`，不把 raw 写进新任务 |
| 回滚 | 回滚代码 + 恢复 DB/数据目录备份；新路径文件不删除，旧版本读不到但不会损坏 |

## 11. 发布顺序

1. 停采集任务与调度器，备份 SQLite + `data/source`。
2. 跑迁移脚本 dry-run，确认 unresolved/conflicts。
3. apply 数据池/任务；生成并 apply Parquet manifest。
4. 部署后端（markets collection + 新 schema + storage_paths）。
5. 部署前端（CollectionPane）。
6. 抽查 crypto 单 Venue、跨 Venue、stock 各一条采集任务与归档浏览。

## 12. 实施差异（2a/2b 落地时确认）

按「先存储、后接口」拆成两段落地，与本文原顺序不同；下列是实施中对设计的修正，
后续改这块前先看：

1. **Parquet 存量文件不迁移**（用户 2026-12-07 决定）：新写入只落
   `crypto/{VENUE}/…`，旧 `crypto/{spot|future}/klines/…` 永久只读兼容；
   因此不需要 manifest 回填脚本，`is_legacy_*` 判定保留给归档页展示。
2. **`task_details` 不加 `instrument_id` 列**：任务明细的 `symbol` 列本就按
   调用方传入的 `current` 落库，现在传的就是 `instrument_id`，唯一约束
   `(task_id, symbol, interval)` 天然区分同 raw 不同 Venue；旧行仍是 raw。
   列名保留（重命名要重建表，收益为零），读侧按「含 `.` = 完整 ID」区分。
3. **`settle` 是新增的请求字段**：`instrument_id` 只能区分 spot/swap，
   无法区分 USDT 本位（um）与币本位（cm）；`fundingRate` / `openInterest`
   保留可选 `settle`（um/cm，缺省 um），仅对衍生类型生效，其它类型传了直接 422。
   根治要给 crypto instrument 补 `settle` 元数据，不在本阶段。
4. **衍生/归档不做 Venue 分区，只放行 BINANCE**：`DerivCollector` 走
   `fapi`/`dapi`、`ArchiveCollector` 走 Binance Vision，当前只有 Binance 适配器。
   非 K 线数据类型选到其它 Venue 直接 422 `data_type_venue_not_supported`
   ——否则会拿 OKX 的符号去请求 Binance，建一个必失败的任务。
   因为写入方只剩 Binance，旧布局 `{kind}/{market}/{symbol}`、`{market}/{kind}/{symbol}`
   不存在跨 Venue 覆盖问题，**不需要分区**，也不需要读者改造。
   等 OKX 衍生适配器接上后再一起做「Venue 分区 + 读者双读」，那时才动
   `DerivCollector` / `ArchiveCollector` / `base_adapter` / `archive_service`。
   K 线不受此限。
5. **数据池仍存 raw，且不迁存储**（2026-12-08 决定）：池子成员是「用户收藏的标的」，
   不是执行身份；改为在 `GET /data-pools/collection/symbols` 带 `exchange/type` 时
   按标的目录过滤成员，保证前端映射出的 ID 一定存在。不指定市场时原样透传。
   代价：同一 raw 在 A 交易所收藏、却在 B 交易所选组时，该成员不出现在 B 的下拉里
   ——这是有意的（B 交易所确实没有它），不是丢数据。
6. **`/data/download` 的 `asset_class` 由标的目录反解**，请求里不再出现该字段；
   同一任务混资产类别 422 `mixed_asset_class`。
