# 美股标的目录与行情采集 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 美股（XNYS/XNAS）从「手输 ticker 的单次下载」升级为「目录驱动的逐标的采集」：目录同步入库、单只/全市场任务化采集、覆盖率可查，前端股票资产下区分 A 股/美股两个市场视图。

**Architecture:** 新增 `collector/services/us_sync.py`（Nasdaq Trader `nasdaqlisted.txt` / `otherlisted.txt` → `stock_instruments`）与 `collector/services/us_collection.py`（逐标的 qfq 全历史覆盖采集，`task_type=download_us`）；`InstrumentSyncManager` 状态键由 `asset_class` 扩展为 `asset_class[:market]`；`/data/download` 与 `/system/sync-symbols` 按 `market` 分派；覆盖率由目录 join parquet footer 现算（不建新表）。

**Tech Stack:** Python/FastAPI + SQLAlchemy + akshare 1.20.74（后端，测试全 mock 不联网）、React/antd v6 + react-i18next（前端）、pytest + monkeypatch。

**Spec:** `docs/superpowers/specs/2026-12-14-us-equity-directory-collection-design.md`

---

## 执行须知

- **跑 pytest / uv / venv 一律加 `dangerouslyDisableSandbox: true`**（沙箱会阻断 `backend/.venv` 解释器执行，项目既有教训）。
- pytest 配了 xdist，用 `-n auto`；单测 timeout=30s，重试等待在测试里把 `_max_retries` 调小。
- 所有日志走 `utils/logger.py` 的 `get_logger`，禁止 print；路由层只接参数调 service。
- 前端间距：多个 antd 组件纵向排列用 `<Space orientation="vertical" size="middle">` / `<Flex gap>`，禁止 Tailwind `space-y-*`；改完弹窗/页面自查相邻区块间距。
- i18n 中英双语同步加 key；提交按逻辑合并为 4 个 backend/frontend/文档 commit（见各 Task 尾部）。

## 文件结构

| 操作 | 文件 | 职责 |
|------|------|------|
| Create | `backend/collector/services/us_sync.py` | Nasdaq Trader 目录 txt → ticker/venue 归一/过滤 → `stock_instruments` upsert + 退市标记 |
| Modify | `backend/collector/services/stock_sync.py` | 拆 `sync_stock_cn_a` + `sync_stock(db, market=...)` 分派 |
| Modify | `backend/services/instrument_sync.py` | 状态/锁键扩展为 `stock:cn_a` / `stock:us`；`SYNC_TARGETS`、`resolve_target` |
| Modify | `backend/settings/routes.py` | `/sync-symbols`、`/sync-status` 增 `market` 参数与目标键 |
| Modify | `backend/core/scheduler.py`、`backend/core/lifespan.py` | 定时/启动兜底按目标键遍历 |
| Create | `backend/collector/services/us_collection.py` | `download_us` 任务创建 + 逐标的 qfq 全历史覆盖执行 |
| Modify | `backend/collector/api/data.py` | `/data/download` 按市场分派；新增 `/data/stock/coverage`、`/summary`、`/tasks/{id}/cancel` |
| Modify | `backend/collector/schemas/data.py` | 请求模型增 `scope`/`market`（`scope=market` 时 `instrument_ids` 可空） |
| Modify | `backend/collector/utils/task_manager.py` | 协作式取消（`request_cancel` / `is_cancelled`）+ `download_us` 通知标签 |
| Create | `backend/collector/services/stock_coverage_service.py` | 按页批量读 parquet footer + 全市场汇总（60s TTL） |
| Modify | `backend/markets/capabilities.py` | `collection` 放行 `(stock, XNYS|XNAS, equity)` |
| Modify | `backend/markets/catalog.py` | venue 项输出 `currency`（`VENUE_CURRENCY`） |
| Modify | `backend/collector/services/instrument_service.py`、`collector/api/instruments.py` | `/data/instruments` 增 `market` 过滤 |
| Modify | `backend/collector/services/stock_archive_service.py`、`collector/api/archive.py` | 归档读路径按 `market` 分派 parquet store |
| Modify | `backend/quality/stock_quality_service.py`、`backend/collector/api/data.py`（quality 路由） | 质量检查按 venue 分派 spec / 时区 / 美股节假日 |
| Modify | `frontend/src/api/dataApi.ts`、`frontend/src/api/archiveApi.ts` | `syncInstruments(assetClass, market)`、coverage、cancel、归档 market |
| Modify | `frontend/src/pages/data/panes/StockSymbolsPane.tsx` | 市场 Segmented + 日线状态列 + 行内采集 |
| Modify | `frontend/src/pages/data/panes/StockCollectionPane.tsx` | 美股目录化表单 + 范围 + 失败重试 + 停止 |
| Modify | `frontend/src/pages/data/panes/StockQualityPane.tsx`、`StockArchivePane.tsx`、`AssetWatermarkStrip.tsx` | 市场切换 / 按市场水位 |
| Modify | `i18n/zh-CN.json`、`i18n/en-US.json` | 新增美股相关 key |
| Create | `backend/tests/unit/collector/services/test_us_sync.py` | 目录同步单测 |
| Create | `backend/tests/unit/collector/services/test_us_collection.py` | 采集适配器单测 |
| Create | `backend/tests/unit/collector/services/test_stock_coverage.py` | 覆盖率读模型单测 |
| Create | `backend/tests/unit/collector/api/test_download_us.py` | 采集入口分派/取消单测 |
| Modify | `backend/tests/unit/services/test_instrument_sync.py`、`backend/tests/unit/settings/test_sync_routes.py` | per-market 状态与参数 |
| Modify | `backend/tests/unit/market/us/`、`backend/tests/unit/collector/api/test_instruments_api.py` | 质量分派、market 过滤 |
| Modify | `docs/testing/pages/data-management.md` | 验证项 + 历史雷区 |

---

### Task 0: 数据源实测确认（已完成，结论如下）

