# 标的目录命名与建模：`*_symbols` → `*_instruments`

> 日期：2026-12-07　状态：Draft（待用户评审）
> 范围：数据层目录表命名、身份列、迁移与 CSV 导入；不含页面改造、行情采集、质量规则。
> 取代：`docs/design/2026-12-07-data-management-multi-asset-design.md` §1.1 决策 6 与 §6.3 的「统一 `instruments` 表 + `stock_listings`」方案；该文档待本 spec 通过后同步。

## 1. 问题

当前代码里有三处“标的目录”语义，各说各话：

| 位置 | 现状 | 问题 |
|---|---|---|
| `crypto_symbols` / `CryptoSymbol` | ccxt 形状：`symbol` / `exchange` / `type` / `active` / `is_deleted` / `precision` / `limits`；一行是一个 ccxt market（spot 或 swap） | 表名说“symbol”，实际存的是交易所市场；`symbol` 不是身份，同一 raw symbol 在不同 venue / 不同 `type` 下会重复 |
| `StockProductListFetcher` | 查不存在的 `stock_symbol` 表 | “股票 = symbol” 的假设；A 股一行是某交易所的上市证券，不是 ticker |
| `FuturesProductListFetcher` | 查不存在的 `futures_symbol` 表 | 期货一行是**合约**，有乘数、到期日、标的物，不是 symbol |

期货接入后如果继续叫 `futures_symbols`，语义会彻底失真。仓库里已经有正确的身份抽象 `backend/instrument_ids.py`（`InstrumentId = SYMBOL.VENUE`、`InstrumentClass = spot|swap|futures|equity`），目录表应直接复用它，而不是再造一套。

## 2. 决策

1. **按资产类别拆三张物理表，统一后缀 `*_instruments`**：
   - `crypto_instruments`
   - `stock_instruments`
   - `futures_instruments`
2. **三张表共享统一身份列 `instrument_id`**，格式 `SYMBOL.VENUE`，由 `InstrumentId` 生成，禁止手拼。
3. **不再新增任何 `*_symbols` 表**；`crypto_symbols` 退役，数据迁入 `crypto_instruments`。
4. **各表只放本资产的字段**，不做一张宽表、不塞无关空列。
5. **跨资产读模型用只读视图 `instruments`**（三表 `UNION ALL` 公共列），列表/搜索走视图；类型专属字段回各物理表取。
6. **旧 API 保留适配层**（`/data/crypto/symbols`、`/data/products`），新代码统一走 `/api/v1/data/instruments`。

## 3. 表结构

### 3.1 公共列（三表都有）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `instrument_id` | TEXT | PK | `SYMBOL.VENUE`，如 `600519.XSHG`、`IF2512.CFFEX`、`BTCUSDT-PERP.BINANCE` |
| `asset_class` | TEXT | NOT NULL, CHECK | `crypto` / `stock` / `futures` |
| `instrument_class` | TEXT | NOT NULL, CHECK | `spot` / `swap` / `equity` / `futures` |
| `venue` | TEXT | NOT NULL | 统一大写：`BINANCE` / `XSHG` / `CFFEX` |
| `raw_symbol` | TEXT | NOT NULL | 数据源原始代码：`BTC/USDT`、`BTC/USDT:USDT`、`600519`、`IF2512` |
| `name` | TEXT | NULL | 展示名；crypto 缺省用 raw symbol |
| `status` | TEXT | NOT NULL, DEFAULT `active` | `active` / `suspended` / `delisted` |
| `listed_at` | DATE | NULL | 上市/挂牌日；crypto 可空 |
| `delisted_at` | DATE | NULL | 退市/下市日 |
| `created_at` | DATETIME | NOT NULL | 创建时间；迁移时取旧行值，缺失回退当前时间 |
| `updated_at` | DATETIME | NOT NULL | 更新时间；迁移时取旧行值，缺失回退当前时间 |

约束：

