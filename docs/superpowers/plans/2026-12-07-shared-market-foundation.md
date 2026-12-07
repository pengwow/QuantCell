# 共享市场基础与 Instrument 选择实施计划（阶段 1）

> **For agentic workers:** 按 Task 顺序执行；每个 Task 完成后跑对应验证，最后统一提交。禁止跳过 Worker 迁移脚本测试；禁止在交易/研究链路留下 `instrumentMode` 或旧市场字段。

**Goal:** 建立一份市场目录与功能能力矩阵，抽出共享市场选择字段组，把回测、Worker、research、Ensemble 的市场选择统一到 `asset_class + venue + instrument_class`，并把 Worker 存量配置一次性迁移到新契约。

**Architecture:** 后端新增 `backend/markets/` 领域包与 `GET /api/v1/markets/catalog`；回测保留适配层，Worker 换新 schema 与迁移脚本，research/Ensemble 只补提交校验。前端新增 `src/market/` 与 `MarketSelectionFields`，交易身份统一走 `InstrumentSelect`，raw 数据链路保留 `RawSymbolSelect`。

**Tech Stack:** Python 3.15 + FastAPI + pytest/ruff；React 19 + antd 6 + TypeScript；本地 SQLite。

**Spec:** `docs/superpowers/specs/2026-12-07-shared-market-foundation-design.md`

---

## 前置条件

- 工作树干净；当前分支基于 `50e689f4`。
- 后端使用 `backend/.venv`；需要真实 DB 时设 `DB_FILE`。
- 前端依赖已安装；命令在 `frontend/` 下执行。
- 备份：`data/quantcell_sqlite.db`（Worker 迁移前必须）。
- 阶段 2–5（采集/提醒/因子/RL）不在本计划内，不要顺手改它们的后端契约。

---

### Task 0: 基线与引用盘点

- [x] 记录旧引用规模：

```bash
cd backend
grep -R "market_type\|trading_config.get(\"exchange\"" -n worker --include='*.py' | wc -l
grep -R "SymbolSelect\|instrumentMode" -n ../frontend/src --include='*.ts' --include='*.tsx' | wc -l
```

- [x] 跑现有基线：

```bash
cd backend
DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m pytest \
  tests/unit/backtest/test_markets.py \
  tests/unit/backtest/test_backtest_config_contract.py \
  tests/unit/worker/test_worker_multi_symbol_assembly.py \
  tests/unit/worker/test_worker_price_plan_startup.py \
  tests/unit/research/test_research_routes.py \
  tests/unit/api/test_ensemble_routes.py \
  -q

cd ../frontend
npx tsc -b
npx vitest run src/utils/instrumentId.test.ts src/pages/backtest/marketCapabilities.test.ts
```

---

### Task 1: 后端市场目录与能力矩阵

**文件**

- 新建 `backend/markets/__init__.py`
- 新建 `backend/markets/catalog.py`
- 新建 `backend/markets/capabilities.py`
- 新建 `backend/markets/selection.py`
- 新建 `backend/markets/routes.py`
- 修改 `backend/main.py`
- 新建 `backend/tests/unit/markets/test_catalog.py`
- 新建 `backend/tests/unit/markets/test_capabilities.py`
- 新建 `backend/tests/unit/markets/test_selection.py`

- [x] `catalog.py` 定义 `AssetClass` / `InstrumentClass` / `Venue` 类型、资产类别规格、Venue 标签、instrument class 元数据（币种、结算、margin 支持、active spec 要求）、周期常量。
- [x] `catalog.py` 提供 `infer_asset_class(venue)`：未知 Venue 抛 `MarketSelectionError`，不默认 crypto。
- [x] `capabilities.py` 定义 `Feature = Literal["backtest","worker","research","ensemble"]`，用嵌套循环生成完整 venue × instrument class 矩阵；默认 `disabled`，只把首波 ready 组合覆盖为 `ready`。
- [x] 每个 disabled 条目必须有 `disabled_reason`；reason code 使用 spec 4.3 的稳定值。
- [x] `ensure_supported(feature, asset_class, venue, instrument_class)`：未知值/不支持组合统一抛 `MarketSelectionError(code, message)`。
- [x] 提供 `get_feature_markets(feature)`，返回该 feature 的扁平 market 列表，供回测别名与前端契约测试复用。
- [x] `selection.py` 定义 `MarketSelection`、`default_selection(feature, asset_class)`；只在唯一 ready venue/class 时返回值。
- [x] `routes.py` 提供 `GET /api/v1/markets/catalog`，返回 `{version, asset_classes, features}`，不触 DB。
- [x] `main.py` import 并 `include_router(markets_router)`。
- [x] 单测覆盖：目录结构、版本、三元组唯一、完整笛卡尔积、ready/disabled、未知组合、`infer_asset_class`。

