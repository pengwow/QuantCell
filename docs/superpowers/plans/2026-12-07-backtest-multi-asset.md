# 回测中心多资产发起实施计划

> **For agentic workers:** 按 Task 顺序执行；每个 Task 完成后跑对应验证，最后统一提交。禁止跳过迁移脚本测试，禁止留下 `trading_mode` 的回测链路引用。

**Goal:** 把回测发起从 CR 专用 `trading_mode` 改为 `asset_class + venue + instrument_ids`，CR/ST 可用、FU 置灰，并一次性迁移存量任务。

**Architecture:** 后端新增 `backtest/markets.py` 能力描述符与只读接口，schema/routes/engine/service 共用同一套资产类别推导；前端新增 `marketCapabilities.ts`，表单按描述符渲染。旧任务通过独立脚本重写 DB 与 `task_*.json`。

**Tech Stack:** Python 3.15 + FastAPI + pytest/ruff；React 19 + antd 6 + TypeScript；本地 SQLite。

**Spec:** `docs/superpowers/specs/2026-12-07-backtest-multi-asset-design.md`

---

## 前置条件

- 工作树干净；`feat/python-3.15` 已合入 spec。
- 后端使用主 checkout `backend/.venv`；测试需要真实 DB 时设 `DB_FILE`。
- 备份：`data/quantcell_sqlite.db` 与 `backend/data/backtest_tasks/`。

---

### Task 0: 基线

- [ ] 记录旧引用点：

```bash
cd backend
grep -rn "trading_mode" backtest/ --include='*.py' | wc -l
grep -rn "trading_mode\|market" frontend/src/pages/backtest --include='*.tsx' --include='*.ts' | wc -l
```

- [ ] 跑现有回测测试基线：

```bash
cd backend && DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m pytest tests/unit/backtest tests/test_backtest_data_integrity.py -q
```

---

### Task 1: 后端能力描述符

**文件**

- 新建 `backend/backtest/markets.py`
- 修改 `backend/backtest/routes.py`

- [ ] 在 `markets.py` 定义 `AssetClassSpec` / `InstrumentClassSpec` 常量（CR spot/swap、ST equity、FU disabled），提供 `get_capabilities()` 与 `resolve_selection(asset_class, venue, instrument_ids)`。
- [ ] `resolve_selection` 校验资产类别、Venue、ID 一致性、合约类别同质，返回 `{asset_class, venue, instrument_class, currency, settle}`。
- [ ] `routes.py` 新增 `GET /api/v1/backtest/capabilities`，返回 `{"asset_classes": [...]}`，不触 DB。
- [ ] 先用 Python 直接调用验证：

```bash
cd backend && .venv/bin/python -c "from backtest.markets import get_capabilities; print(get_capabilities())"
```

---

### Task 2: Schema 与创建校验

**文件**

- 修改 `backend/backtest/schemas.py`
- 修改 `backend/backtest/routes.py`
- 修改 `backend/instrument_migration.py`

- [ ] `BacktestConfig` 删除 `trading_mode` / `market` / `base_currency`；新增 `asset_class`、`venue`；保留其余字段，`extra="forbid"`。
- [ ] 删除/改写 `_validate_cn_a_equity` 与 `_validate_instrument_ids_source` 中对 `trading_mode` 的依赖，改用 `asset_class` + `resolve_selection`。
- [ ] `routes.run_backtest`：
  - 在 try 之前处理 `pool_id`，按 `asset_class + venue` 校验成分；
  - 调 `resolve_selection`，把派生字段写入 `backtest_config_dict`；
  - FU 返回 400，不建任务。
- [ ] `instrument_migration.migrate_backtest_task_file` 改为按 `asset_class/instrument_class` 校验，兼容旧任务推导。
- [ ] 加最小单测后跑：

```bash
cd backend && .venv/bin/python -m pytest tests/unit/backtest -q
```

---

### Task 3: 引擎、预检、服务、报告、CLI

**文件**

- `backend/backtest/engine_service.py`
- `backend/backtest/precheck_service.py`
- `backend/backtest/service.py`
- `backend/backtest/report_service.py`
- `backend/backtest/cli.py`

- [ ] `engine_service.run_backtest`：`trading_mode` → `instrument_class`；A 股判断改 `asset_class == "stock"`；swap 判断改 `instrument_class == "swap"`。
- [ ] `precheck_service.precheck` 改收 `asset_class/venue/instrument_ids`，内部映射 candle_type；股票 `expected_path` 改为 parquet 路径。
- [ ] `backtest/routes.py` 的 `/precheck-data` 请求同步改字段。
- [ ] `service.py` 数据完整性检查去掉 `trading_mode/market`，按 asset class 推导。
- [ ] `report_service.build_config_rows` 用 `asset_class` 输出「资产类别 / Venue / 合约类别 / 币种」；A 股费用行不再依赖 `trading_mode`。
- [ ] `cli.py` 删除 `--trading-mode` / `--market` / `--base-currency`；从 `--instrument-ids` 推导，混类报错。
- [ ] 全量 grep 清零：