- `instrument_id` 全局唯一（三表之间的前缀/后缀天然隔离，另加跨表测试兜底）。
- `asset_class` 与 `instrument_class` 组合必须合法：crypto → `spot|swap`；stock → `equity`；futures → `futures`。
- `venue` 落库前 `UPPER(TRIM(...))`；API 入参大小写不敏感。
- `status` 取代旧的 `active` + `is_deleted` 双布尔，避免“active=true 且 is_deleted=true”这种矛盾态。

### 3.2 `crypto_instruments`

在公共列之外：

| 列 | 类型 | 说明 |
|---|---|---|
| `base` | TEXT | 基础币，如 `BTC` |
| `quote` | TEXT | 计价币，如 `USDT` |
| `precision` | TEXT | JSON 字符串，沿用 ccxt precision |
| `limits` | TEXT | JSON 字符串，沿用 ccxt limits |

唯一约束：`UNIQUE(venue, raw_symbol, instrument_class)`。

- spot 与 swap 可以共享 `raw_symbol`（`BTC/USDT` / `BTC/USDT:USDT`），但 `instrument_class` 不同，故三元组唯一。
- `instrument_id`：spot 为 `BTCUSDT.BINANCE`，swap 为 `BTCUSDT-PERP.BINANCE`（去掉 ccxt 的 `:SETTLE` 后缀后再归一化）。

### 3.3 `stock_instruments`

在公共列之外：

| 列 | 类型 | 说明 |
|---|---|---|
| `board` | TEXT | 主板 / 创业板 / 科创板 / 北交所 |
| `lot_size` | INTEGER | 每手股数，缺省 100 |
| `currency` | TEXT | 交易币种，缺省 `CNY` |

唯一约束：`UNIQUE(venue, raw_symbol)`。

`instrument_id`：`600519.XSHG`、`300750.XSHE`、`430047.BJSE`。

### 3.4 `futures_instruments`

在公共列之外：

| 列 | 类型 | 说明 |
|---|---|---|
| `underlying` | TEXT | 品种代码：`IF` / `RB` / `M` |
| `multiplier` | DECIMAL(20,8) | 合约乘数 |
| `tick_size` | DECIMAL(20,8) | 最小变动价位 |
| `margin_rate` | DECIMAL(10,6) | 保证金率 |
| `expiry` | DATE | 最后交易日 / 到期日 |
| `is_main` | BOOLEAN | 是否主力合约，缺省 0 |

唯一约束：`UNIQUE(venue, raw_symbol)`。

`instrument_id`：`IF2512.CFFEX`、`RB2601.SHFE`。

> S1 先建表，数据由 P4 的期货接入填充；空表不影响视图与 API。

### 3.5 只读视图 `instruments`

```sql
CREATE VIEW instruments AS
SELECT instrument_id, asset_class, instrument_class, venue, raw_symbol,
       name, status, listed_at, delisted_at
FROM crypto_instruments
UNION ALL
SELECT instrument_id, asset_class, instrument_class, venue, raw_symbol,
       name, status, listed_at, delisted_at
FROM stock_instruments
UNION ALL
SELECT instrument_id, asset_class, instrument_class, venue, raw_symbol,
       name, status, listed_at, delisted_at
FROM futures_instruments;
```

- 视图只暴露公共列；`board` / `multiplier` 等类型字段不进去，避免宽表化。
- 视图不参与写入；API 列表/搜索读视图，详情按 `asset_class` 回物理表取 `attributes`。
- 新增资产类别时加一张表 + `UNION ALL` 一段；这是本方案唯一需要改视图的地方。

## 4. 身份规则

### 4.1 格式

`instrument_id = <normalized_symbol>.<VENUE>`

| 资产 | raw_symbol | instrument_class | instrument_id |
|---|---|---|---|
| 加密现货 | `BTC/USDT` | `spot` | `BTCUSDT.BINANCE` |
| 加密永续 | `BTC/USDT:USDT` | `swap` | `BTCUSDT-PERP.BINANCE` |
| A 股 | `600519` | `equity` | `600519.XSHG` |
| 期货 | `IF2512` | `futures` | `IF2512.CFFEX` |

### 4.2 生成规则