验证：

```bash
cd backend
.venv/bin/python -c "from markets.catalog import get_catalog; import json; print(json.dumps(get_catalog(), ensure_ascii=False)[:200])"
.venv/bin/python -m pytest tests/unit/markets -q
```

---

### Task 2: 回测适配与 `/capabilities` 兼容

**文件**

- 修改 `backend/backtest/markets.py`
- 修改 `backend/backtest/routes.py`（仅在需要时）
- 修改 `backend/tests/unit/backtest/test_markets.py`
- 修改 `backend/tests/unit/backtest/test_backtest_config_contract.py`

- [x] 删除 `backtest/markets.py` 中重复的资产类别/Venue/周期常量，改为从 `markets.catalog` 导入。
- [x] `resolve_selection` 在标的级校验前调用 `ensure_supported("backtest", asset, venue, class)`；标的 class 仍由完整 ID 推导。
- [x] 保留 `MarketSelectionError` re-export，现有测试 import 不破。
- [x] `infer_asset_class` 改为 re-export 共享实现。
- [x] `get_capabilities()` 从 `get_feature_markets("backtest")` + 目录重建旧嵌套形状；`/api/v1/backtest/capabilities` 响应保持旧字段。
- [x] 契约测试：新旧端点回测部分逐项一致；FU 仍 400；ST 仍校验 `cn_a_share_spec`。

验证：

```bash
cd backend
.venv/bin/python -m pytest tests/unit/backtest/test_markets.py tests/unit/backtest/test_backtest_config_contract.py -q
```

---

### Task 3: Worker 新契约与内部收口

**文件**

- 修改 `backend/worker/schemas.py`
- 修改 `backend/worker/models.py`
- 修改 `backend/worker/routes.py`
- 修改 `backend/worker/strategy_manager.py`
- 修改 `backend/tests/unit/worker/test_worker_protocol.py`（或新增 `test_worker_market_contract.py`）
- 修改 `backend/tests/unit/worker/test_worker_price_plan_startup.py`
- 修改 `backend/tests/unit/api/test_worker_price_plan_api.py`

- [x] `TradingConfig` 删除 `exchange` / `market_type`，新增 `asset_class` / `venue` / `instrument_class`；保留 `trading_mode`。
- [x] `TradingConfig` 加 `ConfigDict(extra="forbid")`；`venue` 用 `field_validator` 做 `strip().upper()`。
- [x] `TradingConfig` 允许可选的 `migration_status` / `migration_error`，仅作迁移元数据，不参与执行。
- [x] `Worker.to_dict()` 顶层输出 `asset_class` / `venue` / `instrument_class`，删除 `exchange` / `market_type`。
- [x] `worker/routes.py`：
  - create/update/start 调 `ensure_supported("worker", ...)`；start 兜底存量非法配置；
  - `GET /api/workers/{id}/state` 输出新字段；
  - `/optimize` 的 `candle_type` 由 `instrument_class` 推导。
- [x] `worker/strategy_manager.py`：
  - 所有 `trading_config.get("exchange")` → `venue.lower()`；
  - 所有 `market_type` 读取 → `instrument_class`；
  - `start_rl_live` / `start_crypto_live` / `_assemble_rule_paper_driver` 参数改名 `instrument_class`，只接受 `swap`；
  - 删除 `_normalize_paper_market_type`；
  - 价格计划统一 helper：`swap → futures`，`spot → spot`。
- [x] 全仓 grep 清零 Worker 旧字段读取：

```bash
cd backend
grep -R "trading_config.get(\"exchange\"\|trading_config.get(\"market_type\"\|\[\"market_type\"\]" -n worker --include='*.py'
```

验证：

