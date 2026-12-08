# 共享市场基础与 Instrument 选择设计（阶段 1）

> **Status**: Implemented（阶段 1 已落地）  
> **Created**: 2026-12-07  
> **Related**: `docs/superpowers/specs/2026-12-07-backtest-multi-asset-design.md`、`docs/architecture/multi-market-instruments.md`、`docs/superpowers/specs/2026-12-07-market-module-reorg-design.md`

---

## 1. 背景

回测中心已经完成多资产发起改造：

- 后端有 `backend/backtest/markets.py`，维护 `asset_class + venue + instrument_class` 的边界；
- `GET /api/v1/backtest/capabilities` 向前端描述可用市场；
- 回测任务已迁移到 `asset_class + venue + instrument_ids` 契约。

但其余页面仍在各自维护一套市场字段：

| 页面 | 现状 |
|---|---|
| Worker 创建/编辑 | `exchange + market_type(spot/futures/margin) + trading_mode` |
| research 创建 | `exchange + candle_type(spot/future)` |
| Ensemble 回测 | `exchange + market_type(spot/futures) + instrument_id` |

问题不只是字段重复：

- `market_type` 同时表示资产类别、合约类别和执行环境，Worker 里的 `margin` 甚至没有后端执行路径；
- research 的 `future`、Ensemble 的 `futures` 都实际指加密永续，却和资产类别 `futures` 同名；
- 前端每加一个市场就要在四个表单里各写一遍选项、校验和文案；
- `SymbolSelect` 既返回 raw symbol，又通过 `instrumentMode` 返回完整 `instrument_id`，名字已经不能描述值语义。

统一身份已经确立为 `instrument_id`，字符串形如 `<instrument_code>.<VENUE>`。本设计把“市场事实 + 功能能力”抽到共享层，并让交易/研究链路统一使用 `InstrumentSelect`。

---

## 2. 目标、范围与决策

### 2.1 目标

1. 后端建立**一份**市场目录与**一张**功能能力矩阵，回测、Worker、research、Ensemble 共用。
2. 前端建立**一个**市场选择字段组，四个页面共用；页面只保留自己的提交契约和特有字段。
3. 交易/研究链路统一使用 `InstrumentSelect`，只返回值语义明确的完整 `instrument_id`。
4. Worker 契约迁移到 `asset_class + venue + instrument_class`，存量配置一次性迁移。
5. 为后续“全站 instrument 身份迁移”打好基础，但本次不实施采集/提醒/因子/RL 的身份迁移。

### 2.2 本轮范围（已确认）

| 层 | 本轮内容 |
|---|---|
| 后端 | `backend/markets/` 领域包、`GET /api/v1/markets/catalog`、回测适配、Worker 新契约与迁移脚本、research/Ensemble 提交校验 |
| 前端 | `src/market/`、`MarketSelectionFields`、`InstrumentSelect`、`RawSymbolSelect` 改名、回测/Worker/research/Ensemble/股票采集页面迁移 |
| 数据 | Worker `trading_config` 一次性迁移；不迁移存量回测/research/Ensemble 记录；新 research 会话在现有 config JSON 中额外记录 `instrument_ids` |
| 文档 | 回测、Worker、research、模型中心验证文档更新；阶段 2–5 路线图写入本 spec |

### 2.3 明确不做

- 数据采集、指标提醒、因子、RL 的全链路 `instrument_id` 迁移（阶段 2–5，见第 9 节）。
- 为 Worker/research/Ensemble 新增股票或期货能力。
- 新建 DB 能力表、运行时探测交易所能力。
- 做“万能市场表单”或让共享组件接管提交。
- 不删除 `/api/v1/backtest/capabilities` 的兼容别名；保留一个版本后再移除。
- 重命名后端历史字段 `symbols`；它只在 research 等兼容边界继续存在。

### 2.4 不变式

- 一次提交只能属于**一个资产类别 + 一个 Venue + 一个 instrument class**。
- `asset_class`、`venue`、`instrument_class` 三者正交；不再压进 `market_type` / `candle_type`。
- `instrument_id` 是交易/研究身份；`raw_symbol` 只用于交易所原始代码和数据层边界。
- 能力矩阵是代码常量；提交时静态校验，再叠加 DB 检查（标的 active、股票 spec 等）。
- 共享组件不调用提交 API、不拥有 payload；页面保留自己的请求 DTO。
- disabled 组合不可选；资产类别可以以 disabled 卡片/选项出现，并说明缺什么。

### 2.5 成功标准