**Files:** 无（结论已回写 spec 第 1 节）

- [x] **Step 1: 东财列表（否决）**：`ak.stock_us_spot_em()` 走 push2 接口，本机 IP 限流；akshare 固定
  `pz=100` 需翻约 85 页，必中途被拒。**放弃东财，不用 `_EM_MARKET_VENUE` 映射表。**
- [x] **Step 2: Nasdaq Trader 静态目录（选定）**：
  - `https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt` → XNAS
  - `https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt`，取 `Exchange=N`（NYSE） → XNYS
  - 管道符分隔；末尾 `File Creation Time:` 行剔除；`dtype=str`；`Test Issue=Y` 排除
  - 实测：nasdaqlisted 非 Test Issue 5585（ETF 1300）；otherlisted 非 Test Issue 7696，
    Exchange 分布 N=2858/P=2797/Z=1712/A=312(AMEX)/F=31/V=3/M=1
  - 收录档 2（排除 ETF + 名称含 warrant/unit/right/preferred/depositary/notes + `$` 优先股 350 个）→
    **5232 只（XNYS 2006 + XNAS 3226）**，`_MIN_US_ROWS = 3000`
- [x] **Step 3: ticker 形态**：1-5 位字母 + 可选 `.` + 1-2 位后缀（`BRK.A`/`AAC.U`/`AIIA.R`），无 `-`；
  `$` 形式（`ABR$D`）不满足 `us_share_spec`，跳过不放宽正则
- [x] **Step 4: 采集源**：`ak.stock_us_hist_sina(period="daily", adjust="qfq")` 可用 —— AAPL 10094 行
  （1984-09-07~2026-12-11，0.5s）、BRK.B 7697 行（0.3s）；权证 AAC.U/AAC.W 返回 `IndexError`（无数据），
  佐证档 2 排除权证
- [x] **Step 5: 代理**：本机 shell 有失效代理，akshare 直接跑 `ProxyError`。实测需 `NO_PROXY='*'` +
  `akshare.utils.context.set_proxies({})`；本轮实现要求美股同步/采集前统一设置代理（有配置透传、
  关闭时显式置空），并修 `sync_stock`（A 股）同类隐患

---

### Task 1: 美股目录同步（us_sync）

**Files:**
- Create: `backend/collector/services/us_sync.py`
- Test: `backend/tests/unit/collector/services/test_us_sync.py`

- [ ] **Step 1: 写失败测试**

```python
"""美股目录同步单测：mock Nasdaq Trader 目录行，不联网。"""

from __future__ import annotations

import pandas as pd
import pytest

from collector.db.models import StockInstrument
from collector.services import us_sync


def _frame(rows: list[tuple[str, str, str, str]]) -> pd.DataFrame:
    """构造目录行：(Symbol, Security Name, Exchange, ETF)。"""
    return pd.DataFrame(
        {
            "Symbol": [r[0] for r in rows],
            "Security Name": [r[1] for r in rows],
            "Exchange": [r[2] for r in rows],
            "ETF": [r[3] for r in rows],
        }
    )


@pytest.fixture()
def fake_directory(monkeypatch):
    """nasdaqlisted 无 Exchange 列（venue 隐含 XNAS），otherlisted 用 Exchange=N 表示 NYSE。"""
    monkeypatch.setattr(
        us_sync, "_fetch_nasdaq_listed",
        lambda: _frame([("AAPL", "Apple Inc. Common Stock", "", "N"), ("QQQ", "Invesco QQQ Trust", "", "Y")]),
    )
    monkeypatch.setattr(
        us_sync, "_fetch_other_listed",
        lambda: _frame([("MSFT", "Microsoft Corporation", "N", "N"), ("AMEX1", "AMEX Sample", "A", "N")]),
    )


def test_fetch_us_rows_maps_venue_and_filters(fake_directory):
    rows = us_sync.fetch_us_rows()
    by_symbol = {row["raw_symbol"]: row for row in rows}
    assert by_symbol["AAPL"]["venue"] == "XNAS"
    assert by_symbol["MSFT"]["venue"] == "XNYS"
    assert "QQQ" not in by_symbol      # ETF=Y 排除
    assert "AMEX1" not in by_symbol    # Exchange≠N 排除
    skipped = us_sync.last_skipped()
    assert skipped["etf"] == 1 and skipped["unsupported_exchange"] == 1


def test_fetch_us_rows_skips_name_keyword_and_invalid_ticker(monkeypatch):
    monkeypatch.setattr(
        us_sync, "_fetch_nasdaq_listed",
        lambda: _frame([
            ("AACW", "Acme Holdings Warrant", "", "N"),
            ("ABR$D", "Arbor Realty Trust", "", "N"),
            ("AAPL", "Apple Inc. Common Stock", "", "N"),
        ]),
    )
    monkeypatch.setattr(us_sync, "_fetch_other_listed", lambda: _frame([]))
    rows = us_sync.fetch_us_rows()
    assert [row["raw_symbol"] for row in rows] == ["AAPL"]
    assert us_sync.last_skipped()["name_keyword"] == 1
    assert us_sync.last_skipped()["invalid_ticker"] == 1


def test_sync_us_upserts_and_marks_delisted(db, fake_directory):
    db.add(
        StockInstrument(
            instrument_id="OLD.XNAS", asset_class="stock", instrument_class="equity",
            venue="XNAS", raw_symbol="OLD", name="旧股", status="active",
            lot_size=1, currency="USD",
        )
    )
    db.commit()
    monkeypatch.setattr(us_sync, "_MIN_US_ROWS", 1)
    result = us_sync.sync_us(db)
    assert result["inserted"] == 2
    assert result["delisted"] == 1
    row = db.query(StockInstrument).filter_by(instrument_id="OLD.XNAS").one()
    assert row.status == "delisted" and row.delisted_at is None
    msft = db.query(StockInstrument).filter_by(instrument_id="MSFT.XNYS").one()
    assert (msft.currency, msft.lot_size, msft.board) == ("USD", 1, None)


def test_sync_us_rejects_empty_source(db, monkeypatch):
    empty = _frame([])
    monkeypatch.setattr(us_sync, "_fetch_nasdaq_listed", lambda: empty)
    monkeypatch.setattr(us_sync, "_fetch_other_listed", lambda: empty)
    with pytest.raises(RuntimeError):
        us_sync.sync_us(db)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/unit/collector/services/test_us_sync.py -q`