```bash
cd backend
.venv/bin/python -m pytest \
  tests/unit/worker/test_worker_protocol.py \
  tests/unit/worker/test_worker_multi_symbol_assembly.py \
  tests/unit/worker/test_worker_price_plan_startup.py \
  tests/unit/worker/test_worker_price_plan_crud.py \
  tests/unit/api/test_worker_price_plan_api.py \
  -q
```

---

### Task 4: Worker 存量迁移脚本

**文件**

- 新建 `backend/collector/scripts/migrate_worker_configs.py`
- 新建 `backend/tests/unit/collector/scripts/test_migrate_worker_configs.py`

- [x] 脚本支持 `--dry-run`（默认）、`--apply`、`--db`；用 `sqlite3` 直连 `workers` 表。
- [x] 逐行读取 `trading_config`，已有完整新字段则跳过；半新半旧也按 unresolved 报告。
- [x] 转换规则严格按 spec 5.4：spot / future / margin / paper+PERP / 股票期货 Venue / 未知 Venue / 空 ID。
- [x] unresolved 记录保留旧字段，写 `migration_status="unresolved"` 与 `migration_error`。
- [x] 报告输出 `scanned / changed / unchanged / unresolved / errors`；dry-run 不写库；apply 幂等。
- [x] 单测用临时 SQLite 建 `workers` 表，覆盖：crypto spot、crypto swap、paper+PERP、margin、未知 venue、重复执行。

验证：

```bash
cd backend
DB_FILE=/tmp/qc-worker-migration-test.db .venv/bin/python -m collector.scripts.migrate_worker_configs --dry-run
.venv/bin/python -m pytest tests/unit/collector/scripts/test_migrate_worker_configs.py -q
```

---

### Task 5: research / Ensemble 后端校验

**文件**

- 修改 `backend/research/schemas.py`
- 修改 `backend/research/routes.py`
- 修改 `backend/api/ensemble_routes.py`
- 修改 `backend/tests/unit/research/test_research_routes.py`
- 修改 `backend/tests/unit/research/test_trial_to_backtest.py`
- 修改 `backend/tests/unit/api/test_ensemble_routes.py`

- [x] `ResearchCreateReq` 的映射校验从“仅 strategy”改为“只要提供 `instrument_ids` 就校验”。
- [x] research 创建会话：从 `instrument_ids` 推导 venue，由 `candle_type` 映射 class，调 `ensure_supported("research", ...)`；缺 `instrument_ids` 的旧请求跳过。
- [x] `_run_backtest_task` 的 `infer_asset_class` 改从共享模块导入。
- [x] Ensemble：从 `instrument_id` 推导 venue，由 `candle_type` 映射 class，调 `ensure_supported("ensemble", ...)`；class 与 `candle_type` 不一致 400。
- [x] 市场错误 `detail` 用纯字符串，避免前端 `ApiError` 把对象显示成 `[object Object]`。

验证：

```bash
cd backend
.venv/bin/python -m pytest \
  tests/unit/research/test_research_routes.py \
  tests/unit/research/test_trial_to_backtest.py \
  tests/unit/api/test_ensemble_routes.py \
  -q
```

---

### Task 6: 前端市场模块与共享字段组

**文件**

- 新建 `frontend/src/market/types.ts`
- 新建 `frontend/src/market/catalog.ts`
- 新建 `frontend/src/market/useMarketCatalog.ts`
- 新建 `frontend/src/market/selection.ts`
- 新建 `frontend/src/market/MarketSelectionFields.tsx`
- 新建 `frontend/src/market/index.ts`
- 修改 `frontend/src/api/index.ts`
- 新增 `frontend/src/market/selection.test.ts`
- 新增 `frontend/src/market/MarketSelectionFields.test.tsx`
- 修改 i18n 资源文件

- [x] `types.ts`：`AssetClass` / `InstrumentClass` / `MarketFeature` / `MarketSelection` / `MarketCatalog`。
- [x] `catalog.ts`：`fetchMarketCatalog()` 调 `GET /api/v1/markets/catalog`；模块级 Promise 缓存；失败清缓存；`reloadMarketCatalog()`。
- [x] `useMarketCatalog.ts`：返回 `{ catalog, loading, error, reload }`。
- [x] `selection.ts`：按 feature 过滤、`ready` 判定、`defaultSelection`、`isSelectionSupported`。
- [x] `MarketSelectionFields.tsx`：
  - 默认字段名 `asset_class / venue / instrument_class`；
  - 支持 `fieldNames`、`assetClassVariant`、`showInstrumentClass`、`venueFilter`、`disabled`、`onSelectionChange`、`children`；
  - 资产类别变化清空依赖字段；单一 ready venue/class 自动填充；
  - disabled 当前值保留并报错，不在目录中的旧值清空；
  - 目录失败禁用字段并提供重试；
  - 不调用提交 API。