1. 四个页面市场字段全部来自同一份目录与矩阵，页面内不再硬编码资产类别/Venue/instrument class 选项。
2. Worker 旧请求字段 `exchange / market_type` 返回 422；迁移脚本幂等，unresolved 可追踪。
3. 回测、Worker、research、Ensemble 的标的字段分别使用 `InstrumentSelect`，不再出现 `instrumentMode`。
4. disabled 组合在 UI 不可选，强行提交被 400 拒绝。
5. 后端定向测试、前端 Vitest、`tsc -b`、ESLint、文档覆盖检查全绿。

---

## 3. 领域模型

### 3.1 术语

| 概念 | 取值 | 说明 |
|---|---|---|
| `asset_class` | `crypto` / `stock` / `futures` | 资产类别，一级维度 |
| `venue` | `BINANCE`、`OKX`、`XSHG`、`XSHE`、`CFFEX`、`SHFE`、`DCE`、`CZCE`、`INE` | 具体交易所，统一大写 |
| `instrument_class` | `spot` / `swap` / `equity` / `futures` | 合约/证券类别，由目录或 ID 推导 |
| `instrument_id` | `<instrument_code>.<VENUE>` | 统一身份；加密永续代码带 `-PERP` |
| `raw_symbol` | `BTCUSDT`、`600519` | 交易所/数据源原始代码，仅数据边界使用 |

示例：

- 加密现货：`BTCUSDT.BINANCE`
- 加密永续：`BTCUSDT-PERP.BINANCE`
- A 股：`600519.XSHG`

`instrument_id` 的第一段是 instrument code，不再用 `SYMBOL` 指代统一身份。后端 `symbols` 字段是历史兼容名，不进入新前端类型。

### 3.2 市场选择

共享层只处理与具体标的无关的选择：

```python
MarketSelection = {
    "asset_class": AssetClass,
    "venue": str,
    "instrument_class": InstrumentClass,
}
```

标的级校验（是否存在、是否 active、股票板块、pool 展开）仍由业务域负责。

### 3.3 历史值归一

| 旧值 | 新值 | 说明 |
|---|---|---|
| `market_type=spot` | `crypto + spot` | 现货 |
| `market_type=future/futures/swap/um/cm` | `crypto + swap` | 加密永续 |
| `market_type=margin` | 无 | 后端从未有独立 margin 执行路径，不映射为 instrument class |
| `candle_type=spot` | `crypto + spot` | research/Ensemble |
| `candle_type=future` | `crypto + swap` | research/Ensemble |
| `trading_mode=futures`（回测旧值） | `crypto + swap` | 仅历史迁移使用 |

`margin` 的处理：

- 新模型不再有 `margin` instrument class。
- Worker 存量 `market_type=margin` 迁移标记为 `unresolved`，不静默改成 `spot` 或 `swap`。
- Worker 能力矩阵中 crypto spot 为 disabled；即使把 margin 改成 spot，也不能启动，必须由用户重新选择可用组合。

### 3.4 能力所有权

- 市场事实（资产类别、Venue、instrument class、币种、结算、周期）归 `backend/markets/catalog.py`。
- 功能可用性（哪个 feature 能用哪个三元组）归 `backend/markets/capabilities.py`。
- 页面特有约束（回测资金模式、Worker 执行环境、research 时间窗）留在各业务域。
- `backend/config/capabilities.py` 是部署能力开关（`live_trading` 等），与市场能力无关，本设计不触碰。

---

## 4. 后端市场模块

### 4.1 模块结构

新增 `backend/markets/`（复数，避免与现有行情模块 `backend/market/` 冲突）：

| 文件 | 职责 |
|---|---|
| `catalog.py` | 资产类别、Venue、instrument class、币种、结算、周期等事实；`infer_asset_class()` |
| `capabilities.py` | feature 能力矩阵；`ensure_supported()`；能力状态与 reason code |
| `selection.py` | `MarketSelection` 类型、静态组合校验、默认值推导 |
| `routes.py` | `GET /api/v1/markets/catalog` |
| `__init__.py` | 只导出稳定接口，页面不直接 import 内部常量 |

`backend/backtest/markets.py` 保留为回测适配层：

- 标的 Venue 一致性、股票 `cn_a_share_spec`、pool 展开、`ResolvedSelection`；
- 调用 `markets.ensure_supported("backtest", ...)`；
- 重新导出 `MarketSelectionError`，避免现有测试 import 断裂。

### 4.2 目录响应

`GET /api/v1/markets/catalog` 返回全局目录 + 四个 feature 的扁平能力列表。以下为字段结构节选（真实响应包含完整的三元组笛卡尔积）：

