# QuantCell 智能体工具体系研究与统一接入架构设计

> 调研范围：`backend/cli/`、`backend/agent/`、后端服务层（collector/backtest/marketdata/strategy/factor/rl/news/worker/jobs）、前端智能体工作台（`frontend/src/pages/agent/`）。
> 所有结论均基于当前代码库实际状态（2026-12-04），证据以文件路径标注。

---

## 1. 摘要

QuantCell 已具备三条彼此独立但高度同构的"工具"链路：

1. **CLI 层**（`backend/cli/`，19 个 typer 模块、约 80+ 子命令）——面向人类运维/开发，已有统一 JSON 输出与错误退出码约定；
2. **Agent 内置工具层**（`backend/agent/tools/`，12 个已注册工具 + 8 个未启用的实验性策略工具）——面向 LLM function calling，已有风险分级、参数校验、审批拦截与审计落库；
3. **服务层**（各业务模块的 service + `/api/v1/*` REST 路由）——真正的能力实现，CLI 与 Agent 工具都是其上的薄封装。

关键发现：**Agent 工具已经在"吃" CLI 层**——`agent/tools/trading/market_data.py` 等直接 `from cli.market import get_klines` 进程内调用 CLI 模块函数（[market_data.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/trading/market_data.py#L62-L64)），证明"CLI 函数门面 = 智能体工具"的路线在项目内已被验证。同时存在明确断点：`cli/agent.py` 的 `action` 命令组显式未实现工具执行（[agent.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/agent.py#L61-L69)），工具发现为启动时静态 rglob 扫描、无版本管理、无外部工具动态注册 API。

本报告给出：CLI 作为智能体工具的可行性论证与改造方案、工具标准化定义规范（基于现有 `Tool` 基类增量扩展）、工作台工具全生命周期方案、CLI/HTTP/函数三类工具的统一接入架构，以及测试、监控与迭代维护规范。

---

## 2. 现有工具体系完整盘点

### 2.1 Agent 内置工具（backend/agent/tools/）

注册机制：`create_registry()` 通过 `_discover_tool_classes()` 对 `tools/` 目录 `rglob("*.py")` 动态 import，收集所有 `Tool` 子类实例化注册（[tools/__init__.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/__init__.py#L13-L55)）。**注意：文件名以 `_` 开头的模块被跳过**，因此 `_strategy_experimental.py` 中 8 个策略工具当前不在注册表内。

| 工具名 | 文件 | risk_level | 参数要点 | 底层调用方式 |
|---|---|---|---|---|
| `read_file` / `list_dir` | [filesystem.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/filesystem.py) | read | path；受 `allowed_dir` 沙箱约束 | 直接文件系统 |
| `write_file` | filesystem.py | **write** | path/content | 直接文件系统 |
| `exec` | [shell.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/shell.py) | **dangerous** + requires_approval | command/timeout | `asyncio.create_subprocess_shell` |
| `web_search` / `web_fetch` | [web.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/web.py) | read | query/url/API key | 复用 `cli.web` 能力 |
| `get_klines` / `get_ticker` / `get_crypto_symbols` / `fetch_market_data` | [trading/market_data.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/trading/market_data.py) | read | symbol/timeframe(enum)/limit(max 1000)/exchange | 进程内 import `cli.market` 函数 |
| `get_news` / `get_market_sentiment` | [trading/news.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/trading/news.py) | read | 关键词/条数 | 进程内 import `cli.news` |
| `list_strategies` 等 8 个策略工具（未启用） | [trading/_strategy_experimental.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/trading/_strategy_experimental.py) | 未分级 | 策略名/回测ID/参数范围 | 进程内 service 直调 |

**Registry 执行管线**（[registry.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/registry.py#L49-L106)）：字符串参数 JSON 解析 → dangerous 拦截（除非 `QUANTCELL_AGENT_ALLOW_DANGEROUS=1` 信任模式）→ 只读 token scope 拦截 write/dangerous → `validate_params` JSON Schema 校验 → `await tool.execute()` → 计时 + `record_tool_call` 审计落库（[audit.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/core/audit.py)，表 `agent_tool_audit`）→ 错误结果统一追加"分析错误并换方法"提示回注 LLM。

**Agent 主循环**：[core/loop.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/core/loop.py) 将 `registry.get_definitions()`（OpenAI function 格式）传给 LLM，解析 `tool_calls` 后调 `registry.execute()`，结果以 `role="tool"` 消息回注上下文（[context.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/core/context.py#L133-L165)）。

**工具参数配置体系**：[config/tool_params.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/config/tool_params.py) 的 `ToolParamResolver` 按 **数据库配置 → 环境变量 → 模板默认值** 三级优先级解析运行期参数（API key 等敏感项），配套 [config/manager.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/config/manager.py) 与 REST 端点（`/api/v1/agent/tools/params/*`）。

### 2.2 CLI 命令体系（backend/cli/）

统一入口：`quantcell` / `python -m cli`，`__init__.py` 中 `app.add_typer(...)` 挂载全部子模块（[QUICKSTART.md](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/QUICKSTART.md)）。框架为 **typer**。公共约定在 [_common.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/_common.py)：`echo_json()`（`{"success": true, ...}` 结构化输出）、`echo_error()`（stderr + exit 1）、`handle_errors` 装饰器（异常→日志→exit 1）、backend 路径注入。

| 模块 | 子命令 | 功能域 | 底层实现 |
|---|---|---|---|
| `data.py` | download(已废弃)/export/status/list-symbols/list-local-data/delete-local-data/import csv/info/quality check·options/archive download·list·meta | **数据下载与处理** | 直调 `collector.utils.task_manager`、`utils.data_utils`、parquet 文件 |
| `market.py` | klines/ticker/symbols/fetch | 行情查询 | 直调 marketdata service（同步函数门面） |
| `news.py` | news/sentiment | 新闻情绪 | 直调 news service |
| `web.py` | search/fetch | 网页搜索抓取 | 外部 HTTP + API key |
| `strategy.py` | list/info/generate/analyze/diagnose/deploy/optimize | **策略管理** | 直调 strategy service；`analyze` 已对齐 agent 工具 `analyze_backtest_result` 三种输入源 |
| `factor.py` | list/get/instruments/analyze/compare/expression·code·composite·snapshot 子组/mine/catalog | **因子研究** | 直调 factor service |
| `rl.py` | train/models/backtest/lifecycle | RL 训练 | 直调 rl service（train 为长任务） |
| `backtest.py` | 委托 `backtest.cli.app` | 回测 | 转调 backtest 模块自带 CLI |
| `jobs.py` | config/selftest | 任务池运维 | 直调 `jobs/pool.py` |
| `worker.py` | summary/create 等 | Worker 管理 | **进程内直调 `WorkerCoreService`** |
| `account.py` | add/list/remove | 账户 | DB 操作 |
| `plugin.py` | install/uninstall/list/info/enable/disable/clean/pack/create | 插件管理 | 文件系统 + DB |
| `migrate.py` | run | 数据库迁移 | DB |
| `agent.py` | tool list·info / params 7 条 / session·chat·workspace·action(未实现) | Agent 自省 | **反射 `agent.tools.create_registry()` 与 `ToolParamManager`** |
| `tests_cmd.py` | main | 测试运行 | pytest 子进程 |

CLI 与 Agent 的现有交汇点有三处：① `cli/agent.py` 反射工具注册表（只读元数据，不执行）；② `agent/tools/` 反向 import `cli.*` 函数作为实现；③ `cli/strategy.py analyze` 与 agent 工具语义对齐。

### 2.3 服务层能力（工具的最终落点）

| 模块 | 核心 REST 前缀 | 关键入口 | 异步性 |
|---|---|---|---|
| collector（数据下载） | `/api/v1/collector`（data/data_pool/scheduled_tasks/market_data/exchanges/archive/deriv） | `collector/routes.py` 聚合注册 | 长任务走 task_manager |
| backtest（回测） | `/api/v1/backtest/run` | `service.run_backtest(...)`；`pool_enabled()` 时经 `backtest_job_manager.submit()` 投进程池 | 异步任务 + 进度记录 |
| marketdata | `/api/v1/marketdata` | 订单簿/OI/资金费率/K线回源 | async |
| strategy | `/api/v1/strategy` | 列表/版本/上传/解析/AI 生成 | async |
| factor | `/api/v1/factor` | 因子列表/表达式/定义 | async |
| rl | `/api/v1/rl` | 训练服务（进程池） | 异步长任务 |
| worker | `/api/v1/worker` | `worker_system` 单例（StrategyManager）+ `WorkerCoreService` | 驱动线程 |
| jobs | `/api/v1/jobs/queue` | `BoundedJobPool.submit()/status_counts()`——**统一异步长任务提交与观测** | 进程池 |
| agent | `/api/v1/agent` | chat/stream(SSE)、tools、sessions、audit、tools/params | async |

路由总注册见 [main.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/main.py#L110-L154)。

### 2.4 前端智能体工作台现状（`/agent?worker=12`）

- 路由与权限：[DynamicRouter.tsx](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/router/DynamicRouter.tsx#L93-L100)，`CapabilityGuard` 要求 `agent_gateway` 能力。
- `?worker=12` 含义：选中 worker id，写入 [agentWorkerStore.ts](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/store/agentWorkerStore.ts) 并持久化回 URL；缺省取首个 running worker（[Agent.tsx](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/Agent.tsx#L82-L132)）。
- 已实现：SSE 流式会话、工具调用链展示（名称/参数/结果/耗时，[ChatPanel.tsx](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/components/ChatPanel.tsx#L139-L181)）、**工具列表 + 参数配置抽屉**（[ToolListDrawerWithConfig.tsx](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/components/ToolListDrawerWithConfig.tsx)，走 `toolParamApi`）。
- 未实现：工具创建/注册 UI、工具版本视图、dangerous 工具的会话内实时人工确认交互（当前 dangerous 直接返回拦截文案给 LLM，而非挂起等待用户点击确认）。

### 2.5 现有体系缺口汇总

| 缺口 | 证据 |
|---|---|
| 无工具版本管理 | `Tool` 基类无 version 字段；registry 为 name→单实例 dict |
| 无外部工具动态注册 | 发现仅启动时 rglob 扫描；registry.register 无调用方 |
| 无 CLI→工具的通用适配器 | 每个 CLI 能力需手写一个 Tool 子类 |
| 长任务无工具化模式 | rl train / data archive download 等无 submit+poll 工具封装 |
| 审批为"软拦截" | registry 返回提示文案，无人工确认回路（前端无审批 UI） |
| 实验工具整组下线 | `_` 前缀文件名导致 8 个策略工具未注册 |
| 监控仅有审计表 | `agent_tool_audit` 有 name/params 摘要/status/duration，无聚合指标与告警 |

---

## 3. 专项一：CLI 命令作为智能体工具的可行性论证

### 3.1 可行性结论

**可行，且项目内已有两条被验证的路径**，但需区分"CLI 函数门面直调"与"CLI 子进程执行"两种形态：

- **路径 A（已验证，推荐为主）**：把 CLI 模块的**命令函数当普通 Python 函数进程内调用**。证据：`GetKlinesTool.execute` 直接 `from cli.market import get_klines; return get_klines(...)`。CLI 层事实上已是"同步函数门面 + 统一输出约定"，与工具接口天然对齐。
- **路径 B（补充）**：通过 `exec` 工具或专用 `CLITool` 适配器以**子进程**运行 `python -m cli <cmd> --json`。适合隔离性要求高、或第三方/插件 CLI。

### 3.2 优势

1. **元数据现成**：typer 命令自带参数名/类型/默认值/必填/help 文本，可机器提取为 JSON Schema（typer/click 的 `Command` 对象可枚举 params），无需重复声明。
2. **输出契约现成**：`_common.echo_json` 的 `{"success": bool, ...}` + `handle_errors` 的 exit code 1 + stderr 错误，已构成智能体可解析的成功/失败协议。
3. **人机同源**：同一命令既能被智能体调用，也能被工程师手工复现排障，调试成本最低。
4. **零 HTTP 环路**：进程内直调避免"后端调自己 REST"的认证、端口、序列化开销；子进程模式也仅需 DB/文件系统权限。
5. **覆盖面广**：约 80+ 子命令已覆盖数据下载、行情、因子、回测、RL、策略管理全链路，直接复用即得一个大工具集。

### 3.3 局限性

1. **同步阻塞**：CLI 命令函数是同步的，`Tool.execute` 为 async——直调会阻塞事件循环，需 `asyncio.to_thread` 包裹。
2. **输出面向人类**：部分命令输出彩色文本/表格而非 JSON（如 `params show`），智能体侧需要逐命令补 `--json` 或做输出规范化。
3. **长任务语义错位**：`rl train`、`data archive download` 是分钟~小时级任务，CLI 同步等待会耗尽工具超时；必须改走 jobs 池 submit→job_id→poll 模式（后端已有 `BoundedJobPool` 与 `/api/v1/jobs/queue` 基础设施）。
4. **风险不显式**：CLI 层没有 read/write/dangerous 概念，`strategy deploy`、`data delete-local-data`、`account remove` 等副作用命令需人工分级标注。
5. **冷启动开销**：子进程模式每次 import backend 依赖树（pandas/DB 引擎）秒级开销；进程内直调无此问题。
6. **参数扁平**：typer 参数是扁平 flag，复杂嵌套结构只能塞 JSON 字符串（如 `optimize --param-ranges`），Schema 表达力受限。
7. **退出码信息量低**：现约定仅 exit 0/1，无结构化错误码区分"参数错/依赖缺失/业务失败"。

### 3.4 现有 CLI 直接适配为智能体工具的改造方案

**总体思路：不重写 CLI，而是新增"CLI→Tool 自动装配层"，把 typer 元数据反射为工具定义。**

分阶段：

1. **P0 输出规范化补齐**：为高频命令（market/data/factor/strategy/backtest 的查询类）统一加 `--json` 或复用 `echo_json`，保证 stdout 单行可解析 JSON。
2. **P0 通用 CLITool 适配器**：实现一个 `CLIFunctionTool(Tool)` 包装器——构造入参为 `(cli_module_func, name, description, risk_level, param_map)`，`execute` 内 `await asyncio.to_thread(func, **params)` 并捕获 `typer.Exit`/异常转统一错误字符串。首批用适配器把 `cli.market`、`cli.news`、`cli.factor` 查询命令批量注册（替代手写 12 个薄封装类）。
3. **P1 元数据反射**：从 typer/click Command 对象自动生成 `parameters` JSON Schema（param 类型映射 + required + help→description + 默认值），消除手工双份声明。
4. **P1 长任务工具化**：定义 `AsyncJobTool` 模式——`submit` 返回 `{job_id}`，配套 `job_status`/`job_result` 两个通用只读工具；rl train、archive download、backtest run 走此模式（底层复用 `jobs/pool.py` 与 DB 任务状态）。
5. **P2 风险标注表**：以配置文件（而非代码）为每个 CLI 命令标注 risk_level，装配时注入；deploy/delete/remove 类默认 write 或 dangerous。
6. **P2 反向打通**：实现 `cli/agent.py` 的 `action` 命令组（当前显式 NotImplementedError），使其真正调用 `registry.execute()`，让 CLI 也成为工具的调试入口——完成 CLI↔Agent 双向闭环。

适配性分级：

| 类别 | 命令示例 | 适配结论 |
|---|---|---|
| 只读查询 | market klines、factor list、strategy list、data status | 直接适配，risk=read |
| 轻量写操作 | factor expression add、account add | 适配 + risk=write |
| 长任务 | rl train、data archive download、backtest run | 需 AsyncJobTool 改造 |
| 运维/破坏性 | migrate run、plugin install、data delete-local-data、strategy deploy | 不建议直接暴露；dangerous + 审批，或仅 CLI 人工使用 |
| 交互型 | tests_cmd、plugin create（脚手架问答） | 不适配，保持人工 |

---

## 4. 专项二：智能体工具标准化定义规范

规范以现有 [base.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/base.py) 为基线做**增量扩展**，不推翻已有契约（`name/description/parameters/execute/validate_params/to_schema` 保持不变）。

### 4.1 元数据结构

```python
class Tool(ABC):
    # —— 现有字段 ——
    name: str                      # 全局唯一，snake_case，LLM 调用标识
    description: str               # 面向 LLM 的功能说明（何时用/边界）
    parameters: dict               # JSON Schema (type=object)
    risk_level: str = "read"       # read | write | dangerous
    requires_approval: bool = False

    # —— 规范新增 ——
    version: str = "1.0.0"         # Semver；破坏性参数变更=MAJOR
    category: str = "general"      # data | backtest | strategy | factor | market | system ...
    timeout_s: int = 60            # 执行超时，超时即 kill/取消
    idempotent: bool = True        # 重试安全性，供失败重试策略参考
    long_running: bool = False     # True 时必须走 submit+poll 模式
    output_schema: dict | None     # 可选：成功返回的结构化 schema（JSON 时）
    examples: list[dict]           # 可选：1-3 条示例调用，注入 LLM 提示提升准确率
```

命名规范：`动词_宾语`（`get_klines`、`run_backtest`）；同一能力 CLI 命令与工具名建立显式映射表（如 `market klines → get_klines`），便于双向追溯。

### 4.2 参数声明规范

- 仅允许 registry `validate_params` 已支持的 JSON Schema 子集：`type/enum/minimum/maximum/minLength/maxLength/required/items/properties/description/default`。
- **枚举优先**：有限取值一律 `enum`（现有 `timeframe` 即范例），降低 LLM 幻觉参数。
- **边界显式**：数值必须带 min/max（现有 `limit ≤ 1000` 范例），防止大结果撑爆上下文。
- **敏感参数**：API key 等不进 `parameters`，走 `ToolParamResolver` 三级解析（DB→env→模板），工具 schema 对 LLM 不可见。
- 复杂结构参数用 `type: string` + JSON 内容并在 description 给出样例，或拆平为标量。

### 4.3 错误处理机制

统一约定（现有"错误: "前缀字符串升级为结构化但向后兼容）：

- 返回值仍为字符串（LLM 可读），但失败时以 `错误[<code>]: <message>` 格式，code ∈ `invalid_params | blocked_approval | blocked_scope | timeout | not_found | dependency | business | internal`。
- 抛出的 Python 异常由 registry 兜底捕获转 `internal`，**工具内部禁止裸 print**，日志走 `utils/logger.py`。
- 每种失败必须 `record_tool_call` 落审计（现有 registry 已覆盖 blocked/invalid/success/error 四态）。
- CLI 适配层映射：exit≠0 → `business`；stderr 含 traceback → `internal`；typer 参数校验失败 → `invalid_params`。

### 4.4 权限控制要求

三层防线（前两层已实现，第三层需补）：

1. **风险分级**：read 无条件；write 受 token scope 约束；dangerous 默认拦截，仅信任模式放行（现有）。
2. **调用方 scope**：`AgentToken` 区分 read/full（现有 `agent_caller` contextvar 机制）。
3. **人工确认回路（待建）**：dangerous 工具不再返回拦截文案，而是产生 `approval_required` 事件 → SSE 推送前端审批卡 → 用户确认后 registry 以一次性 approval token 放行执行，超时/拒绝回注 LLM。worker 维度可配置 `allow_dangerous` 白名单，取代全局环境变量开关。

---

## 5. 专项三：工作台工具全生命周期方案（`/agent?worker=12`）

### 5.1 现状基线

- 工具集 = 代码目录静态扫描，改工具必须改代码重启；
- 参数配置已 DB 化并有完整 REST（`/api/v1/agent/tools/params/*`）与前端抽屉 UI；
- 会话/审计/loop-status 均有 REST 端点；worker id（如 12）决定会话上下文。

### 5.2 工具创建

新增 **工具清单（manifest）机制**，支持四种来源统一描述：

```json
{
  "name": "download_klines",
  "version": "1.0.0",
  "category": "data",
  "adapter": "cli",                  // function | cli | http | mcp
  "entry": {"module": "cli.data", "func": "archive_download"},
  "parameters": { "...JSON Schema..." },
  "risk_level": "write",
  "long_running": true,
  "timeout_s": 300
}
```

创建途径：① 工作台"工具管理"页表单创建（http/cli 型无需写代码）；② 代码内 `Tool` 子类（复杂逻辑）；③ OpenAPI URL 导入批量生成 http 型工具；④ 插件包携带 manifest（复用现有 plugin 体系）。

### 5.3 动态加载

- 新增 DB 表 `agent_tools`（name, version, manifest_json, status, created_by, updated_at），与代码内工具在 `create_registry()` 合并：**代码工具为内置基线，DB manifest 工具为动态扩展，同名时 DB 覆盖内置（支持不改代码升级工具描述/参数）**。
- registry 增加 `reload()`：按 worker/session 粒度热重建工具表；SSE 推送 `tools_updated` 事件，前端刷新工具抽屉。
- 加载校验门禁：manifest 必须通过 schema 自检（参数合法、name 不与内置冲突或显式声明 override）才允许 active。

### 5.4 生命周期状态机

```
draft → active → deprecated → archived
          │                        ↑
          └──── disabled ──────────┘
```

- draft：可创建/试运行（仅创建者会话可见）；
- active：进入 `get_definitions()` 参与 LLM 调用；
- disabled：紧急下线开关（registry 过滤，保留审计）；
- deprecated：仍在列表但 description 注入"即将下线"提示，前端标黄；
- archived：不再加载，仅保留历史。
状态变更全部走 REST + 审计，dangerous 工具的 active 需管理员权限。

### 5.5 版本管理

- Semver：参数 schema 破坏性变更=MAJOR，行为兼容新增=MINOR，描述修正=PATCH。
- 同 name 仅一个 active 版本（MAJOR 不同可并存 `_v2` 后缀过渡）；`agent_tool_audit` 增记 version 列，使问题可回溯到版本。
- 每次激活保存 manifest 快照，支持一键回滚到上一版本。

### 5.6 前端配套

在现有 ToolListDrawer 基础上扩展"工具管理"页签：列表（状态/风险/版本徽标）、创建向导（CLI 命令选择器——直接读 typer 反射结果 / HTTP 表单）、试运行面板、启停与版本历史。间距遵循项目 antd `Space/Flex` 规范。

---

## 6. 专项四：统一接入架构与工程规范

### 6.1 分层架构

```
┌────────────────────────────────────────────────────┐
│ AgentLoop (core/loop.py)  ← 不变                    │
│   LLM ⇄ registry.get_definitions / execute          │
├────────────────────────────────────────────────────┤
│ ToolRegistry（扩展：DB manifest 合并 / reload /      │
│   approval 回路 / version 审计）                     │
├────────────┬────────────┬────────────┬─────────────┤
│ Function   │ CLIFunction │ CLIProcess │ HTTP        │
│ ToolAdapter│ ToolAdapter │ ToolAdapter│ ToolAdapter │
│ (service   │ (to_thread  │ (subproc + │ (httpx +    │
│  直调)     │  import cli)│  --json)   │  OpenAPI)   │
├────────────┴────────────┴────────────┴─────────────┤
│ AsyncJobTool：长任务 submit→job_id→status/result     │
│   （复用 jobs/pool.py BoundedJobPool + DB 任务态）    │
├────────────────────────────────────────────────────┤
│ 横切：ToolParamResolver(三级参数) · audit(落库) ·    │
│   metrics(成功率/耗时) · approval(人工确认)           │
└────────────────────────────────────────────────────┘
```

四类适配器的选择判据：

| 类型 | 适用 | 实例 |
|---|---|---|
| Function | 后端 service 已在同进程、需精细控制返回 | 现有 `_strategy_experimental` 工具复活 |
| CLIFunction | 能力已有 CLI 门面、同步轻量 | market/news/factor 查询（现有模式推广） |
| CLIProcess | 插件/第三方 CLI、需进程隔离 | `plugin list`、外部工具 |
| HTTP | 仅暴露 REST 的能力、跨服务 | `/api/v1/marketdata/*` 导入 |

统一原则：**所有适配器产出同一个 `Tool` 接口**，registry 及以下（校验/拦截/审计/回注）零改动复用。

### 6.2 测试标准

1. **Schema 合规测试**（CI 阻断）：对 registry 全量工具断言 `parameters` 为合法 object schema、name 唯一、description 非空、risk_level 合法——一个 pytest 遍历即可。
2. **契约测试**：每个适配器类型给 golden 用例（输入参数 → 期望输出结构/错误码），CLI 适配另测 exit code/stderr 映射。
3. **沙箱 dry-run**：write/dangerous 工具的单测必须在 tmp workspace + mock 网络/DB 下运行，禁止真实副作用；参照项目 conformance 门禁惯例。
4. **端到端**：经 `POST /api/v1/agent/chat/stream` 用固定 prompt 触发目标工具，断言 SSE 事件流中出现 `tool_calls/tool_result` 且 status=success（前端 store 已消费这两类事件）。
5. 动态工具加载回归：manifest 注册→reload→调用→禁用→再调用被拒，全链路小用例。

### 6.3 监控机制

- 现有 `agent_tool_audit` 已含 tool/参数摘要/status/duration_ms，扩展：`version`、`worker_id`、`session_id`、`error_code` 列。
- 聚合视图：`GET /api/v1/agent/tools/metrics`（按工具×日：调用量、成功率、P50/P95 耗时、blocked 次数）；工作台工具详情内嵌趋势小图。
- 告警阈值建议：单工具 5 分钟成功率 < 50% 且样本 ≥ 5 → 日志 warning；dangerous 拦截次数突增 → 提示检查信任配置。
- 敏感参数在审计摘要中保持脱敏（现有 ToolParamResolver 的 sensitive 标记复用）。

### 6.4 迭代维护规范

- 工具变更走 PR + manifest 版本递增；MAJOR 变更必须附迁移说明并在 description 保留旧参数提示一个迭代周期。
- 每季度审视 deprecated 工具，无调用（审计表 30 天零命中）即归档。
- 新增业务能力的标准动作固化为：service 实现 → CLI 命令（带 --json）→ manifest 注册（CLIFunction 适配器）→ 契约测试 → 工作台试运行，**不再手写 Tool 子类**（存量逐步迁移）。
- 文档同步：按项目规则更新 `docs/testing/pages/` 中 agent 工作台验证项并登记 MANIFEST。

---

## 7. 落地路线图

| 阶段 | 内容 | 依赖 |
|---|---|---|
| P0 | CLIFunctionTool 适配器 + `asyncio.to_thread`；高频查询命令补 `--json`；Schema 合规 pytest | 无 |
| P1 | typer 元数据反射生成 parameters；AsyncJobTool（submit/poll）接 rl train / archive download / backtest run；`agent_tools` 表 + manifest 加载 + reload | P0 |
| P2 | 人工确认回路（approval 事件 + 前端审批卡）；工具管理页签（创建/启停/版本）；metrics 聚合端点 | P1 |
| P3 | OpenAPI 批量导入、插件携带工具、存量 `_strategy_experimental` 迁移为 manifest 工具、CLI `agent action` 反向打通 | P2 |

---

## 附：证据索引

- CLI 注册与约定：[backend/cli/__init__.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/__init__.py)、[_common.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/_common.py)、[QUICKSTART.md](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/QUICKSTART.md)
- Agent 工具核心：[base.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/base.py)、[registry.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/registry.py)、[tools/__init__.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/__init__.py)、[audit.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/core/audit.py)、[tool_params.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/config/tool_params.py)
- CLI↔Agent 断点：[cli/agent.py L61-69](file:///Users/liupeng/workspace/quant/QuantCell/backend/cli/agent.py#L61-L69)、[market_data.py L62-64](file:///Users/liupeng/workspace/quant/QuantCell/backend/agent/tools/trading/market_data.py#L62-L64)
- 服务层：[main.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/main.py)、[jobs/pool.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/jobs/pool.py)、[backtest/routes.py](file:///Users/liupeng/workspace/quant/QuantCell/backend/backtest/routes.py)
- 前端：[Agent.tsx](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/Agent.tsx)、[ToolListDrawerWithConfig.tsx](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/components/ToolListDrawerWithConfig.tsx)、[agentStore.ts](file:///Users/liupeng/workspace/quant/QuantCell/frontend/src/pages/agent/store/agentStore.ts)