- [x] `src/api/index.ts` 增加 `marketApi.getCatalog`，沿用现有 `apiRequest` 解包。
- [x] i18n 新增 spec 6.7 的 key；资产类别/class 用 key 映射，Venue 用后端 label。

验证：

```bash
cd frontend
npx tsc -b
npx vitest run src/market
```

---

### Task 7: `InstrumentSelect` 与身份工具

**文件**

- 新建 `frontend/src/components/InstrumentSelect.tsx`
- 新建 `frontend/src/components/useSymbolSource.ts`
- 修改 `frontend/src/components/SymbolSelect.tsx`（复用 hook，保留旧行为）
- 修改 `frontend/src/pages/research/ResearchNewDrawer.tsx`（仅更新直接调用 builder 的参数）
- 修改 `frontend/src/utils/instrumentId.ts`
- 修改 `frontend/src/utils/instrumentId.test.ts`
- 新增 `frontend/src/components/InstrumentSelect.test.tsx`

- [x] 从 `SymbolSelect` 抽出标的源加载/缓存/自选组展开 hook `useSymbolSource`；`SymbolSelect` 行为不变。
- [x] `InstrumentSelect` 只返回 `InstrumentId` / `InstrumentId[]`；入参 `assetClass / venue / instrumentClass / mode / source / allowPools / disabled`。
- [x] crypto 必须同时有 venue/class；stock 可省略 venue，由代码段推导；futures 本阶段无可选项。
- [x] raw → ID 映射：crypto spot `code.VENUE`、crypto swap `code-PERP.VENUE`、stock `code.XSHG/XSHE`；自选组展开后同样转换；去重。
- [x] `buildCryptoInstrumentId(raw, venue, instrumentClass: 'spot'|'swap')` 改签名；删除旧 `marketType` 参数。
- [x] 更新 `SymbolSelect` 内部对 `buildCryptoInstrumentId` 的调用，显式传 `spot` / `swap`；更新 `ResearchNewDrawer` 两处直接调用（factor/strategy 预检）为 `values.candle_type === 'future' ? 'swap' : 'spot'`；更新 `instrumentId.test.ts`；补 `InstrumentSelect.test.tsx`（spot/swap/stock/缺 venue/自选组）。
- [x] 本 Task 不迁移页面；`SymbolSelect` 继续服务现有调用方。

验证：

```bash
cd frontend
npx tsc -b
npx vitest run src/utils/instrumentId.test.ts src/components/InstrumentSelect.test.tsx
```

---

### Task 8: 回测页面迁移

**文件**

- 修改 `frontend/src/pages/backtest/BacktestConfig.tsx`
- 删除 `frontend/src/pages/backtest/marketCapabilities.ts`
- 删除 `frontend/src/pages/backtest/marketCapabilities.test.ts`
- 修改 `frontend/src/pages/backtest/BacktestConfig.css`（如需）
- 修改 `frontend/src/types/backtest.ts`（仅在类型受影响时）

- [x] `BacktestConfig` 用 `useMarketCatalog` 替换 `marketCapabilities` loader。
- [x] 市场区改为 `MarketSelectionFields`，`assetClassVariant="cards"`，`fieldNames={{ assetClass: 'assetClass', venue: 'venue', instrumentClass: 'instrumentClass' }}`。
- [x] 标的区改为 `InstrumentSelect` 多选；股票 `source` 继续按 Venue 过滤；自选组展开不再二次转换。
- [x] crypto 合约类别切换时清空已选标的；股票隐藏 instrument class 时自动填 `equity`。
- [x] 保留资金模式、股票池提示、费率、参数覆盖等页面逻辑。
- [x] 删除 `marketCapabilities.ts`；任何 `isPerpInstrumentId` 用法改用共享 selection helper。
- [x] 跑回测前端测试与 `tsc`。

验证：

```bash
cd frontend
npx tsc -b
npx vitest run src/market src/components/InstrumentSelect.test.tsx src/utils/instrumentId.test.ts
```