```json
{
  "version": 1,
  "asset_classes": [
    {
      "key": "crypto",
      "label": "加密",
      "venues": [
        { "key": "BINANCE", "label": "Binance" },
        { "key": "OKX", "label": "OKX" }
      ],
      "instrument_classes": [
        {
          "key": "spot",
          "label": "现货",
          "currency": "USDT",
          "supports_margin": false
        },
        {
          "key": "swap",
          "label": "永续",
          "currency": "USDT",
          "settle": "usd_margin",
          "supports_margin": true
        }
      ]
    }
  ],
  "features": {
    "backtest": {
      "label": "回测",
      "markets": [
        {
          "asset_class": "crypto",
          "venue": "BINANCE",
          "instrument_class": "spot",
          "status": "ready",
          "intervals": ["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
          "capital_modes": ["per_symbol", "shared"]
        },
        {
          "asset_class": "futures",
          "venue": "CFFEX",
          "instrument_class": "futures",
          "status": "disabled",
          "disabled_reason": "futures_backtest_not_ready"
        }
      ]
    },
    "worker": {
      "label": "Worker",
      "markets": [
        {
          "asset_class": "crypto",
          "venue": "BINANCE",
          "instrument_class": "spot",
          "status": "disabled",
          "disabled_reason": "worker_spot_execution_not_ready"
        },
        {
          "asset_class": "crypto",
          "venue": "BINANCE",
          "instrument_class": "swap",
          "status": "ready"
        }
      ]
    },
    "research": {
      "label": "研究",
      "markets": [
        {
          "asset_class": "crypto",
          "venue": "BINANCE",
          "instrument_class": "spot",
          "status": "ready"
        }
      ]
    },
    "ensemble": {
      "label": "Ensemble 回测",
      "markets": [
        {
          "asset_class": "crypto",
          "venue": "BINANCE",
          "instrument_class": "swap",
          "status": "ready"
        }
      ]
    }
  }
}
```

约定：

- `asset_classes` 是全局事实，不含 feature 状态。
- `features.*.markets` 是扁平列表，每个三元组显式 `status`；disabled 必须带 `disabled_reason`。
- feature 特有字段（`intervals`、`capital_modes`）放在 market 条目内，不污染全局目录。
- `version` 用于前端缓存失效与契约测试；破坏性变更时递增。
- 第一版不做 `?feature=` 过滤，一次返回全量，前端缓存。

### 4.3 首波矩阵

| feature | crypto spot | crypto swap | stock equity | futures |
|---|---|---|---|---|
| backtest | ready（BINANCE / OKX） | ready（BINANCE / OKX） | ready（XSHG / XSHE） | disabled |
| worker | disabled | ready（仅 BINANCE） | disabled | disabled |
| research | ready（BINANCE / OKX） | ready（BINANCE / OKX） | disabled | disabled |
| ensemble | ready（BINANCE / OKX） | ready（BINANCE / OKX） | disabled | disabled |

矩阵是所有 venue × instrument class 的完整笛卡尔积；未列出的组合也显式写入 `disabled`，不靠缺省。

稳定 reason code：

| code | 含义 |
|---|---|
| `futures_backtest_not_ready` | 期货回测链路未接入 |
| `worker_spot_execution_not_ready` | Worker paper/live 只支持永续 |
| `worker_venue_not_supported` | Worker 执行仅支持 BINANCE |
| `worker_asset_class_not_supported` | Worker 仅支持加密 |
| `research_asset_class_not_ready` | research 仅支持加密 |
| `ensemble_asset_class_not_ready` | Ensemble 回测仅支持加密 |

### 4.4 校验接口

```python
def ensure_supported(
    feature: Feature,
    asset_class: str,
    venue: str,
    instrument_class: str,
) -> None:
    """不支持的组合抛 MarketSelectionError(code, message)。"""
```

- `venue` 统一大写后匹配。
- 未知 feature、未知 asset class、未知 venue、未知 instrument class 都按不支持处理，不默认 crypto。
- `MarketSelectionError` 带稳定 `code`；HTTP `detail` 仍返回可读字符串，不改现有错误响应形状。
- 默认值推导：
  - `default_selection(feature, asset_class)`：如果该资产类别只有一个 ready venue/class，返回它；否则返回空。
  - 前端与后端都可以用，但不是隐式提交值；页面决定是否套用。

### 4.5 端点与兼容

- 新端点：`GET /api/v1/markets/catalog`，无鉴权要求，只读。
- `GET /api/v1/backtest/capabilities` 保留为 deprecated 别名：
  - 内部读同一矩阵；
  - 响应重建为旧的回测专用嵌套形状，保证现有调用方不破；
  - 前端切到新端点后，后续版本删除。
- `infer_asset_class` 从 `backtest/markets.py` 移到 `markets/catalog.py`，回测与 research 共用；`backtest.markets` 保留 re-export。

---

## 5. 业务域接入

### 5.1 回测