- 统一走 `instrument_ids.InstrumentId.from_parts(normalized_symbol, venue)`；加密永续走 `crypto_instrument_id(raw, venue, "swap")`。
- 加密 `raw_symbol` 含 `:` 时，取 `split(":", 1)[0]` 再归一化；`normalize_symbol` 会去掉 `/`、`-`、`_`、空格，但保留 `:`，不能直接拿整串做 ID。
- `venue` 统一大写；`raw_symbol` 保留数据源原样（大小写、`/`、`:` 都不动），只用于回源。
- 禁止在采集器/导入脚本里字符串拼接 `f"{symbol}.{venue}"`；必须经过 `InstrumentId` 校验。

### 4.3 唯一性

- 单表内 `instrument_id` PK。
- `crypto_instruments` 三元组 `(venue, raw_symbol, instrument_class)` 唯一。
- `stock_instruments` / `futures_instruments` 二元组 `(venue, raw_symbol)` 唯一。
- 测试兜底：三表 `instrument_id` 的并集无重复（视图 `COUNT(*) = COUNT(DISTINCT instrument_id)`）。

## 5. 读模型与 API

### 5.1 列表

```
GET /api/v1/data/instruments
  ?asset_class=crypto|stock|futures
  &venue=BINANCE|XSHG|...
  &status=active|suspended|delisted
  &q=茅台
  &limit=100&offset=0
```

- 不传 `asset_class`：查视图 `instruments`，返回公共列，`attributes=null`；用于跨资产搜索。
- 传 `asset_class`：直接查对应物理表，附带 `attributes`；支持类型过滤：
  - stock：`board=创业板`
  - futures：`product=IF`（映射 `underlying`）
  - crypto：`instrument_class=spot|swap`、`quote=USDT`
- 分页默认 `limit=100`，上限 1000；`total` 为过滤后总数。
- 响应外层沿用现有 `ApiResponse`，`data` 内为：

```json
{
  "items": [
    {
      "instrument_id": "600519.XSHG",
      "asset_class": "stock",
      "instrument_class": "equity",
      "venue": "XSHG",
      "raw_symbol": "600519",
      "name": "贵州茅台",
      "status": "active",
      "listed_at": "2001-08-27",
      "delisted_at": null,
      "attributes": { "board": "主板", "lot_size": 100, "currency": "CNY" }
    }
  ],
  "total": 1
}
```

### 5.2 详情

```
GET /api/v1/data/instruments/{instrument_id}
```

- 先用 `InstrumentId` 校验格式；再查视图拿到 `asset_class`；最后回物理表取完整行。
- 404：ID 格式合法但三表都没有。
- 400：ID 格式非法（缺 venue、含空白等）。

### 5.3 兼容层

| 旧接口 | 处理 |
|---|---|
| `GET /data/crypto/symbols?crypto_type=spot&quote=all` | 内部改查 `crypto_instruments`（`instrument_class='spot'`），响应字段保持 `symbol/base/quote/exchange` 旧形状，`exchange` 小写输出 |
| `GET /data/products?market_type=crypto` | 同上，改查 `crypto_instruments` |
| `GET /data/products?market_type=stock` | 改查 `stock_instruments`，并修复当前 `KeyError: 'total'` 的 500（返回 `products` 必须带 `total`） |
| `GET /data/products?market_type=futures` | 改查 `futures_instruments`（空表时返回 `total: 0`，不报错） |

旧接口只做适配，不再新增字段；页面新代码用 `/data/instruments`。

## 6. 迁移

### 6.1 `crypto_symbols` → `crypto_instruments`

采用“建新表 + 拷贝 + 旧表降级”，不用 `ALTER TABLE RENAME`，以拿到最终约束与索引：

1. 创建 `crypto_instruments`（第 3 节最终结构）。
2. 分批读取 `crypto_symbols`，逐行转换后写入新表。
3. 将 `crypto_symbols` 重命名为 `crypto_symbols_legacy`，保留一个版本用于回滚/对照。
4. 下一个版本确认无读引用后再删除 legacy 表。

字段映射：