- [ ] **Step 3: 实现 `us_sync.py`**

要点（签名固定，测试按此断言）：

```python
#: 目录文件地址（静态管道符文本，无 token）
_NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
_OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
#: otherlisted 的 Exchange 码 → venue；只有 N（NYSE）入库，AMEX(A)/Arca(P)/BATS(Z) 等一律跳过
_OTHER_EXCHANGE_VENUE = {"N": "XNYS"}
#: 名称关键词：权证/unit/right/优先股/存托凭证/票据，均不含可交易普通股日线
_NAME_SKIP_KEYWORDS = ("warrant", "unit", "right", "preferred", "depositary", "notes")
#: 全市场行数下限：低于它视为数据源异常，拒绝写库（实测档 2 约 5232 只）
_MIN_US_ROWS = 3000
_last_skipped: dict[str, int] = {}

def _read_directory(url: str) -> pd.DataFrame: ...   # 代理置空 + dtype=str + 剔除 File Creation Time 行
def _fetch_nasdaq_listed() -> pd.DataFrame: ...
def _fetch_other_listed() -> pd.DataFrame: ...
def fetch_us_rows() -> list[dict]: ...
def last_skipped() -> dict[str, int]: ...
def sync_us(db) -> dict: ...
```

规则：
- `_read_directory`：先 `_apply_no_proxy()`（见下），`pd.read_csv(url, sep="|", dtype=str)`；剔除
  `Symbol` 为 `nan` 或含 `File Creation Time` 的行；缺 `Symbol` / `Security Name` 列 → `RuntimeError`
- nasdaqlisted 行 → venue 固定 `XNAS`，`Exchange` 列不存在（或为空）不算缺列
- otherlisted 行 → `Exchange` 不在 `_OTHER_EXCHANGE_VENUE` → `unsupported_exchange += 1`，跳过
- `ETF` 列 = `Y` → `etf += 1`，跳过
- 名称小写后命中 `_NAME_SKIP_KEYWORDS` → `name_keyword += 1`，跳过
- ticker 归一 + `us_share_spec(f"{ticker}.{venue}")` 校验；失败 `invalid_ticker += 1` 并留前 5 个样例
  （`ABR$D` 这类 `$` 优先股走这里，不放宽正则）
- 名称去空白；空名/`nan` → `empty_name += 1` 跳过
- 过滤后行数 < `_MIN_US_ROWS` → `raise RuntimeError(...)`，**不 commit**
- upsert 键 `(venue, raw_symbol)`：预载现有 US 行为 map（`venue.in_({"XNYS","XNAS"})`），逐行 insert/update；
  `status='active'`、`delisted_at=None`；本次缺失的 active US 行 → `delisted`
- 返回 `{success, message, inserted, updated, delisted, skipped}`，`message` 含新增/更新/退市/跳过数

代理辅助（A 股 `sync_stock` 同样调用，修既有隐患）：

```python
def apply_akshare_proxy() -> None:
    """akshare 请求前统一设置代理：环境里残留失效代理时直接 ProxyError。

    优先用配置里的代理（`settings`），未配置显式置空 + NO_PROXY=*。
    """
    import akshare.utils.context as akshare_context

    proxy = _configured_proxy()  # 读 settings，没有返回 None
    if proxy:
        akshare_context.set_proxies({"http": proxy, "https": proxy})
    else:
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"
        akshare_context.set_proxies({})
```

- [ ] **Step 4: 跑测试通过**

Run: `cd backend && uv run pytest tests/unit/collector/services/test_us_sync.py -q -n auto`

- [ ] **Step 5: `stock_sync.py` 拆市场分派**

- `sync_stock_cn_a(db)`（原 `sync_stock` 主体，行为不变）
- `sync_stock(db, market: str = "cn_a")`：`cn_a` → `sync_stock_cn_a`；`us` → `us_sync.sync_us`；其他值 `ValueError`
- 保留 `fetch_stock_rows` 等 A 股函数名不动（既有测试依赖）

Run: `cd backend && uv run pytest tests/unit/collector/services/test_stock_sync.py -q`

---

### Task 2: 同步管理器按「资产:市场」扩展

**Files:**
- Modify: `backend/services/instrument_sync.py`
- Modify: `backend/settings/routes.py:812-887`
- Modify: `backend/core/scheduler.py:112-129`
- Modify: `backend/core/lifespan.py:294-313`
- Test: `backend/tests/unit/services/test_instrument_sync.py`、`backend/tests/unit/settings/test_sync_routes.py`

- [ ] **Step 1: 写失败测试（新增 per-market 断言）**

`test_instrument_sync.py` 增加：

```python
def test_sync_targets_cover_stock_markets():
    assert instrument_sync.SYNC_TARGETS == ("crypto", "stock:cn_a", "stock:us", "futures")


def test_resolve_target_defaults_stock_to_cn_a():
    assert instrument_sync.resolve_target("stock") == "stock:cn_a"
    assert instrument_sync.resolve_target("stock", "us") == "stock:us"
    with pytest.raises(ValueError):
        instrument_sync.resolve_target("futures", "us")


def test_stock_markets_are_isolated(monkeypatch):
    calls = []
    monkeypatch.setattr(instrument_sync, "_sync_once", lambda key: calls.append(key) or {"success": True})
    manager = instrument_sync.InstrumentSyncManager()
    manager.perform_sync(key="stock:us")
    manager.perform_sync(key="stock:cn_a")
    assert calls == ["stock:us", "stock:cn_a"]
```