- `backtest/markets.py` 的 `resolve_selection` 在标的级校验前调用 `ensure_supported("backtest", ...)`。
- `backtest/routes.py` 继续把 `MarketSelectionError` 转 400。
- `BacktestConfig` 契约不变：`asset_class + venue + instrument_ids`，`instrument_class` 仍由服务端从 ID 推导。
- `/backtest/capabilities` 变薄，不再维护独立目录常量。

### 5.2 Worker 新契约

`worker/schemas.py` 的 `TradingConfig` 改为：

```python
class TradingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_class: AssetClass
    venue: str
    instrument_class: InstrumentClass
    instruments_config: InstrumentsConfig = ...
    interval: str = "1h"
    trading_mode: Literal["live", "testnet", "paper"] = "paper"
```

- 删除 `exchange`、`market_type`。
- `extra="forbid"` 让旧字段直接 422，不做运行时兼容。
- `venue` 由 `field_validator` 统一 `strip().upper()`；空字符串 422。
- `asset_class` / `instrument_class` 使用共享枚举，不在 schema 层把 Worker 限死为 crypto/swap；路由层用 `ensure_supported("worker", ...)` 返回 400 和 reason。
- `trading_config` 是 JSON `Text` 列，不需要 Alembic 表结构迁移。
- `Worker.to_dict()` 顶层返回 `asset_class`、`venue`、`instrument_class`，删除 `exchange`、`market_type`。
- `GET /api/workers/{id}/state` 同步返回新字段；前端详情页改为读 `venue` / `instrument_class`。
- 响应中保留 `migration_status` / `migration_error`（若存在），供编辑页识别 unresolved；编辑页提交时只发送市场与交易字段，不把迁移元数据回传。
- `TradingConfig` 允许可选的 `migration_status` / `migration_error` 元数据字段（不参与执行），避免复制 Worker 时把响应中的迁移标记回传导致 422；`exchange` / `market_type` 仍然禁止。
- Worker 创建、更新、启动三处都调用 `ensure_supported("worker", ...)`：创建/更新拦新配置，启动兜底存量或手工改库后的非法组合。

### 5.3 Worker 内部收口

以下位置不再读旧字段：

| 位置 | 改动 |
|---|---|
| `worker/strategy_manager.py` | `trading_config["exchange"]` → `venue.lower()`；`market_type` → `instrument_class`；执行函数参数改名 |
| `worker/routes.py` | state 响应、optimize 的 `candle_type` 推导改读 `instrument_class` |
| `worker/models.py` | `to_dict()` 输出新字段 |
| 价格计划调用 | `instrument_class=swap` → 价格计划 `futures`；`spot` → `spot`；只在一个 helper 里映射 |
| `_normalize_paper_market_type` | 删除；paper 装配直接校验 `instrument_class == "swap"` |
| `start_rl_live` / `start_crypto_live` / paper 装配 | 参数改为 `instrument_class`，只接受 `swap`；错误文案说“Worker 当前仅支持永续” |

`trading_mode` 仍只表示执行环境（`live / testnet / paper`），不参与市场判断。主网闸门逻辑保持不变。

### 5.4 Worker 存量迁移

新增 `backend/collector/scripts/migrate_worker_configs.py`，镜像回测迁移脚本：

- 默认 `--dry-run`，`--apply` 才写库；支持 `--db`。
- 逐条扫描 `workers.trading_config`，已有完整新字段则跳过（幂等）。
- 转换规则：

| 旧值 | 新值 | 说明 |
|---|---|---|
| `exchange: binance` | `venue: BINANCE` | 统一大写 |
| `exchange: okx` | `venue: OKX` | 转换后仍会被矩阵 disabled，编辑页提示 |
| `market_type: spot` | `instrument_class: spot` | 普通现货配置 |
| `market_type: future/futures/swap/um/cm` | `instrument_class: swap` | 历史别名归一 |
| `market_type: margin` | unresolved | 无等价执行路径 |
| `market_type` 缺失/未知 | unresolved | 不猜 spot |
| `paper` + 全部 `-PERP` ID | `instrument_class: swap` | 与 paper 行情泵语义一致 |
| 股票/期货 venue、未知 Venue、空 Venue | unresolved | Worker 当前不支持或无法识别 |
| `instrument_ids` 为空或与新 class 冲突 | unresolved | 不生成一个无法启动的配置 |

- 迁移前后校验 `instrument_ids` 与 `instrument_class` 一致；混合现货/永续 → unresolved。
- unresolved 记录不删除旧字段，写入：
  - `migration_status: "unresolved"`
  - `migration_error: "<原因>"`
- 报告输出 `scanned / changed / unchanged / unresolved / errors`；重复执行仍报告同一条歧义。
- 不提供自动猜测或默认 venue；unresolved 由用户在编辑页重新选择，或人工修正后重跑脚本。

### 5.5 research