---

### Task 9: Worker 前端迁移

**文件**

- 修改 `frontend/src/components/worker/WorkerCreateModal.tsx`
- 修改 `frontend/src/components/worker/WorkerEditModal.tsx`
- 修改 `frontend/src/components/worker/StartPlanConfirm.tsx`
- 修改 `frontend/src/pages/worker/WorkerDetail.tsx`
- 修改 `frontend/src/pages/worker/Worker.tsx`
- 修改相关 CSS（仅布局需要时）

- [x] 删除 `MARKET_TYPES` 与 `exchange` / `market_type` 表单字段，改用 `MarketSelectionFields`。
- [x] `venueFilter` 用当前启用的交易所列表；单一 ready venue/class 自动选中。
- [x] 标的区改用 `InstrumentSelect` 多选。
- [x] 提交 `trading_config` 改为 `asset_class / venue / instrument_class / trading_mode / instruments_config / interval`。
- [x] 编辑初始值从新字段读取；遇到 `migration_status=unresolved` 时清空三个市场字段并禁用保存。
- [x] 价格计划预览和 `StartPlanConfirm` 把 `instrument_class=swap` 映射为 `market_type=futures`，spot 映射为 spot。
- [x] `WorkerDetail` / `Worker` 列表/摘要/筛选从 `trading_config.exchange / market_type` 改读 `venue / instrument_class`。
- [x] 删除所有 `watchedMarketType` / `watchedExchange` 旧命名，改成 `watchedVenue` / `watchedInstrumentClass`。

验证：

```bash
cd frontend
npx tsc -b
npx eslint src/components/worker src/pages/worker
```

---

### Task 10: research 页面迁移

**文件**

- 修改 `frontend/src/pages/research/ResearchNewDrawer.tsx`
- 修改 `frontend/src/pages/research/*.css`（如需）

- [x] 表单新增/改用 `MarketSelectionFields`，所有 scenario 都显示市场选择。
- [x] 标的区改用 `InstrumentSelect` 多选；form 字段改为 `instrument_ids`。
- [x] 提交时用 `instrumentIdToRawSymbol` 生成 `symbols`，同时提交 `instrument_ids`；`candle_type` 由 class 映射。
- [x] `copyFrom` 从 `instrument_ids` 推导 venue/class；旧会话无 ID 时留空，不猜。
- [x] 数据预检用反推的 raw symbols；factor/strategy/model 同一路径。
- [x] scenario 切换清空 `instrument_ids` 和 `venue`，避免跨场景残留。
- [x] 移除 factor 无 venue 的旧分支与相关文案。

验证：

```bash
cd frontend
npx tsc -b
npx eslint src/pages/research
```

---

### Task 11: Ensemble 与股票采集迁移

**文件**

- 修改 `frontend/src/pages/model/components/EnsembleWorkbench.tsx`
- 修改 `frontend/src/pages/data/panes/StockCollectionPane.tsx`

- [x] Ensemble：删除 exchange 文本框与 market_type 下拉，改用 `MarketSelectionFields` + `InstrumentSelect` 单选。
- [x] 提交仍只发 `instrument_id + candle_type`；`candle_type` 由 class 映射。
- [x] `btForm` 重置逻辑改为新字段；`btExchange` / `btMarketType` 删除。
- [x] StockCollectionPane：`SymbolSelect` → `InstrumentSelect`，`assetClass="stock"`，保留 favorites source。
- [x] 跑 `tsc` 与相关页面 ESLint。

验证：

```bash
cd frontend
npx tsc -b
npx eslint src/pages/model/components/EnsembleWorkbench.tsx src/pages/data/panes/StockCollectionPane.tsx
```

---

### Task 12: `RawSymbolSelect` 改名与清理

**文件**

- `git mv frontend/src/components/SymbolSelect.tsx frontend/src/components/RawSymbolSelect.tsx`
- 修改 `frontend/src/components/IndicatorAlertTab.tsx`
- 修改 `frontend/src/pages/factor/FactorCompare.tsx`
- 修改 `frontend/src/pages/model/components/RLTrainConfigForm.tsx`
- 修改 `frontend/src/pages/model/components/RLBacktestModal.tsx`
- 修改 `frontend/src/pages/data/panes/CollectionPane.tsx`
- 修改其他 raw 调用方（全仓搜索）