`test_sync_routes.py` 增加：`POST /api/v1/system/sync-symbols?asset_class=stock&market=us` 透传 `market`；
`market` 只允许 `cn_a|us`（非法 422）；`/sync-status` 返回 4 个目标键。

- [ ] **Step 2: 实现**

```python
#: 同步目标键：asset_class[:market]（stock 按市场隔离状态，crypto/futures 无 market 段）
SYNC_TARGETS: tuple[str, ...] = ("crypto", "stock:cn_a", "stock:us", "futures")
STOCK_MARKETS: tuple[str, ...] = ("cn_a", "us")

def resolve_target(asset_class: str, market: str | None = None) -> str:
    """asset_class + market → 目标键；非 stock 传 market 直接拒绝。"""
```

- `_states` / `_locks` 以 `SYNC_TARGETS` 为键；`perform_sync(key: str)` 收目标键（内部再拆 market）
- `_sync_once(key)`：`crypto` → 原逻辑；`futures` → `sync_futures`；`stock:*` → `sync_stock(db, market)`
- `check_symbols_exist(key)`：`stock:us` 只统计 `venue in {XNYS,XNAS}` 的 active 行，`stock:cn_a` 只统计其余
- `sync_missing_asset_classes()` 遍历 `SYNC_TARGETS`
- `/sync-symbols`：`asset_class: Literal[...]` + `market: Literal["cn_a","us"] | None = None`，组目标键后调用
- `/sync-status`：`data` 用目标键平铺（`crypto` / `stock:cn_a` / `stock:us` / `futures`），每项字段不变
- `scheduler.run_instrument_sync_job`：`for key in SYNC_TARGETS`，`is_syncing(key)` 跳过
- `lifespan.delayed_instrument_sync` 注释与日志改为「按目标键」

- [ ] **Step 3: 跑测试**

Run: `cd backend && uv run pytest tests/unit/services/test_instrument_sync.py tests/unit/settings/test_sync_routes.py -q -n auto`

- [ ] **Step 4: Commit 1（目录 + 同步入口）**

```bash
cd /Users/liupeng/workspace/quant/QuantCell
git add backend/collector/services/us_sync.py backend/collector/services/stock_sync.py \
  backend/services/instrument_sync.py backend/settings/routes.py backend/core/scheduler.py \
  backend/core/lifespan.py backend/tests/unit/collector/services/test_us_sync.py \
  backend/tests/unit/services/test_instrument_sync.py backend/tests/unit/settings/test_sync_routes.py
git commit -m "feat(data): 美股标的目录同步接入统一同步入口"
```

---

### Task 3: 能力矩阵、目录 market 过滤与币种

**Files:**
- Modify: `backend/markets/capabilities.py:50-53`
- Modify: `backend/markets/catalog.py:180-201`
- Modify: `backend/collector/services/instrument_service.py:113-184`
- Modify: `backend/collector/api/instruments.py:21-60`
- Test: `backend/tests/unit/collector/api/test_instruments_api.py`、`backend/tests/unit/markets/`（若存在能力矩阵测试则扩展）

- [ ] **Step 1: 写失败测试**

```python
def test_collection_ready_for_us_venues():
    from markets.capabilities import ensure_supported
    ensure_supported("collection", "stock", "XNYS", "equity")
    ensure_supported("collection", "stock", "XNAS", "equity")


def test_instruments_market_filter(client):
    # 各测试文件自建 client/db fixture（照 test_instruments_api.py 的写法 seed 目录）
    us = client.get("/api/v1/data/instruments", params={"asset_class": "stock", "market": "us"}).json()
    assert [item["instrument_id"] for item in us["data"]["items"]] == ["AAPL.XNAS"]
    cn = client.get("/api/v1/data/instruments", params={"asset_class": "stock", "market": "cn_a"}).json()
    assert [item["instrument_id"] for item in cn["data"]["items"]] == ["600000.XSHG"]
    bad = client.get("/api/v1/data/instruments", params={"asset_class": "crypto", "market": "us"})
    assert bad.status_code == 400
```

- [ ] **Step 2: 实现**

- `_READY["collection"]` 增加 `*(("stock", venue, "equity") for venue in ("XSHG", "XSHE", "XNYS", "XNAS"))`
- `catalog.py`：

```python
#: venue 计价币种覆盖：stock 的 instrument_class 默认 CNY，美股两所是 USD
VENUE_CURRENCY: dict[str, str] = {"XNYS": "USD", "XNAS": "USD"}
```

`get_asset_catalog()` 的 venue 项输出 `{"key", "label", "currency"}`，`currency` 取
`VENUE_CURRENCY.get(key, 该资产首个 instrument_class 的 currency)`。

- `instrument_service.list_instruments(..., market: str | None = None)`：
  `market="cn_a"` → `venue.in_(["XSHG","XSHE","BJSE"])`；`market="us"` → `venue.in_(["XNYS","XNAS"])`；
  未知 market `ValueError`（路由转 400）
- `instruments.py`：增 `market` 查询参数，透传；`market` 与 `asset_class=stock` 绑定，否则 400

- [ ] **Step 3: 跑测试**

Run: `cd backend && uv run pytest tests/unit/collector/api/test_instruments_api.py -q -n auto && uv run pytest tests/unit/markets -q`

---

### Task 4: 美股采集适配器 + 统一入口分派 + 停止

**Files:**
- Create: `backend/collector/services/us_collection.py`
- Modify: `backend/collector/api/data.py:373-415`
- Modify: `backend/collector/schemas/data.py:119-172`
- Modify: `backend/collector/utils/task_manager.py:37-48`、新增取消 API
- Test: `backend/tests/unit/collector/services/test_us_collection.py`、`backend/tests/unit/collector/api/test_download_us.py`

- [ ] **Step 1: 写失败测试（采集执行语义）**