- 请求字段集合不变：`symbols`、`instrument_ids`、`candle_type`、`interval`、时间窗；`instrument_ids` 本来就是可选字段，本轮只是让 factor 也开始填它。
- 所有场景（factor / strategy / model）前端都提交 `instrument_ids`；factor 的计算仍用 `symbols`，`instrument_ids` 用于身份、校验和 provenance。
- `ResearchCreateReq` 的映射校验从“仅 strategy”改为“只要提供了 `instrument_ids` 就校验”；旧 factor 会话没有该字段仍可用。
- 路由在创建会话时：
  - 从 `instrument_ids` 推导 venue；
  - 由 `candle_type` 映射 `spot / swap`；
  - 调用 `ensure_supported("research", ...)`；
  - 缺 `instrument_ids` 的旧请求跳过矩阵校验。
- factor 的计算和回放不读 `instrument_ids`，不改变因子结果。

### 5.6 Ensemble

- 请求契约不变：`instrument_id + candle_type + interval + initial_capital`。
- 后端从 `instrument_id` 推导 venue，由 `candle_type` 映射 `spot / swap`，调用 `ensure_supported("ensemble", ...)`。
- 前端共享字段只用于生成 `instrument_id` 和 `candle_type`，不新增请求字段。
- `candle_type` 与 `instrument_id` 的合约类别必须一致；不一致 400。

### 5.7 错误映射

| 场景 | HTTP | 返回 |
|---|---|---|
| Pydantic 字段形状错误（旧字段、缺字段） | 422 | FastAPI 默认结构 |
| 市场组合不支持 | 400 | `detail` 为可读字符串，日志含 reason code |
| 标的不存在 / 股票 spec 非法 / Venue 不一致 | 400 | 沿用各业务域现有错误 |
| research/Ensemble 的 `candle_type` 与 ID 不一致 | 400 | 明确说明哪个 ID 与哪个 candle_type 冲突 |

---

## 6. 前端设计

### 6.1 模块结构

新增 `src/market/`：

| 文件 | 职责 |
|---|---|
| `types.ts` | `AssetClass`、`InstrumentClass`、`MarketFeature`、`MarketSelection`、目录类型 |
| `catalog.ts` | `fetchMarketCatalog()`、模块级 Promise 缓存、失败不缓存 |
| `useMarketCatalog.ts` | React hook：`{ catalog, loading, error, reload }` |
| `selection.ts` | 纯函数：过滤、默认值、组合校验、按 feature 取可用市场 |
| `MarketSelectionFields.tsx` | antd `Form.Item` 字段组 |

组件：

- `src/components/InstrumentSelect.tsx`：交易身份选择器，只返回完整 `InstrumentId`。
- `src/components/RawSymbolSelect.tsx`：由 `SymbolSelect.tsx` 改名，只返回 raw symbol。
- `src/components/useSymbolSource.ts`：两者共享的标的源加载/缓存/自选组展开 hook。

`src/pages/backtest/marketCapabilities.ts` 删除，回测改用 `src/market/`；对应测试同步替换。

### 6.2 `MarketSelectionFields`

```ts
type MarketSelection = {
  assetClass: AssetClass;
  venue: string;
  instrumentClass: InstrumentClass;
};

interface MarketSelectionFieldsProps {
  feature: MarketFeature;
  fieldNames?: Partial<Record<keyof MarketSelection, string>>;
  assetClassVariant?: 'select' | 'cards';
  showInstrumentClass?: 'auto' | boolean;
  /** 页面已有的部署级交易所开关；返回 false 的 Venue 不进入可选列表 */
  venueFilter?: (venue: string) => boolean;
  disabled?: boolean;
  /** 默认 true；false 时不自动补资产类别（Worker unresolved 要求用户显式重选） */
  autoFill?: boolean;
  onSelectionChange?: (
    selection: Partial<MarketSelection>,
    reason: 'user' | 'catalog',
  ) => void;
  children?: (ctx: {
    selection: Partial<MarketSelection>;
    catalog: MarketCatalog;
  }) => ReactNode;
}
```

默认字段名：

- `asset_class`
- `venue`
- `instrument_class`

行为：