- [x] `RawSymbolSelect` 删除 `instrumentMode` 与相关分支，保留 `valueFormat` / `query` / `source` / `allowPools`。
- [x] 所有 raw 调用方只改 import/组件名，不改业务逻辑。
- [x] 删除 `SymbolSelect` 导出，不保留别名。
- [x] 全仓清零：

```bash
cd frontend
grep -R "SymbolSelect\|instrumentMode" -n src --include='*.ts' --include='*.tsx'
# 期望为空
```

验证：

```bash
cd frontend
npx tsc -b
npx vitest run src/components src/utils
```

---

### Task 13: 文档、迁移演练与全量验证

**文件**

- 修改 `docs/testing/pages/backtest.md`
- 修改 `docs/testing/pages/strategy-worker.md`
- 修改 `docs/testing/pages/research.md`
- 修改 `docs/testing/pages/model-hub.md`
- 修改 `docs/architecture/multi-market-instruments.md`（如身份/能力口径有变化）

- [x] 每个页面文档新增可执行验收项：市场字段来源、`InstrumentSelect`、disabled 组合、Worker 旧字段 422、research factor 市场上下文、Ensemble `candle_type`。
- [x] 记录迁移命令、备份路径、unresolved 处理步骤。
- [x] 迁移演练（临时 DB）：
  - dry-run；
  - apply；
  - 重复 apply 输出 `changed=0`；
  - unresolved 记录可读。
- [x] 后端全量定向回归：

```bash
cd backend
DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m pytest \
  tests/unit/markets \
  tests/unit/backtest \
  tests/unit/research \
  tests/unit/api/test_ensemble_routes.py \
  tests/unit/collector/scripts \
  tests/unit/worker/test_worker_protocol.py \
  tests/unit/worker/test_worker_multi_symbol_assembly.py \
  tests/unit/worker/test_worker_price_plan_startup.py \
  tests/unit/worker/test_worker_price_plan_crud.py \
  tests/unit/worker/test_worker_state.py \
  -q
```

- [x] 前端门禁：

```bash
cd frontend
npx tsc -b
npx eslint src
npx vitest run
npx vite build
node scripts/i18n-audit.mjs --check
```

- [x] 文档门禁：

```bash
cd ..
node docs/testing/check-coverage.mjs
node docs/design/check-spec.mjs
```

- [x] 手工验收：
  - 回测：crypto spot/swap + stock 各发起一条；FU 仍不可选。
  - Worker：新建/编辑/启动 swap；spot、OKX、股票被拒；unresolved 编辑页阻止保存。
  - research：factor/strategy/model 都能选市场；factor 提交带 `instrument_ids`。
  - Ensemble：crypto spot/swap 各跑一条；股票不可选。
  - `/api/v1/backtest/capabilities` 旧响应仍可用。
- [x] 统一提交（预提交钩子因沙箱不可用时显式说明并 `--no-verify`）。`docs/` 在 `.gitignore` 下，spec/plan 文档提交需 `git add -f`。

---

## 完成标准

- [x] `/api/v1/markets/catalog` 返回完整目录 + 四 feature 矩阵。
- [x] 四个页面市场字段全部来自共享组件，页面内无硬编码选项。
- [x] 回测/Worker/research/Ensemble 的标的字段均为 `InstrumentSelect`，无 `instrumentMode`。
- [x] Worker 旧请求 422；迁移脚本幂等且 unresolved 可追踪。
- [x] disabled 组合不可选；强行提交 400。
- [x] research factor 使用 `InstrumentSelect` 且提交 `instrument_ids`。
- [x] 后端定向测试、前端 Vitest、`tsc -b`、ESLint、`i18n-audit --check`、`docs/testing/check-coverage.mjs` 全绿。

---

## 风险提示

- Worker 的 `market_type` 读取点分散在 `strategy_manager.py` / `routes.py` / 价格计划链路；Task 3 完成后必须重新 grep，不能只看 schema。
- `migrate_worker_configs.py` 必须先 dry-run；unresolved 不能自动改写成 spot/swap。
- research factor 改为必须选市场是有意的行为变化；发布说明必须写清楚。
- 回测 `fieldNames` 是唯一 camelCase 表单名；不要顺手把回测表单改成 snake_case，避免草稿兼容问题。