```python
def test_validate_us_request_rejects_window_and_inc():
    with pytest.raises(UsAdapterNotReady):
        us_collection.validate_us_request(data_type="kline", intervals=["1d"], has_window=True, mode="full")
    with pytest.raises(UsAdapterNotReady):
        us_collection.validate_us_request(data_type="kline", intervals=["1d"], has_window=False, mode="inc")


def test_run_collection_continues_after_single_failure(monkeypatch):
    ok = {"rows_added": 10, "rows_fetched": 10}
    def fake_download(db, instrument_id, start, end):
        if instrument_id == "BAD.XNAS":
            raise UsKlineFetchError("新浪返回空数据")
        return ok
    monkeypatch.setattr(us_collection, "download_us_daily", fake_download)
    task_id = us_collection.create_us_collection_task(symbols=["AAPL.XNAS", "BAD.XNAS"], venue="XNAS")
    summary = us_collection.run_us_daily_collection(task_id, ["AAPL.XNAS", "BAD.XNAS"])
    assert summary["succeeded"] == 1 and summary["failed"] == 1
    assert "BAD.XNAS" in summary["errors"][0]


def test_run_collection_records_full_history_bounds(monkeypatch):
    seen = {}
    monkeypatch.setattr(us_collection, "download_us_daily", lambda db, iid, s, e: seen.update(start=s, end=e) or {"rows_added": 1, "rows_fetched": 1})
    task_id = us_collection.create_us_collection_task(symbols=["AAPL.XNAS"], venue="XNAS")
    us_collection.run_us_daily_collection(task_id, ["AAPL.XNAS"])
    assert seen["start"] == us_collection.US_HISTORY_START  # "1900-01-01"
```

- [ ] **Step 2: 实现 `us_collection.py`**

```python
US_SUPPORTED_INTERVALS = {"1d"}
US_HISTORY_START = "1900-01-01"

class UsAdapterNotReady(ValueError): ...

def validate_us_request(*, data_type: str, intervals: list[str], has_window: bool, mode: str) -> str:
    """只接受 kline/1d + 全历史覆盖：带时间窗或 mode=inc 一律拒绝（qfq 每次全量重算）。"""

def create_us_collection_task(*, symbols: list[str], venue: str) -> str:
    return task_manager.create_task(
        task_type="download_us", symbols=symbols, data_type="kline",
        interval=["1d"], mode="full", scope="symbols",
        asset_class="stock", market="us", venue=venue, adjust="qfq",
    )

def run_us_daily_collection(task_id: str, symbols: list[str]) -> dict: ...
```

`run_us_daily_collection` 规则：
- `task_manager.start_task`；`total=len(symbols)`；逐标的 `download_us_daily(db, iid, US_HISTORY_START, date.today().isoformat())`
- 每只前检查 `task_manager.is_cancelled(task_id)` → `fail_task("用户取消，已完成 N 只")` 并返回
- 单只异常（`ValueError` / `UsKlineFetchError` / `OSError` / 兜底 `Exception`）→ `failed += 1` + errors；
  **不写空 parquet、不影响其他标的**
- 每只更新进度：`current=iid, completed=done+failed, total, failed, status="+N 行 / 失败原因", interval="1d"`
- 全部失败 → `fail_task`；否则 `complete_task`

- [ ] **Step 3: 请求模型 + 统一入口分派**

`schemas/data.py`：

```python
    instrument_ids: list[str] = Field(default_factory=list)
    market: Literal["cn_a", "us"] | None = None
    scope: Literal["symbols", "market"] = "symbols"
    only_missing: bool = False
```

`validate_data_request` 增加：`scope="symbols"` 时 `instrument_ids` 非空；`scope="market"` 只允许
stock + `market="us"`（其他组合 400 `scope_market_unsupported`），`only_missing` 只在 `scope="market"` 生效。

`collector/api/data.py::download_data`：
1. `scope="market"` + `market="us"`：查目录 active + venue in {XNYS,XNAS} 展开 `instrument_ids`；
   `only_missing=True` 时用 `stock_coverage_service.get_summary` 的已采集集合做差集；展开为空 → 400
   `us_collection_nothing_to_do`；展开后仍走 `_resolve_collection_request` 校验
2. 解析后若 `asset_class == "stock"`：
   - venues ⊆ {XNYS, XNAS} → `validate_us_request(...)`（带 window / 显式 mode=inc → 400；未传 mode 按 full）；
     XNYS + XNAS 允许同任务（同一新浪源），单市场记 venue、跨市场记 `null`；A 股 + 美股混选 → 422
     `mixed_stock_market`；建 `download_us` 任务并 `background_tasks.add_task(run_us_daily_collection, ...)`
   - 否则（含 BJSE）→ 现有 cn_a 分支，且与 US 混选 → 422 `mixed_stock_market`
3. 返回值 `data` 带 `task_id` / `asset_class` / `market`

- [ ] **Step 4: 协作式取消**

`task_manager.py` 新增（内存集合 + 锁，与 `_progress_lock` 分开）：

```python
_cancel_requests: set[str] = set()

def request_cancel(self, task_id: str) -> bool: ...
def is_cancelled(self, task_id: str) -> bool: ...
```

`collector/api/data.py` 新增 `POST /data/tasks/{task_id}/cancel`：任务不存在 404；非 running 返回
`code=1, message="任务不在运行中"`；成功返回 `code=0` 并置标志。

`_describe_task` 增加 `download_us` → 标签「美股日线」（否则通知显示内部类型名）。

- [ ] **Step 5: 跑测试**

Run: `cd backend && uv run pytest tests/unit/collector/services/test_us_collection.py tests/unit/collector/api/test_download_us.py tests/unit/collector/api/test_download_stock.py -q -n auto`

---

### Task 5: 覆盖率读模型

**Files:**
- Create: `backend/collector/services/stock_coverage_service.py`
- Modify: `backend/collector/api/data.py`（新增两个 GET）
- Test: `backend/tests/unit/collector/services/test_stock_coverage.py`