1. 只从 `/markets/catalog` 取选项；不硬编码资产类别/Venue/class。
2. 资产类别以卡片或下拉展示；该 feature 下所有市场都 disabled 的资产类别仍显示，但不可选，并展示 reason。
3. Venue / instrument class 只展示当前选择下 `status=ready` 的组合；disabled 组合不进入可选列表。
4. `showInstrumentClass='auto'`：当前资产类别只有一个 ready class 时隐藏字段并自动写入该值；有多个时显示。
5. 只有单一 ready venue 时自动选中；有多个时留空，要求用户明确选择。`venueFilter` 在自动选择和选项计算前生效。
6. 资产类别变化时先清空 `venue` / `instrument_class`，再按单一选项自动填充；用户操作回调 `reason='user'`。
7. 目录刷新后，当前值仍存在于目录但为 disabled 时，**保留当前值**并以 disabled 选项展示，附 reason，同时让字段校验失败；用户必须显式改选。当前值已不在目录中时才清空并回调 `reason='catalog'`。
8. 组件不设置提交默认值，不调用提交 API；`defaultSelection(feature)` 由页面决定是否使用。
9. `assetClassVariant='cards'` 供回测沿用现有卡片视觉；其他页面用下拉。
10. 目录加载失败：字段禁用、显示可重试错误；不静默回退硬编码选项。
11. `onSelectionChange` 只在值实际变化时触发；挂载时补默认值不算用户操作，页面不得因此清空已加载的草稿/标的。页面只在 `reason='user'` 或值确实变化时清理依赖字段。

### 6.3 `InstrumentSelect`

```ts
interface InstrumentSelectProps {
  assetClass: AssetClass;
  venue?: string;
  instrumentClass?: InstrumentClass;
  mode?: 'multiple';
  source?: { dataPools?: DataPoolRecord[]; directSymbols?: string[] };
  allowPools?: boolean;
  disabled?: boolean;
  placeholder?: string;
}
// value / onChange 只接受 InstrumentId 或 InstrumentId[]
```

规则：

- crypto 必须同时有 `venue` 和 `instrumentClass`，否则禁用并提示“先选择交易所/合约类别”。
- stock 可以省略 `venue`，由六位代码和 `buildCnAInstrumentId` 显式推导 XSHG/XSHE；页面提供的 `source` 必须已按 Venue 过滤。
- futures 在本阶段没有 ready 组合，组件不渲染可选项。
- 选项来源仍走现有 collection symbols / 页面 `source`；组件把 raw 候选映射为完整 ID：
  - `crypto + spot` → `<code>.<VENUE>`
  - `crypto + swap` → `<code>-PERP.<VENUE>`
  - `stock` → `<code>.XSHG/XSHE`
- 自选组展开后统一转换；同一选择内出现重复 ID 时去重。
- 不再接受 `valueFormat` / `instrumentMode` / `exchange` / `marketType`。

`instrumentId.ts` 增加显式 `instrumentClass` 版本：

- `buildCryptoInstrumentId(raw, venue, instrumentClass: 'spot' | 'swap')`；
- 旧 `marketType` 参数在本次迁移中删除，调用方全部改新签名；
- `instrumentIdToRawSymbol` 继续用于数据边界反解。

### 6.4 `RawSymbolSelect`

- 由 `SymbolSelect` 改名，保持 raw 语义：
  - `valueFormat: 'slash' | 'compact'`
  - `query`、`source`、`allowPools` 行为不变
- 删除 `instrumentMode` 与相关分支。
- 现有 raw 调用方只改 import/组件名，不改业务逻辑。
- 后续阶段 2–5 再把对应调用方迁到 `InstrumentSelect`。

### 6.5 页面迁移

| 页面 | 市场字段 | 标的字段 | 提交映射 | 保留的页面特有字段 |
|---|---|---|---|---|
| 回测 | `MarketSelectionFields`（cards，`fieldNames={{ assetClass: 'assetClass', venue: 'venue', instrumentClass: 'instrumentClass' }}`） | `InstrumentSelect` 多选 | 已是新契约 | 资金模式、股票池、费率、参数覆盖 |
| Worker 创建/编辑 | `MarketSelectionFields`（`venueFilter` = 当前启用的交易所） | `InstrumentSelect` 多选 | 新契约；`trading_mode` 单独提交 | `trading_mode`、策略参数、周期、价格计划预览 |
| research（全部场景） | `MarketSelectionFields`（`venueFilter` = 当前启用的交易所） | `InstrumentSelect` 多选 | 提交 `symbols + instrument_ids`；`candle_type` 由 class 映射 | 场景、时间窗、因子/模型参数 |
| Ensemble 回测 | `MarketSelectionFields` | `InstrumentSelect` 单选 | 只提交 `instrument_id + candle_type` | 模型、周期、初始资金 |
| 股票数据采集 | 无（保持现有表单） | `InstrumentSelect` 多选 | `instrumentIds` | 日期范围、采集类型 |
| 数据采集 / 提醒 / 因子 / RL | 不涉及 | `RawSymbolSelect` | 原 raw 契约 | 原逻辑 |

补充：

