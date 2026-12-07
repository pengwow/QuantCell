# 标的目录统一命名 实施计划

> **For agentic workers:** 按任务顺序执行，每个 Task 完成后跑对应验证命令；`- [ ]` 用于跟踪。
> **上游 spec:** `docs/design/2026-12-07-instrument-catalog-naming-design.md`（唯一依据）
> **范围:** 目录表命名/身份/迁移/API/CSV 导入；不含页面接股票、行情采集、期货数据。

**Goal:** 把 `crypto_symbols`、未落地的 `stock_symbols` / `futures_symbols` 统一成 `crypto_instruments` / `stock_instruments` / `futures_instruments`，三表共享 `instrument_id = SYMBOL.VENUE`，并提供 `/api/v1/data/instruments` 读接口。

**Architecture:** 三张物理表各自建模；`instruments` 只读视图做跨资产公共列查询；旧 `/data/crypto/symbols`、`/data/products` 保留适配层。迁移采用“建新表 + 拷贝 + 旧表降级 `crypto_symbols_legacy`”，不原地 ALTER。

**Tech Stack:** FastAPI + SQLAlchemy + Alembic + SQLite（测试）/ PostgreSQL（兼容）+ pytest + uv。

---

## File Structure

| 操作 | 文件 | 职责 |
|---|---|---|
| Create | `backend/collector/db/instrument_catalog.py` | 旧行 → 新行转换、ID 生成、状态映射（纯函数，单测入口） |
| Modify | `backend/collector/db/models.py` | `CryptoInstrument` / `StockInstrument` / `FuturesInstrument`；删 `CryptoSymbol` |
| Create | `backend/alembic/versions/54_instrument_catalog.py` | 建三表、迁 crypto、legacy 降级、建视图 |
| Modify | `backend/collector/services/data_service.py` | `CryptoSymbolService`→`CryptoInstrumentService`；查询/同步切新列 |
| Modify | `backend/collector/services/product_factory.py` | crypto/stock/futures fetcher 切新表，补 `total` |
| Modify | `backend/collector/services/symbol_sync.py` | 有效数量查询切 `status` |
| Modify | `backend/collector/api/data_pool.py` | 有效标的查询切 `status` / `instrument_class` / `venue` |
| Modify | `backend/backtest/routes.py` | 数据池 raw → `instrument_id` 改用新列 |
| Create | `backend/collector/services/instrument_service.py` | `/data/instruments` 列表/详情、视图查询、attributes |
| Create | `backend/collector/schemas/instruments.py` | Pydantic 响应模型 |
| Create | `backend/collector/api/instruments.py` | `GET /api/v1/data/instruments`、`/{instrument_id}` |
| Modify | `backend/collector/routes.py` | 注册 instruments 路由 |
| Create | `backend/collector/scripts/import_instruments.py` | 股票 CSV 导入（dry-run / upsert） |
| Modify | `backend/collector/__init__.py`、`backend/collector/services/__init__.py` | 导出改名后的 service |
| Create | `backend/tests/unit/collector/db/__init__.py` + `test_instrument_catalog.py` | 转换/ID/状态单测（新目录） |
| Create | `backend/tests/unit/collector/services/test_instrument_service.py` | 列表/详情/视图查询 |
| Create | `backend/tests/unit/collector/scripts/__init__.py` + `test_import_instruments.py` | CSV 校验/幂等（新目录） |
| Modify | `backend/tests/unit/collector/services/test_data_service.py` | `CryptoSymbol` → `CryptoInstrument` |
| Modify | `backend/tests/unit/collector/services/test_product_factory.py` | stock/futures total + 新表 |
| Modify | `docs/testing/pages/data-management.md` | 新增目录 API/CSV 验证项 |
| Modify | `docs/design/2026-12-07-data-management-multi-asset-design.md` | 同步新方案，删除统一 `instruments` 表/`stock_listings` 旧描述 |

**运行环境：** 后端统一 `cd backend && uv run …`；测试基线 `tests/unit/collector/`。

---

### Task 1: 转换函数 + 三张模型 + 迁移 54

- [ ] **Step 1: 先写失败单测** `backend/tests/unit/collector/db/test_instrument_catalog.py`

覆盖：
- spot `BTC/USDT` + `binance` → `BTCUSDT.BINANCE`、`instrument_class=spot`；
- swap `BTC/USDT:USDT` + `binance` → `BTCUSDT-PERP.BINANCE`、`instrument_class=swap`；
- ccxt `future` 暂映射 `swap`；
- `(active,is_deleted)` 四象限 → `active/suspended/delisted`；
- 重复 `instrument_id` 抛错。

- [ ] **Step 2: 实现** `backend/collector/db/instrument_catalog.py`