| 旧列 | 新列 | 规则 |
|---|---|---|
| `symbol` | `raw_symbol` | 原样保留 |
| `exchange` | `venue` | `UPPER(TRIM(exchange))` |
| `type` | `instrument_class` | `spot`→`spot`；`swap`/`future`→`swap`（交割合约暂按 swap 归档，后续需要再扩） |
| `active` + `is_deleted` | `status` | `is_deleted=1`→`delisted`；否则 `active=0`→`suspended`；否则 `active` |
| `symbol` + `exchange` + `type` | `instrument_id` | 见 §4.2；swap 加 `-PERP` |
| `symbol` | `name` | 原样；后续可人工补展示名 |
| `base` / `quote` / `precision` / `limits` | 同名列 | 原样 |
| — | `asset_class` | 固定 `crypto` |
| — | `listed_at` / `delisted_at` | `NULL` |

迁移后校验：

- 新表行数 = 旧表行数；
- `instrument_id` 非空且唯一；
- spot / swap 行数与旧表 `type` 分组一致（`future` 计入 swap，需在报告中单列）；
- `venue` 无小写残留；
- 抽样核对 `BTC/USDT` → `BTCUSDT.BINANCE`、`BTC/USDT:USDT` → `BTCUSDT-PERP.BINANCE`。

### 6.2 代码改名

- `CryptoSymbol` → `CryptoInstrument`，表 `crypto_instruments`。
- 更新所有引用：`product_factory.py`、`data_service.py`、`data_pool.py`、测试；不保留 `CryptoSymbol` 别名，避免新旧混用。
- `stock_instruments` / `futures_instruments` 新增 `StockInstrument` / `FuturesInstrument` 模型。
- `stock_symbol` / `futures_symbol` 两个 fetcher 的 `table_name` 逻辑改为查新模型；`_fetch_from_database` 的“非 crypto 返回空”分支删除。

### 6.3 视图

- Alembic `op.execute` 创建视图；SQLite / DuckDB 都支持 `CREATE VIEW`。
- 视图变更（加资产类别）单独迁移，先 `DROP VIEW IF EXISTS instruments` 再建。
- 不给视图建 SQLAlchemy 模型；列表查询用 `text()` 或 Core `select` 从视图取公共列。

## 7. CSV 导入（股票）

### 7.1 文件格式

```csv
symbol,venue,name,board,listed_at,status
600519,XSHG,贵州茅台,主板,2001-08-27,active
300750,XSHE,宁德时代,创业板,2018-06-11,active
```

- `symbol`：6 位数字；
- `name`：非空；
- `venue`：`XSHG` / `XSHE` / `BJSE`；
- `board`：主板 / 创业板 / 科创板 / 北交所（可空）；
- `listed_at`：`YYYY-MM-DD`（可空）；
- `status`：`active` / `suspended` / `delisted`（可空，缺省 `active`）。

### 7.2 命令

```bash
cd backend
.venv/bin/python -m collector.scripts.import_instruments \
  --asset-class stock --csv ../data/stock_instruments.csv --dry-run
```

- 默认 upsert；`--dry-run` 只校验并打印将插入/更新的行数。
- 写 `stock_instruments`：`asset_class=stock`、`instrument_class=equity`、`lot_size=100`、`currency=CNY`。
- 校验失败：打印行号 + 原因，整批不写，退出码非 0。
- 文件内重复 `(symbol, venue)`、venue 不在白名单、board 不在枚举、日期非法，都算失败。
- 幂等：同一文件重复导入，第二次全部为 update，不产生重复行。

### 7.3 期货

`futures_instruments` 的 CSV 导入不在本 spec；P4 另定字段与数据源。

## 8. 不在本 spec 范围

- `data_pool_assets.asset_id` 从 raw symbol 迁到 `instrument_id`（另立 spec；当前自选组仍存字符串，读取时按 `(asset_class, venue, raw_symbol)` 兼容解析）。
- 数据管理页的股票页签接真实目录（页面 spec，P2）。
- 股票/期货的行情采集、K 线落表、质量规则、归档路径。
- 期货合约数据导入。
- `crypto_symbols_legacy` 的最终删除（下个版本单独迁移）。