- Worker 详情页、Worker 列表的状态/摘要行同步从 `trading_config.exchange / market_type` 改为 `venue / instrument_class`；`StartPlanConfirm` 的价格计划请求把 `instrument_class=swap` 映射为 `futures`。
- 回测的 `fieldNames` 是唯一使用 camelCase 表单名的页面；提交时仍转成后端 snake_case。
- research 的 factor 也使用 `InstrumentSelect`，不再有“无 venue 的 raw symbol 选择”路径；这是本轮有意的行为变化。

### 6.6 缓存与状态

- `catalog.ts` 用模块级 Promise 缓存；同一页面多个组件只请求一次。
- 失败不缓存；`reload()` 清缓存并重试。
- 不做 localStorage 缓存；刷新页面重新拉取，避免版本漂移。
- 目录 `version` 变化或显式 `reload()` 后，组件按新矩阵重新校验当前值。
- 所有页面共享同一份 `useMarketCatalog` 结果，不各自请求。

### 6.7 文案

- 资产类别/instrument class 用 i18n key 映射；后端 `label` 作为 fallback。
- Venue 用后端 `label`（交易所专名）。
- `disabled_reason` 映射到 i18n；未知 code 回退为 code 本身，便于定位。
- 新增 key 至少覆盖：
  - `market_asset_class`
  - `market_venue`
  - `market_instrument_class`
  - `market_loading`
  - `market_load_failed`
  - `market_retry`
  - `market_not_ready`
  - `worker_market_migration_unresolved`

---

## 7. 迁移、发布与回滚

### 7.1 发布顺序

Worker 迁移是本次风险最高的部分，按维护窗口执行：

1. 停后端与 Worker 驱动线程；备份 SQLite。
2. 跑 `migrate_worker_configs.py --dry-run`，确认 unresolved 为 0 或有明确处理方案。
3. `--apply` 写回；再跑一次确认 `changed=0`。
4. 部署新后端（`markets/` + 新 Worker schema）。
5. 部署新前端（`MarketSelectionFields` + `InstrumentSelect`）。
6. 启动后抽查 Worker 创建/编辑/启动，以及回测、research、Ensemble 各一条。

不做双写、不做运行时旧字段兼容。回测 `/capabilities` 别名保留一个版本。

### 7.2 unresolved 处理

- 编辑页遇到 `migration_status=unresolved`：
  - 展示“该 Worker 的市场配置需重新选择”；
  - 三个市场字段置空并禁用保存；
  - 用户选择矩阵中 ready 的组合后才能保存。
- 不自动回填一个看似可用的默认值。
- 如果用户不编辑，该 Worker 不能通过新 API 更新，也不能启动（内部代码只读新字段）。

### 7.3 回滚

- 前端可回滚到旧版本，但旧版本提交的旧字段会被新后端 422；回滚必须同时回滚后端。
- 迁移脚本写回的数据保留完整新字段；如需回滚到旧后端，必须恢复迁移前备份，不能只回滚代码。
- 发布说明必须写明这一点。

---

## 8. 测试与验收

### 8.1 后端

新增/更新：

- `tests/unit/markets/test_catalog.py`：目录结构、版本、三元组唯一性、Venue/币种/结算事实。
- `tests/unit/markets/test_capabilities.py`：矩阵完整性、ready/disabled、未知组合、reason code。
- `tests/unit/markets/test_selection.py`：默认值推导、静态校验。
- `tests/unit/backtest/test_markets.py`：回测适配仍校验股票 spec、Venue 一致性、pool。
- `tests/unit/backtest/test_backtest_config_contract.py`：`/capabilities` 别名与 `/markets/catalog` 的回测部分一致。
- Worker：
  - 旧字段 `exchange / market_type` → 422；
  - 新字段合法/非法枚举；
  - Worker 选择 spot、OKX、股票、期货 → 400；
  - `to_dict()` / state 响应返回新字段；
  - 迁移脚本：paper+PERP→swap、margin→unresolved、未知 venue→unresolved、dry-run 不写库、重复执行幂等。
- research：三个场景都能提交 `symbols + instrument_ids`；factor 结果不受 `instrument_ids` 影响；股票/期货被矩阵拒绝。
- Ensemble：现有 crypto/spot/swap 通过；股票/期货被拒绝；`candle_type` 与 ID 不一致 400。

### 8.2 前端

- `src/market/*.test.ts`：目录解析、过滤、默认值、失效值清理。
- `MarketSelectionFields`：只渲染 ready 组合；股票隐藏 instrument class；单一 ready venue 自动选中；disabled 资产类别展示 reason；目录失败可重试。
- `InstrumentSelect`：crypto spot/swap 生成正确 ID；stock 推导 XSHG/XSHE；自选组展开为完整 ID；缺 venue 的 crypto 禁用并提示。
- `RawSymbolSelect`：raw 模式行为不变；`instrumentMode` 删除后无编译残留。
- 页面级：
  - 回测提交 `instrument_ids`；
  - Worker 提交 `asset_class + venue + instrument_class`；
  - research 提交 `symbols + instrument_ids`，factor 也如此；
  - Ensemble 映射 `candle_type`；
  - Worker 编辑页能识别 unresolved 并阻止保存。