```python
def legacy_crypto_to_row(row) -> dict:
    venue = str(row["exchange"] or "").strip().upper()
    raw = str(row["symbol"] or "")
    cls = "swap" if str(row["type"] or "").lower() in {"swap", "future"} else "spot"
    base_raw = raw.split(":", 1)[0]
    instrument_id = str(crypto_instrument_id(base_raw, venue, cls))
    ...
```

- [ ] **Step 3: 模型** `backend/collector/db/models.py`

新增三个类，公共列按 spec §3.1；类型列按 §3.2–3.4。`crypto_instruments` 不保留旧 `symbol/exchange/type/active/is_deleted` 列；旧数据只存在 legacy 表。

- [ ] **Step 4: 迁移** `backend/alembic/versions/54_instrument_catalog.py`

`revision="54"`, `down_revision="53"`：

1. `op.create_table` 三张表 + 索引/唯一约束/CHECK。
2. 读 `crypto_symbols`，逐行 `legacy_crypto_to_row`，`op.bulk_insert` 到 `crypto_instruments`。
3. `op.rename_table("crypto_symbols", "crypto_symbols_legacy")`。
4. `op.execute("DROP VIEW IF EXISTS instruments")` + `CREATE VIEW`（spec §3.5）。
5. downgrade：删视图、三表，`crypto_symbols_legacy` 改回 `crypto_symbols`。

迁移内做前置校验与**新库兼容**：
- `crypto_symbols` 不存在（新库由 `create_all` 直接建了新表）：跳过拷贝与 legacy 改名，只补建视图；
- `crypto_symbols` 存在、`crypto_instruments` 已存在：报明确错误，不静默跳过；
- `instrument_id` 重复时列出冲突行并中止。

- [ ] **Step 5: 验证**

```bash
cd backend
uv run pytest tests/unit/collector/db/test_instrument_catalog.py -q
uv run alembic upgrade head   # 在临时 DB 副本上先跑
```

---

### Task 2: crypto 代码切新表

- [ ] **Step 1: 全局改名**

`CryptoSymbol` → `CryptoInstrument`；`CryptoSymbolService` → `CryptoInstrumentService`。涉及：
`collector/services/data_service.py`、`product_factory.py`、`api/data_pool.py`、`services/symbol_sync.py`、`backtest/routes.py`、`collector/__init__.py`、`collector/services/__init__.py`、两个测试文件。

- [ ] **Step 2: 同步逻辑改按 `instrument_id` upsert**

`sync_crypto_symbols`：
- 现有 map 从 `{symbol: row}` 改成 `{instrument_id: row}`，避免 spot/swap 同 raw 互相覆盖；
- 写入 `venue=exchange.upper()`、`raw_symbol=symbol`、`instrument_class`、`status`；
- 不再写 `type/active/is_deleted`。

- [ ] **Step 3: 查询适配**

- `get_crypto_symbols`：`venue == exchange.upper()`、`instrument_class == ("swap" if crypto_type=="future" else "spot")`、`status=="active"`；响应仍输出旧字段 `symbol/base/quote/exchange/active/type/precision/limits`，其中 `exchange=venue.lower()`、`type` 把 swap 映射回 `future`。
- `data_pool.py`：`status=="active"`；`type` 参数 `future` → `instrument_class=="swap"`。
- `symbol_sync.py`：`count = query.filter(CryptoInstrument.status=="active").count()`。
- `backtest/routes.py`：查 `instrument_id, raw_symbol, venue, instrument_class`，按 `normalize_symbol(raw_symbol)` 匹配 pool 成分；不要再从 `exchange/type` 手拼 ID。

- [ ] **Step 4: 验证**

```bash
cd backend
grep -rn "CryptoSymbol" collector services backtest | grep -v legacy
uv run pytest tests/unit/collector/services/test_data_service.py tests/unit/collector/services/test_product_factory.py -q
```

---

### Task 3: `/data/instruments` API

- [ ] **Step 1: schema** `backend/collector/schemas/instruments.py`

`InstrumentItem` / `InstrumentDetail` / `InstrumentAttributes`；字段对齐 spec §5.1。

- [ ] **Step 2: service** `backend/collector/services/instrument_service.py`

- `list_instruments(asset_class, venue, status, q, limit, offset, **type_filters)`：
  - 有 `asset_class`：查对应物理表，返回 `attributes`；
  - 无 `asset_class`：`text("SELECT ... FROM instruments WHERE ...")`，只返回公共列，`attributes=None`；
  - 过滤值全部参数绑定，不拼字符串。
- `get_instrument(instrument_id)`：先 `InstrumentId` 校验，查视图拿 `asset_class`，再回物理表。
- `stock` 的 `board`、`futures` 的 `product`（映射 `underlying`）在对应物理表过滤。

- [ ] **Step 3: router** `backend/collector/api/instruments.py`