- [ ] **Step 1: 写失败测试**

```python
def test_coverage_reports_missing_and_collected(monkeypatch, tmp_path):
    store = _fake_store(tmp_path, {"AAPL.XNAS": 3, "MSFT.XNAS": 5})
    monkeypatch.setattr(stock_coverage_service, "_store", lambda market: store)
    items = stock_coverage_service.get_coverage("us", ["AAPL.XNAS", "NVDA.XNAS"])
    by_id = {item["instrument_id"]: item for item in items}
    assert by_id["AAPL.XNAS"]["has_data"] is True and by_id["AAPL.XNAS"]["rows"] == 3
    assert by_id["NVDA.XNAS"]["has_data"] is False and by_id["NVDA.XNAS"]["rows"] == 0


def test_coverage_summary_uses_directory_total(db, monkeypatch):
    _seed(db, ["AAPL.XNAS", "MSFT.XNAS"])
    monkeypatch.setattr(stock_coverage_service, "_store", lambda market: _fake_store(...))
    summary = stock_coverage_service.get_summary(db, "us")
    assert summary["total"] == 2 and summary["collected"] == 1
```

- [ ] **Step 2: 实现**

```python
_MAX_IDS = 200
_SUMMARY_TTL_SECONDS = 60.0

def _store(market: str):           # cn_a → market.cn_a.parquet_store；us → market.us.parquet_store
def get_coverage(market: str, instrument_ids: list[str]) -> list[dict]:  # footer 现算，缺失返回 has_data=False
def get_summary(db, market: str) -> dict:  # 目录 active count + 已采集集合 + 行数/体积/最新日期（TTL 缓存）
```

`get_coverage` 每项形状：`{instrument_id, has_data, first_date, last_date, rows, bytes, updated_at}`。
`instrument_ids` 为空或 > `_MAX_IDS` → `ValueError`（路由转 400）。

- [ ] **Step 3: 端点**

```python
@router.get("/stock/coverage", response_model=ApiResponse)
def get_stock_coverage(market: str = Query("us"), instrument_ids: str = Query(...)): ...

@router.get("/stock/coverage/summary", response_model=ApiResponse)
def get_stock_coverage_summary(market: str = Query("us"), db: Session = Depends(get_db)): ...
```

`market` 白名单 `cn_a|us`；抓取失败 500 但带可读 detail。

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/unit/collector/services/test_stock_coverage.py -q -n auto`

- [ ] **Step 5: Commit 2（采集 + 覆盖率 + 能力矩阵）**

```bash
cd /Users/liupeng/workspace/quant/QuantCell
git add backend/collector/services/us_collection.py backend/collector/services/stock_coverage_service.py \
  backend/collector/api/data.py backend/collector/schemas/data.py backend/collector/utils/task_manager.py \
  backend/markets/capabilities.py backend/markets/catalog.py backend/collector/services/instrument_service.py \
  backend/collector/api/instruments.py backend/tests/unit/collector/ backend/tests/unit/markets/
git commit -m "feat(data): 美股行情采集任务化与覆盖率只读模型"
```

---

### Task 6: 归档与质量支持 market=us

**Files:**
- Modify: `backend/collector/services/stock_archive_service.py`
- Modify: `backend/collector/api/archive.py:154-263`
- Modify: `backend/quality/stock_quality_service.py:84-130`
- Modify: `backend/collector/api/data.py`（quality 路由增 `market`）
- Test: `backend/tests/unit/collector/api/test_archive_watermark.py`、`backend/tests/unit/market/us/`

- [ ] **Step 1: 写失败测试**

```python
def test_stock_archive_dispatches_us_store(monkeypatch):
    called = {}
    monkeypatch.setattr(stock_archive_service, "_store", lambda market: called.setdefault("market", market) or _fake_store())
    stock_archive_service.list_symbols("us")
    assert called["market"] == "us"


def test_quality_uses_us_venue_and_calendar(monkeypatch):
    # 实现需新增模块级 _store(market) 派发点，测试 patch 它而不是 patch 具体 store 模块
    monkeypatch.setattr(stock_quality_service, "_store", lambda market: _FakeStore(_frame_us()))
    result = check_stock_quality("AAPL.XNAS", market="us")
    assert result["asset_class"] == "stock" and result["market"] == "us"
    assert result["details"]["continuity"]["calendar"] == "us_holidays"
```

- [ ] **Step 2: 实现**

- `stock_archive_service`：`STOCK_MARKETS = {"cn_a", "us"}`；`_store(market)` 分派
  `market.cn_a.parquet_store` / `market.us.parquet_store`；`_ensure_supported(market, interval)` 放宽到两市场；
  `get_watermark(market)` 用对应 store（US 的日期用 `US_TZ` 还原）
- `archive.py`：stock 分支把 `market` 透传给 service（不再硬编码 cn_a），`futures` 分支不变
- `stock_quality_service.check_stock_quality(instrument_id, start=None, end=None, market="cn_a")`：
  - `cn_a` → `cn_a_share_spec`；`us` → `us_share_spec`
  - 时区：cn_a 用 `Asia/Shanghai`，us 用 `US_TZ`
  - 连续性：us 用 `us_trade_days_between` 得到真实交易日集合，`calendar="us_holidays"`；cn_a 保持工作日近似
  - 返回体增加 `market` 字段；一致性维仍 `skipped` 并说明 qfq 口径
- `quality` 路由：`market_type=stock` 时接受 `market` 参数（默认 cn_a），非法 400

- [ ] **Step 3: 跑测试**

Run: `cd backend && uv run pytest tests/unit/collector/api/test_archive_watermark.py tests/unit/market/us -q -n auto`

---

### Task 7: 前端「行情标的」美股视图

**Files:**
- Modify: `frontend/src/api/dataApi.ts`（typed 扩展）
- Modify: `frontend/src/pages/data/panes/StockSymbolsPane.tsx`
- Modify: `i18n/zh-CN.json`、`i18n/en-US.json`
- Modify: `docs/testing/pages/data-management.md`（本 Task 只加美股目录条目，Task 9 统一复查）

- [ ] **Step 1: dataApi 扩展**

```ts
  /** 同步标的目录（crypto / stock / futures；stock 支持按市场） */
  syncInstruments: (assetClass: 'crypto' | 'stock' | 'futures', market?: 'cn_a' | 'us') => {
    return apiRequest.post('/system/sync-symbols', null, {
      params: { asset_class: assetClass, ...(market ? { market } : {}) },
    });
  },

  /** 美股/A股日线覆盖率（按页批量，最多 200 个 ID） */
  getStockCoverage: (market: 'cn_a' | 'us', instrumentIds: string[]) => {
    return apiRequest.get('/data/stock/coverage', {
      market,
      instrument_ids: instrumentIds.join(','),
    });
  },
