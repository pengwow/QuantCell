# 数据采集身份迁移实施计划（阶段 2）

> 依据：`docs/superpowers/specs/2026-12-07-collector-instrument-identity-design.md`

## Task 1: collection 能力矩阵

- `backend/markets/capabilities.py` 增加 `collection` feature 与 ready 组合；
- `backend/markets/selection.py` 的 `FEATURES` 消费方无需改；
- 测试矩阵完整性、ready 数量、reason `futures_collection_not_ready`；
- `backend/markets/routes.py` 返回的 features 自动包含 collection。

## Task 2: 存储路径解析器

- 新建 `backend/collector/services/storage_paths.py`：
  - `CryptoMarket`（spot/um/cm）推导；
  - `pool_kline_path(root, instrument_id, interval)`；
  - `pool_deriv_path(root, instrument_id, kind, interval?)`；
  - `legacy_kline_path(root, market, interval, raw)` 与 `is_legacy_path`；
  - `stock_kline_path(root, instrument_id)`。
- 路径测试：spot/swap/stock、大小写、`-PERP` 反解、旧路径识别。

## Task 3: 下载请求与路由

- `DownloadCryptoRequest` 改为 `instrument_ids` 唯一身份，`extra="forbid"`；
- 新增 `collector/services/instrument_resolver.py`：
  - 解析 ID → 资产类别/Venue/class/raw/market；
  - 校验 active、同资产类别、futures 拒绝；
- `/data/download` 与 `/data/download/crypto` 用新契约；
- 任务参数写 `instrument_ids / venues / asset_class / data_type`，不再写 `exchange`。

## Task 4: 任务明细与模型

- `task_details` 增加 `instrument_id`（nullable，新任务必填）；
- 唯一约束改为 `(task_id, instrument_id, interval)`，保留 `symbol` 列；
- `TaskBusiness` 创建/更新明细、进度聚合按 instrument_id；
- 任务列表/详情返回 `instrument_ids / symbols / venues`。

## Task 5: 下载执行与跨 Venue 分组

- `DataService.async_download_crypto` 按 `venue` 分组；
- 每组反解 raw，调用现有 `CryptoDataDownloader`，保存目录用 `storage_paths`；
- 进度 current 用 `instrument_id`；跨组并发受 `max_workers` 约束；
- 旧 `exchange` 字段彻底不读。

## Task 6: 数据池身份迁移

- `data_pools` 增加 `migration_status/migration_error`；
- `DataPoolAsset.asset_id` 改存 ID；成员 API 只接受 `instrument_ids`；
- `GET /data-pools/collection/symbols` 返回 `instrument_ids` / `direct_instruments`，
  旧字段保留一个版本；
- 数据池业务测试。

## Task 7: 归档读取兼容

- `archive_service` / `kline_browse_service` / `kline_storage_stats` 读取新路径优先；
- legacy 文件只读展示、不参与覆盖判断；
- `GET /archive/symbols` 返回 `{instrument_id, venue, legacy}`。

## Task 8: 迁移脚本

- 新建 `backend/collector/scripts/migrate_collector_instrument_identity.py`；
- 任务/明细/数据池/Parquet manifest 四段；
- dry-run/apply/幂等/unresolved/conflict；
- 单测与临时 DB 演练。

## Task 9: 前端采集页

- `CollectionPane` 用 `MarketSelectionFields(feature="collection")` + `InstrumentSelect`；
- 提交 `instrument_ids`；
- 任务表/详情读新字段，旧任务回退 raw；
- `StockCollectionPane` 提交 ID（适配器内部反解）；
- 数据池管理接口切 ID（如涉及）。

## Task 10: 文档与全量验证

- 更新 `docs/testing/pages/data-management.md`；
- 迁移演练记录；
- 后端定向回归 + 前端 tsc/eslint/vitest/build/i18n + docs 门禁。