## 9. 实施阶段

| 阶段 | 内容 | 可验证结果 |
|---|---|---|
| S1 | 三张表 DDL + 模型 + `crypto_symbols` 数据迁移 + 视图 | 迁移后行数/身份校验通过，旧表降级为 legacy |
| S2 | `CryptoInstrument` 代码切换 + `/data/instruments` API + 旧接口适配 + CSV 导入 | 旧 crypto 接口回归通过；股票 CSV 可导入并查询 |
| S3 | 数据管理页股票页签接 `/data/instruments` | 页面股票列表出现真实标的（页面 spec 另写） |
| S4 | 期货 CSV / 采集 / `futures_instruments` 数据 | P4 期货骨架时执行 |

## 10. 测试

### 10.1 单元

- `InstrumentId` 生成：spot / swap / equity / futures 四类样例；swap 的 `:` 后缀剥离；venue 大小写；非法输入。
- 旧行转换函数：`active/is_deleted` 四象限 → `status`；`type` 映射；`instrument_id` 唯一。
- CSV 校验：合法行、重复键、非法 venue / board / 日期 / status；`--dry-run` 不写库。
- 导入幂等：两次导入行数不变，第二次 update 计数 = 第一次 insert 计数。

### 10.2 迁移

- 在 populated SQLite 副本上跑：行数一致、`instrument_id` 非空唯一、spot/swap 分组计数一致、视图计数 = 三表之和。
- 重复执行迁移：幂等（已存在新表/视图时跳过或报明确错误）。
- 回滚：legacy 表仍可读，旧代码可回退一个版本。

### 10.3 API

- `/data/instruments?asset_class=crypto` 与旧 `/data/crypto/symbols?crypto_type=spot&quote=all` 的 spot 数量一致。
- `/data/instruments?asset_class=stock&board=创业板` 只返回该板块。
- `/data/instruments/{id}` 详情带正确 `attributes`；非法 ID 400；不存在 404。
- `/data/products?market_type=stock` 返回 200 且含 `total`，不再 500。
- 视图跨资产搜索：`q=茅台` 命中股票；`q=BTC` 同时命中 crypto。

### 10.4 静态

- `grep -rn "stock_symbols\|futures_symbols" backend frontend` 无业务代码引用（迁移/旧表名除外）。
- `grep -rn "CryptoSymbol" backend` 仅迁移/legacy 注释。

## 11. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 迁移重建表时锁库/中断 | 1.6k 行量级；迁移在启动时执行，先写临时表再切换；失败保留 legacy 表 |
| ccxt swap raw symbol 带 `:SETTLE`，ID 生成错 | 统一 `split(":",1)[0]` 后再 `crypto_instrument_id`，单测覆盖 |
| `venue` 大小写破坏旧查询 | 适配层输出小写 `exchange`；内部统一大写；边界归一化 |
| 外部脚本直连 `crypto_symbols` | legacy 表保留一个版本；发布说明标注弃用 |
| 视图与物理表列漂移 | 视图只依赖公共列；加迁移测试对比列集合 |
| 期货 `instrument_class` 与 crypto `swap` 混淆 | 用 `asset_class + instrument_class` 联合判断；API 过滤必须带 `asset_class` 才能用类型字段 |

## 12. 验收清单

- [ ] 三张 `*_instruments` 表存在，公共列/类型列/唯一约束符合 §3。
- [ ] `crypto_symbols` 数据全部迁入 `crypto_instruments`，行数与身份校验通过。
- [ ] `instruments` 视图可查询，跨资产无重复 ID。
- [ ] `CryptoSymbol` 引用清零，旧 crypto 接口行为不变。
- [ ] 股票 CSV 可导入、可重复导入、校验失败不落库。
- [ ] `/data/instruments` 列表/详情/过滤/分页通过。
- [ ] `/data/products?market_type=stock` 不再 500。
- [ ] 上述测试在 CI/本地通过，迁移在 populated DB 副本上跑过。
