# 数据采集身份迁移实施计划（阶段 2）

> 依据：`docs/superpowers/specs/2026-12-07-collector-instrument-identity-design.md`
>
> 实施顺序调整：先落**存储分区**，再改**接口身份**。原因是 Parquet 写入一旦按
> Venue 分区，所有读取方必须同时兼容；反过来先改接口则会在旧布局上写出
> 「知道 Venue 却仍写无 Venue 文件」的谎言，并让混合 Venue 任务互相覆盖。
> 两段各自可独立发布、独立回滚。

## 已完成的公共基础

### Task 1: collection 能力矩阵 ✅

- `backend/markets/capabilities.py` 增加 `collection` feature 与 ready 组合；
- ready：crypto BINANCE/OKX spot+swap、stock XSHG/XSHE equity；futures 关闭
  （reason `futures_collection_not_ready`）；
- 测试矩阵完整性、ready 数量、reason；`/markets` 返回自动包含 collection。

### Task 2: 存储路径解析器 ✅

- `backend/collector/services/storage_paths.py`：新布局唯一拼路径入口；
- `crypto_kline_path` / `crypto_deriv_path` / `stock_kline_path` /
  `legacy_*` / `is_legacy_kline_path`；
- 路径测试 6 条。

## 阶段 2a：Parquet Venue 分区（内部改动，接口不变）

目标：同一 raw 在不同 Venue 不再互相覆盖；旧文件只读兼容；不改任何 HTTP 契约。

### Task 3: 写入按 Venue 分区 ✅

- `GetData.run` 用 `storage_paths.crypto_kline_path` 生成目录，
  Venue 取 `request.exchange.upper()`（`market` → spot/future）；
- `_async_download_other` 的衍生/归档写入用 `crypto_deriv_path`；
- 下载器仍收「目录 + raw」，不在下载器内部拼布局；
- 测试：spot/swap/两 Venue 同 raw 落不同文件。

### Task 4: 读取兼容（新路径优先，旧路径回退）✅

- `utils/data_utils._find_parquet_file` 增加 `venue` 可选参数：
  有 venue 走新路径；无 venue 时扫描 `crypto/*/{market}/klines/...`，
  命中 0 → 回退旧路径，命中 ≥2 → 抛显式歧义错误（附候选 Venue）；
- `ParquetDataProvider` 同口径（quality / factor / browse / CLI / agent 共用）；
- `backtest/data_provider.py`（`load_klines(venue=)` / `load_multiple(venue_by_symbol=)`）、
  `engine_service` / `hpo_trial_job` / `worker/lifecycle` 已把 `instrument_id` 里的
  venue 传下去；`rl_service` 仍走无 venue 扫描（歧义时显式报错）；
- 测试：新路径命中、旧路径回退、双 Venue 歧义报错。

### Task 5: 归档 / 浏览 / 统计 ✅

- `archive_service` / `kline_browse_service` / `kline_storage_stats`
  读取新路径优先，legacy 标记只读；
- `GET /archive/symbols` 返回 `{instrument_id, venue, legacy}`。

### Task 6: 存量文件回填 —— 取消（用户决定不迁移）

- 取消：存量文件永久只读兼容，新写入才按 Venue 分区；不写回填脚本。

### Task 7: 文档与回归 ✅

- `docs/testing/pages/data-management.md` 增加 D22b 与「历史雷区」条目；
- 后端定向回归 1367 passed（collector / quality / utils / backtest / factor / worker / jobs）。

> deriv / 归档（`fundingRate` / `openInterest` / `aggTrades` 等）仍是
> `{kind}/{market}/...` 无 Venue 布局。**决定不分区**：这两类只有 Binance 适配器
> （`fapi`/`dapi` + Binance Vision），写入方唯一就不会跨 Venue 覆盖；
> 接口层已限制非 K 线类型只收 BINANCE（422 `data_type_venue_not_supported`）。
> 等 OKX 衍生适配器接上再做「分区 + 读者双读」，那时才动
> `DerivCollector` / `ArchiveCollector` / `base_adapter` / `archive_service`。

## 阶段 2b：接口与前端身份（契约改动）

目标：采集请求、任务明细、数据池、采集页全部用 `instrument_id`；旧字段 422。

### Task 8: 请求契约与解析器 ✅

- `DownloadCryptoRequest` 改为 `instrument_ids` 唯一身份，`extra="forbid"`；
- 新增 `collector/services/instrument_resolver.py`：ID → 资产类别/Venue/class/raw，
  校验存在、active、同资产类别、`ensure_supported("collection", ...)`；
- `/data/download` 与 `/data/download/crypto` 用新契约；stock 分支直接收 ID；
- 任务参数写 `instrument_ids / symbols（展示）/ venues / markets / asset_class /
  data_type`，不再写 `exchange / candle_type / market`；
- 衍生数据类型保留可选 `settle`（ID 无法区分 um/cm），并限制单 Venue。

### Task 9: 任务明细模型 ✅（简化：不加列）

- 不加列：进度回调的 `current` 直接传 `instrument_id`，明细 `symbol` 列即身份，
  唯一约束 `(task_id, symbol, interval)` 天然区分同 raw 不同 Venue；旧行仍是 raw。

### Task 10: 数据池身份 ✅（决定不迁存储）

- `data_pools` 增加 `migration_status / migration_error`；
- `DataPoolAsset.asset_id` 存 ID；成员 API 只接受 `instrument_ids`；
- `GET /data-pools/collection/symbols` 返回 `instrument_ids`，旧字段保留一个版本。

### Task 11: 前端采集页 ✅

- `CollectionPane` 用 `MarketSelectionFields(feature="collection")` + `InstrumentSelect`；
- 提交 `instrument_ids`；任务表/详情读新字段，旧任务回退 raw；
- `StockCollectionPane` 直接提交完整 ID；数据池管理接口切 ID 未做（见 Task 10）。

### Task 12: 文档与全量验证 ✅

- 更新 `docs/testing/pages/data-management.md`；
- 迁移演练记录；
- 后端定向回归 + 前端 tsc/eslint/vitest/build/i18n + docs 门禁。