`GET /api/v1/data/instruments`、`GET /api/v1/data/instruments/{instrument_id}`；外层 `ApiResponse`；参数校验失败 400，查不到 404。

- [ ] **Step 4: 注册** `backend/collector/routes.py` include。

- [ ] **Step 5: 旧 `/data/products` 修复**

- `BaseProductListFetcher._fetch_from_database` 删除，或至少保证所有 fetcher 返回 `products` + `total`；
- `StockProductListFetcher` / `FuturesProductListFetcher` 查新表并返回 `total`；
- 验证 `GET /api/v1/data/products?market_type=stock` 返回 200、`total: 0`，不再是 `KeyError: 'total'` 500。

- [ ] **Step 6: 验证**

```bash
cd backend
uv run pytest tests/unit/collector/services/test_instrument_service.py -q
uv run pytest tests/unit/collector/services/test_product_factory.py -q
```

---

### Task 4: 股票 CSV 导入

- [ ] **Step 1: 脚本** `backend/collector/scripts/import_instruments.py`

```
--asset-class stock --csv <path> [--dry-run]
```

- `csv.DictReader`；表头必须为 `symbol,venue,name,board,listed_at,status`；
- 校验：symbol 6 位、venue 白名单、board 枚举、日期、status 枚举、文件内重复键；
- `instrument_id = InstrumentId.from_parts(symbol, venue)`；
- 写 `stock_instruments`：`asset_class=stock`、`instrument_class=equity`、`lot_size=100`、`currency=CNY`；
- upsert 按 `instrument_id`；`--dry-run` 只打印 insert/update 计数；
- 失败整批回滚，退出码 1。

- [ ] **Step 2: 测试** `backend/tests/unit/collector/scripts/test_import_instruments.py`

合法文件、重复键、非法 venue/board/日期、两次导入幂等、dry-run 不写库。

- [ ] **Step 3: 验证**

```bash
cd backend
uv run pytest tests/unit/collector/scripts/test_import_instruments.py -q
```

---

### Task 5: 文档与验收

- [ ] **Step 1: 同步旧设计文档**

`docs/design/2026-12-07-data-management-multi-asset-design.md`：
- §1.1 决策 6 改为“三张 `*_instruments` + 统一 `instrument_id`”；
- §6.3 删除统一 `instruments` 表 / `stock_listings` 描述，指向新 spec；
- §8.2 的 CSV 字段改为新表口径。

- [ ] **Step 2: 补验证文档** `docs/testing/pages/data-management.md`

新增 D26（目录 API）与 D27（股票 CSV 导入）：
- `/data/instruments?asset_class=crypto` 与旧 `/data/crypto/symbols?crypto_type=spot&quote=all` spot 数一致；
- `/data/instruments?asset_class=stock&board=创业板` 过滤正确；
- `/data/products?market_type=stock` 200 且含 `total`；
- CSV 导入 2 行后可查、重复导入不增行。

- [ ] **Step 3: 全量验证**

```bash
cd backend
uv run pytest tests/unit/collector/ -q
uv run pytest tests/unit/test_worker_instrument_migration.py -q
uv run alembic upgrade head
cd ../frontend && bun run build
```

- [ ] **Step 4: 验收清单**

- [ ] 三表存在，约束/索引符合 spec；
- [ ] `crypto_symbols` 行数 = `crypto_instruments` 行数；`instrument_id` 非空唯一；
- [ ] 视图 `instruments` 计数 = 三表之和，无重复 ID；
- [ ] `CryptoSymbol` / `stock_symbols` / `futures_symbols` 在业务代码中清零（迁移/legacy 注释除外）；
- [ ] 旧 crypto 接口响应字段不变；
- [ ] 股票 CSV 可导入、可重复导入、失败不落库；
- [ ] `/data/products?market_type=stock` 不再 500；
- [ ] 迁移在 populated SQLite 副本上跑过，legacy 表可回滚。

---

## 回滚

1. `uv run alembic downgrade 53`：删视图/三表，`crypto_symbols_legacy` 改回 `crypto_symbols`。
2. 代码回退到 `CryptoSymbol` 版本；legacy 表在 downgrade 后即恢复原名，旧代码可直接运行。
3. 保留一份迁移前的 DB 文件副本；CSV 导入只写 `stock_instruments`，回滚不影响 crypto。

## 风险

- **SQLite 迁移锁**：1.6k 行量级，建新表 + 批量 insert；失败保留旧表，不 DROP。
- **spot/swap 同 raw**：新表唯一键含 `instrument_class`，同步按 `instrument_id` upsert，修掉旧表按 raw 覆盖的问题。
- **venue 大小写**：内部统一大写，旧接口输出小写；边界测试覆盖。
- **旧脚本直连 `crypto_symbols`**：legacy 表保留一个版本，发布说明标注弃用。