```

`InstrumentQuery` 增加 `market?: 'cn_a' | 'us'`（透传给 `/data/instruments`）。

- [ ] **Step 2: StockSymbolsPane 市场切换**

- 顶部（`PageToolbar` 之上）加 `Segmented`：`A 股(cn_a) / 美股(us)`，默认 `cn_a`；切换清空筛选与页码，
  重新拉目录（`market` 传给 `dataApi.getInstruments`）
- 美股模式列：`ticker`（名称副行）/ `venue` chip / `货币`（`attributes.currency`）/ `状态` /
  `日线`（状态 chip + 最新日期）/ `★`
- `fetchInstruments` 后按当前页 `items.map(i => i.instrument_id)` 调 `getStockCoverage`，结果存
  `Record<instrument_id, CoverageItem>`；失败只 `console.warn`，列显示 `—`
- 行内 `采集`：`dataApi.downloadData({ instrument_ids: [id], data_type: 'kline', interval: ['1d'] })`
  （美股不带 start/end，后端强制全历史）；成功后 `message.success(t('dm_us_collect_started'))` 并
  5s 后刷新覆盖列
- 工具栏：`同步标的`（`syncInstruments('stock', market)`）、`采集未采集`（当前目录页之外的批量口径由
  Task 8 的采集页承载，这里只做 `scope=market` 快捷入口：确认框显示「采集全部未采集美股」后
  `downloadData({ scope: 'market', market: 'us', data_type: 'kline', interval: ['1d'] })`）
- 筛选 chips：`全部 / 已采集 / 未采集 / 失败`（仅 `market=us` 显示；本地按覆盖数据过滤当前页并提示
  「筛选仅作用于当前页，批量采集请用『采集未采集』」——不伪造服务端筛选）
- 空态：`dm_us_empty_title` + 「先同步美股标的」按钮

> 说明：目录 5000+ 条，**不做**服务端 coverage 排序筛选（避免全量 footer 扫描）；筛选作用于当前页。

- [ ] **Step 3: i18n（中英）**

```json
  "dm_us_market_label": "美股",
  "dm_us_col_ticker": "代码",
  "dm_us_col_daily": "日线",
  "dm_us_daily_ok": "已采集",
  "dm_us_daily_none": "未采集",
  "dm_us_daily_running": "采集中",
  "dm_us_daily_failed": "失败",
  "dm_us_collect_started": "美股采集任务已创建",
  "dm_us_collect_missing": "采集未采集",
  "dm_us_empty_title": "美股目录为空",
  "dm_us_sync_first": "先同步美股标的",
  "dm_us_coverage_hint": "筛选仅作用于当前页"
```

- [ ] **Step 4: 构建验证**

Run: `cd /Users/liupeng/workspace/quant/QuantCell/frontend && bun run build`

---

### Task 8: 前端「数据采集」美股目录化 + 失败重试 + 停止

**Files:**
- Modify: `frontend/src/pages/data/panes/StockCollectionPane.tsx`
- Modify: `frontend/src/api/dataApi.ts`（`cancelTask`、`getTaskDetails` 若未封装）
- Modify: `i18n/zh-CN.json`、`i18n/en-US.json`

- [ ] **Step 1: 美股分支改为目录驱动**

- 市场切到「美股」时：隐藏 `RangePicker`（全历史覆盖，不给假参数）；标的下拉改为目录选择
  （`InstrumentSelect assetClass="stock" venue={usVenue}`，`source.directSymbols` 由
  `/data/instruments?asset_class=stock&market=us&limit=1000` 填充，保留 tags 兜底但默认不提示手输）
- 新增「范围」Segmented：`选中标的` / `全部美股` / `仅未采集`
  - `全部美股` / `仅未采集` 提交
    `{ scope: 'market', market: 'us', only_missing: <bool>, data_type: 'kline', interval: ['1d'] }`；
    `仅未采集` 由后端按覆盖率差集展开（前端不自己算），确认框文案「将采集目录中尚未采集的标的」
  - `全部美股` 确认框文案「将按目录逐只全历史覆盖采集，已采集的标的会整段重下」
- 口径条：`日线 · qfq 前复权 · 全历史覆盖（无增量模式）`
- 轮询：`task_type=download_us` 与 `download_stock` 复用同一轮询，当前任务条显示 `current`（ticker）

- [ ] **Step 2: 任务表与失败重试**

- 任务表 `task_type` 按当前市场切换（cn_a → `download_stock`，us → `download_us`）
- 行展开：`dataApi.getTaskDetails(taskId)` 列出失败标的（`status` 含「失败」的行），
  「重试失败项」→ 收集失败 `symbol` 重新 `downloadData({ instrument_ids: failed, ... })`
- 操作列：运行中显示「停止」（`dataApi.cancelTask(taskId)` + Popconfirm「停止后已完成的数据保留」），
  完成/失败显示「删除」（沿用现有 `deleteTask`）

- [ ] **Step 3: 构建验证**

Run: `cd /Users/liupeng/workspace/quant/QuantCell/frontend && bun run build`

- [ ] **Step 4: Commit 3（前端 + 归档/质量后端）**

```bash
cd /Users/liupeng/workspace/quant/QuantCell
git add backend/collector/services/stock_archive_service.py backend/collector/api/archive.py \
  backend/quality/stock_quality_service.py frontend/src/api frontend/src/pages/data/panes \
  i18n/zh-CN.json i18n/en-US.json