- 质量门：`tsc -b`、`vite build`、ESLint 0 error、Vitest 全绿、`i18n-audit --check` 通过。

### 8.3 文档

- `docs/testing/pages/backtest.md`
- `docs/testing/pages/strategy-worker.md`
- `docs/testing/pages/research.md`
- `docs/testing/pages/model-hub.md`
- `docs/architecture/multi-market-instruments.md`（如能力描述符/身份口径有变化）
- 迁移脚本的 dry-run/apply 命令写入发布说明。

### 8.4 验收清单

- [ ] `/api/v1/markets/catalog` 返回完整目录 + 四 feature 矩阵。
- [ ] 四个页面市场字段全部来自共享组件，页面内无硬编码选项。
- [ ] 回测/Worker/research/Ensemble 的标的字段均为 `InstrumentSelect`，无 `instrumentMode`。
- [ ] Worker 旧请求 422；迁移脚本幂等且 unresolved 可追踪。
- [ ] disabled 组合不可选；强行提交 400。
- [ ] research factor 使用 `InstrumentSelect` 且提交 `instrument_ids`。
- [ ] 后端定向测试、前端 Vitest、`tsc -b`、ESLint、`i18n-audit --check`、`docs/testing/check-coverage.mjs` 全绿。

---

## 9. 后续路线图（阶段 2–5）

本设计只实施阶段 1。以下每个阶段单独 spec → plan → 实施，不混入本次变更。

### 阶段 2：数据采集身份迁移

- collector task API/model 从 `symbols + exchange + market_type` 迁到 `instrument_ids`；
- 采集表单、数据池、行情订阅改用 `InstrumentSelect`；
- 决定 Parquet 存储是否引入 Venue 维度；若保持 raw 路径，必须在边界显式映射；
- 迁移存量 collector task。

关键风险：历史数据路径、跨 Venue 同名代码、采集任务重跑。

### 阶段 3：指标提醒身份迁移

- `IndicatorAlertRule` 从 `symbol` 迁到 `instrument_id`；
- 评估链路解析 Venue 取数；
- 迁移存量提醒规则；
- 图表/通知深链继续可用。

关键风险：提醒规则与图表 symbol 的兼容、通知内容。

### 阶段 4：因子身份迁移

- 因子请求/结果键从 compact `syms` 迁到 `instrument_id`；
- 处理跨 Venue 同名代码；
- 迁移因子元数据/结果索引；
- `FactorCompare` 改用 `InstrumentSelect`。

关键风险：因子结果兼容、历史因子库索引。

### 阶段 5：RL 身份迁移

- 训练/回测请求与模型元数据从 `symbol` 迁到 `instrument_id`；
- 旧模型兼容与推理映射；
- `RLTrainConfigForm` / `RLBacktestModal` 改用 `InstrumentSelect`。

关键风险：存量模型元数据、训练数据加载口径。

---

## 10. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| Worker 迁移漏掉某个 `market_type` 读取点 | 启动/价格计划行为错误 | 全仓 grep + 定向测试覆盖启动、paper、testnet、价格计划 |
| unresolved 配置被误保存 | 运行时使用错误市场 | 编辑页禁用保存；迁移报告逐条列出 |
| research factor 改为必须选市场 | 老用户操作路径变化 | 发布说明明确；旧会话仍可打开，新建会话要求市场上下文 |
| Worker OKX 被矩阵 disabled | 现有 OKX Worker 不能新建/启动 | 迁移保留 venue，编辑页提示改 BINANCE；不静默改写 |
| 前端目录缓存过期 | 页面显示旧能力 | 刷新页面重新拉取；`version` 变化触发重新校验 |
| 组件拆分后 import 遗漏 | 编译失败 | `tsc -b` + ESLint 全仓检查；删除 `SymbolSelect` 文件而不是保留别名 |
| `/backtest/capabilities` 别名形状漂移 | 旧调用方失败 | 契约测试对比新旧响应的回测部分 |

---

## 11. 实施顺序

1. `backend/markets/` + 目录端点 + 单元测试。
2. 回测适配 + `/capabilities` 别名 + 契约测试。
3. Worker schema / 内部收口 / 迁移脚本 / 迁移测试。
4. 前端 `src/market/` + `MarketSelectionFields`。
5. `InstrumentSelect` + `RawSymbolSelect` 改名 + 全量调用方迁移。
6. 四个页面接入；research factor 路径改造。
7. 文档、发布说明、全量验证。