```bash
cd backend && grep -rn "trading_mode" backtest/ --include='*.py'
# 期望仅剩 Worker 无关文件或空
```

---

### Task 4: 存量迁移脚本

**文件**

- 新建 `backend/collector/scripts/migrate_backtest_configs.py`
- 修改 `backend/instrument_migration.py`（如需复用）

- [ ] 支持 `--dry-run` / `--apply` / `--default-venue` / `--overrides`。
- [ ] 重写 `backtest_tasks.backtest_config` 与 `data/backtest_tasks/task_*.json`；删除旧字段，写 `asset_class/venue/instrument_class/base_currency/settle`。
- [ ] 歧义任务不猜：保留 JSON，写 `migration_status="unresolved"`；报告列出 ID。
- [ ] 幂等；重复 apply 输出 0 changed。
- [ ] 用临时 SQLite + 临时任务目录单测覆盖：equity / crypto spot / crypto futures / SIM / 歧义。

```bash
cd backend && DB_FILE=/tmp/qc-backtest-migration-test.db .venv/bin/python -m collector.scripts.migrate_backtest_configs --dry-run
```

---

### Task 5: 后端回归 + 文档

- [ ] 新增/更新测试：
  - `tests/unit/backtest/test_markets.py`（能力与 resolver 矩阵）
  - `tests/unit/backtest/test_backtest_config_contract.py`（旧字段 422、FU 400、ST 约束）
  - `tests/unit/backtest/test_precheck_multi_asset.py`
  - `tests/unit/backtest/test_migrate_backtest_configs.py`
- [ ] 跑：

```bash
cd backend && DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m pytest tests/unit/backtest tests/test_backtest_data_integrity.py -q
.venv/bin/python -m ruff check backtest/ instrument_migration.py collector/scripts/migrate_backtest_configs.py
```

---

### Task 6: 前端能力模块与表单

**文件**

- 新建 `frontend/src/pages/backtest/marketCapabilities.ts`
- 修改 `frontend/src/api/index.ts`（`precheckData` 参数改为 `asset_class/venue`）
- 修改 `frontend/src/types/backtest.ts`（`BacktestConfig` 删除 `trading_mode/market/base_currency`）
- 修改 `frontend/src/pages/backtest/BacktestConfig.tsx`

- [ ] `marketCapabilities.ts`：拉取/缓存 `/backtest/capabilities`，提供 `getAssetSpec` / `validateSelection` 纯函数。
- [ ] `BacktestConfig` 删除 `tradingMode` 表单字段与 `exchange` 的旧用法，改为资产类别 + Venue + CR 合约类别。
- [ ] ST 直接选股：按 Venue 分页拉 `/data/instruments?asset_class=stock&venue=...&status=active&board=主板`，映射完整 ID；自选组 `getDataPools({ type: 'stock' })`。
- [ ] ST 周期固定 1d、资金方式固定 per_symbol、币种 CNY；CR 保持现货/永续与保证金。
- [ ] FU 卡整卡置灰，`aria-disabled` + 原因。
- [ ] 请求体改为 `asset_class/venue/instrument_ids/...`，预检改传新字段。
- [ ] `lastBacktestConfig` 升 v2，旧 v1 丢弃。

---

### Task 7: 详情页、类型与门禁

**文件**

- 修改 `frontend/src/pages/backtest/BacktestDetail.tsx`
- 修改 `frontend/src/types/backtest.ts`（详情/列表类型同步）

- [ ] 详情配置区改为资产类别 / Venue / 合约类别 / 币种；修掉 `equity` 显示成「现货」。
- [ ] 未迁移任务显示「旧配置待迁移」并禁用重跑（如已有重跑入口）。
- [ ] 跑：

```bash
cd frontend && npx tsc -b
npx eslint src/pages/backtest/ src/api/ src/types/backtest.ts
npx vite build
node scripts/i18n-audit.mjs --check
```

---

### Task 8: 验收文档与最终回归

- [ ] 更新 `docs/testing/pages/backtest.md`：新增 B35+ 验收项（CR/ST 切换、ST 1d、FU 置灰、旧任务迁移、详情字段）。
- [ ] 跑 `node docs/testing/check-coverage.mjs`、`node docs/design/check-spec.mjs`。
- [ ] 全量后端回归：`tests/unit/backtest`、`tests/unit/collector`、`tests/unit/db`。
- [ ] 手工验收：
  - CR 现有回测成功；
  - ST 直接选 `600519.XSHG` + 1d 成功，`000001.XSHG` 被拒；
  - FU 不可点击，curl 直提 400 且无任务行；
  - 迁移脚本 dry-run/apply 后旧任务详情可打开。
- [ ] 最后统一提交（`--no-verify`），合并 `feat/python-3.15`。

---

## 完成标准

- [ ] `grep -rn "trading_mode" backend/backtest` 为空（Worker 的 `trading_mode` 不受影响）。
- [ ] `POST /api/v1/backtest/run` 只接受 `asset_class + venue`。
- [ ] FU 在 UI/API 都不可提交。
- [ ] 存量任务迁移可重复执行且不猜 Venue。
- [ ] 前端/后端门禁全绿。