git commit -m "feat(data): 数据管理页美股目录、采集状态与批量采集入口"
```

---

### Task 9: 验证文档与全量回归

**Files:**
- Modify: `docs/testing/pages/data-management.md`

- [ ] **Step 1: 验证文档追加打勾项**

```markdown
- [ ] 股票「行情标的」页签顶部有市场 Segmented（A 股 / 美股）；切美股后列表为 XNYS/XNAS 目录，
      列为 ticker / 交易所 / 货币 USD / 状态 / 日线（状态 + 最新日期）
- [ ] 点「同步标的」调 `POST /api/v1/system/sync-symbols?asset_class=stock&market=us`，完成后列表出现
      数千条美股；AMEX/OTC 不在列表内
- [ ] 行内「采集」创建 `download_us` 任务；「数据采集」页签任务表出现该任务，进度按 ticker 推进
- [ ] 采集落盘 `stock/{XNYS|XNAS}/klines/1d/{ticker}.parquet`；归档页切美股可查到同一标的
- [ ] 质量页切美股：连续性按美股交易日（`calendar=us_holidays`），一致性维显示「未评分」
- [ ] 运行中的美股任务可「停止」，停止后已完成数据保留、任务状态为失败且备注含「用户取消」
- [ ] 水位卡把 A 股与美股分开统计，不混算
```

历史雷区追加：

```markdown
- **美股采集是全历史覆盖，不做增量（2026-12-14）**：新浪 `stock_us_hist_sina(adjust='qfq')` 每次返回全历史并
  重算复权因子，只写最近窗口会让同一 parquet 里新旧复权基准混杂。请求带 `start/end` 或 `mode=inc` 一律 400
  `us_collection_full_only`；看到 `download_us` 任务带时间窗参数即为契约回退。
- **美股标的必须来自目录**：`/data/download` 走 `resolve_collection_instruments`，目录外 ticker 直接 422
  `instrument_not_found`；手输 ticker 只允许走 `/api/v1/market/us/daily-klines/download` 单只接口。
- **AMEX 不入目录**：`otherlisted.txt` 的 `Exchange` 列里 A=AMEX、P=Arca、Z=BATS 等一律跳过，只收 N（NYSE）；
  `US_VENUES` 只有 XNYS/XNAS，把 AMEX 塞进 `stock_instruments` 会让采集必失败（`us_share_spec` 拒绝）、
  回测预检也拒绝。
- **美股目录请求会踩失效代理（2026-12-14）**：本机 shell 残留 `http_proxy` 等变量时 akshare/requests 直接
  `ProxyError`。所有美股同步/采集入口必须走 `us_sync.apply_akshare_proxy()`（有配置透传、无配置显式置空 +
  `NO_PROXY=*`）；看到 `ProxyError` 首先查这里不是查网络。
```

- [ ] **Step 2: 覆盖率门禁**

Run: `cd /Users/liupeng/workspace/quant/QuantCell && node docs/testing/check-coverage.mjs`
Expected: 全绿

- [ ] **Step 3: 后端全量测试**

Run: `cd backend && uv run pytest -q -n auto`（dangerouslyDisableSandbox: true）
Expected: 全部 passed

- [ ] **Step 4: ruff**

Run: `cd backend && uv run ruff check collector services markets quality tests/unit/collector tests/unit/services tests/unit/settings && uv run ruff format --check collector/services/us_sync.py collector/services/us_collection.py collector/services/stock_coverage_service.py`

- [ ] **Step 5: 前端构建**

Run: `cd frontend && bun run build`

- [ ] **Step 6: 冒烟（手动，真实网络）**

1. `POST /api/v1/system/sync-symbols?asset_class=stock&market=us` → `code:0`，message 含新增/更新/跳过数
2. `GET /api/v1/data/instruments?asset_class=stock&market=us&limit=5` → total ≥ 3000
3. `POST /api/v1/data/download` body `{"instrument_ids":["AAPL.XNAS"],"data_type":"kline","interval":["1d"]}` → task_id
4. `GET /api/v1/data/task/{task_id}` → completed；`GET /api/v1/data/stock/coverage?market=us&instrument_ids=AAPL.XNAS` → `has_data=true`
5. 带 `start` 的同一请求 → 400 `us_collection_full_only`

- [ ] **Step 7: Commit 4（文档）**

```bash
cd /Users/liupeng/workspace/quant/QuantCell
git add docs/testing/pages/data-management.md docs/superpowers/specs/2026-12-14-us-equity-directory-collection-design.md \
  docs/superpowers/plans/2026-12-14-us-equity-directory-collection.md
git commit -m "docs(data): 美股目录与采集验证项及设计/计划归档"
```

---

## Self-Review 结论

- **范围**：只做美股目录 + 日线采集 + 前端显示；AMEX/OTC/分钟线/实时行情明确不做，与 spec 一致。
- **正确性关键点**：qfq 全历史覆盖（拒绝 inc）、目录身份唯一（不推导 venue）、混市场 422、
  单只失败不中断、幂等覆盖写、任务可停止 —— 均有对应测试。
- **零回归面**：crypto/futures 采集与同步逻辑不动；A 股分支在 `/data/download` 与归档里保持原路径；
  `stock_instruments` 新增 US 行不影响 A 股查询（A 股分支未加 market 时默认 cn_a 口径）。
- **已实测项**：Nasdaq Trader 两个目录文件解析、Exchange 映射、ETF/名称关键词/`$` 优先股过滤、规模下限、
  新浪 qfq 可用性与代理坑均已在 Task 0 实测并回写 spec。
