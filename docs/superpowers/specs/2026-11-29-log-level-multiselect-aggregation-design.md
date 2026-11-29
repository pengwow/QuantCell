# 日志级别多选聚合设计（移除重复 Rust 日志级别控件）

- 日期：2026-11-29
- 状态：已获用户批准（brainstorming 流程）
- 范围：QuantCell 前端 WorkerLogsPanel + 后端 worker 路由/strategy_manager；Rust（axon_quant）零改动

## 背景

上一轮落地了「Rust 引擎日志级别动态切换」（axon commit 47afa9c，QuantCell 系列提交至 c327b3d2），
在 worker 日志面板右侧新增了 Rust 级别下拉（单值 error|warn|info|debug）。它与左侧原有的
多选级别过滤器并存，产生三个问题：

1. **界面重复**：两个控件都叫「日志级别」，用户无法区分职责；
2. **i18n 缺词条**：右侧下拉 prefix 显示裸 key `rust_log_level_prefix`；
3. **语义割裂**：多选管前端显示过滤，下拉管 Rust 产出门限，互不知晓。

探索阶段确认的关键事实：

| 通道 | 数据链路 | 现状控制方 |
|---|---|---|
| worker 日志面板 | loguru → per-worker sink（`backend/worker/log_utils.py`，按 `extra["worker_id"]` 过滤）→ 文件/内存环 → SSE + `/logs/recent` | 左侧多选（纯前端 `filter` 白名单） |
| Rust 引擎日志 | Rust tracing → PyLogBridge → 标准 logging `"axon_quant.rust"` → stderr | 右侧下拉（tracing reload 层单值门限） |

**Rust 转发的日志目前不进 worker 日志面板**（backend 无标准 logging → loguru 桥接），
Rust 门限的实际作用是控制后端 stderr 的产出量。

## 需求映射（用户五点）

1. 移除重复的 Rust 级别下拉，仅保留原有多选 → 本设计核心；
2. 验证 `set_rust_log_level` 是否支持多级别 → **已验证：仅支持单值**
   （`crates/axon-worker/src/python_logging.rs`，非法值抛 `PyValueError`）；
3. Rust 仅单值时的适配方案：前端多选不变、后端聚合、转换为单值配置 → 采纳（方案 A）；
4. Rust 侧多级别同时生效可行性评估 → 见「方案 C 评估记录」：可行、不实施；
5. 任意多选组合正确生效 → 见「验证方案」。

## 已确认决策

| 决策点 | 结论（用户确认） |
|---|---|
| 多选排除级别的语义 | 显示语义：未勾选级别仍允许产出（超集），面板精确显示由前端白名单保证 |
| 聚合规则 | 门限 = 选中集合中最详细的一档（`error < warn < info < debug` 序数取最大） |
| 多选清空 | 禁止清空：空数组不应用（受控回滚），门限永远有定义 |
| 方案选型 | 方案 A：后端接收 `levels` 数组并聚合，POST body 破坏性变更（无外部消费方） |
| GET 端点 | 保留（排障 curl 查询口 + 已有测试覆盖） |

## 设计

### 架构

```
前端多选（唯一控件，保持现状交互）
   ├─ 职责 1：面板显示白名单（现状 filter，不变）
   └─ 职责 2：onChange → POST /workers/rust-log-level {levels: [...]}
                    │
后端聚合（routes.py 校验 → strategy_manager.py 聚合，路由不写业务逻辑）
   └─ 门限 = 选中集合中最详细一档 ──→ Rust set_rust_log_level（单值，零改动）
```

聚合规则严格化：选中最详细档作门限，保证**每个选中级别都可达产出**（tracing
`LevelFilter` 为最低门槛语义，`>=` 门限的事件全部产出）。边界：若用户选了
`{INFO, ERROR}`，门限为 `info`，未选的 WARN 仍产出（超集，已确认接受）；
DEBUG（低于门限）不产出，与白名单语义在该组合下恰好一致。

### 前端变更

文件：`frontend/src/components/worker/WorkerLogsPanel.tsx`、`frontend/src/api/workerApi.ts`

- **删除**：`RUST_LOG_LEVELS` 下拉 JSX、`rustLevel` state、挂载时 GET 回填 effect、
  `handleRustLevelChange`、`rust_log_level_prefix` / `rust_log_level_tip` 词条引用。
- **改造** `workerApi.setRustLogLevel(levels: RustLogLevel[])`：POST body
  `{ levels }`，仍返回 `{ level }`（聚合后单值，用于成功提示）。
- **多选 onChange 守卫**（禁止清空）：

  ```ts
  const handleLevelsChange = (values: string[]) => {
    if (values.length === 0) return; // 受控守卫：不 setState，antd 自动回滚
    setSelectedLevels(values);
    // 显示档选中集合 → Rust 档集合（大小写归一），聚合交给后端
    setRustLogLevel(mapToRustLevels(values))
      .then(res => message.success(`${t('rust_log_level_applied')}: ${res.level}`))
      .catch(err => { console.error('[WorkerLogsPanel] set rust log levels failed:', err); message.error(t('rust_log_level_failed')); });
  };
  ```

- **前端映射**：显示档（'DEBUG'|'INFO'|'WARN'|'ERROR'，大写）
  → Rust 档（小写）即大小写归一；onChange 传选中集合全量。
- **新增** 多选 Tooltip 词条 `rust_levels_tip`（zh-CN：「所选级别同时控制 Rust 引擎
  日志产出，自动取最详细档生效」；en 对应翻译），locale 文件同步，tsx 不新增裸中文行
  （i18n 审计基线不破）。

### 后端变更

文件：`backend/worker/routes.py`、`backend/worker/strategy_manager.py`

- `RustLogLevelRequest`：

  ```python
  class RustLogLevelRequest(BaseModel):
      levels: list[Literal["error", "warn", "info", "debug"]] = Field(min_length=1)
  ```

  空数组 / 非法值由 Pydantic 自动 422。

- `strategy_manager.py` 新增 `set_rust_log_levels(levels: list[str]) -> str`：
  内部按序数（error=0, warn=1, info=2, debug=3）取 max（最详细档）聚合，
  委托现有 `set_rust_log_level`（含幂等预装桥、日志、`_rust_log_level` 更新）。
  `get_rust_log_level` 与 GET 路由不变。
- POST `/workers/rust-log-level`：body 换为 `{levels}`，返回 `{level: 聚合值}`。
  破坏性变更说明：该接口为同日新增、唯一消费方是本前端，无历史用户。

### 方案 C 评估记录（Rust 侧多级别白名单，不实施）

- 可行性：可行。tracing 支持自定义 `Layer`，在 `on_event` 中查选中级别集合决定
  转发与否；`EnvFilter` 多指令合并语义仍是「最宽门槛」，无法表达白名单，
  所以真白名单必须自定义 Layer，成本中等。
- 结论：不实施。Rust 转发日志仅落 stderr（不在面板显示），白名单收益仅为省几条
  stderr 输出；显示精确性已由前端白名单保证（用户已确认显示语义）。
  若未来 Rust 日志接入面板且用户要求产出口精确白名单，再启动该改造。

## 边界与非目标

- Rust 日志可见性闭环（转发进 worker 面板）是**非目标**，本设计不改变现存
  去向（stderr）。多选对 Rust 的意义 = 控制 stderr 产出量 + 为将来接入面板预留门限。
- Rust 门限为后端进程级全局（跨 worker 页共用），与上一轮单选行为一致，不新增持久化：
  后端重启回退默认 `warn`，前端多选为页面态刷新即复位——两者本来就互不回读。
- 多选初始值保持现状（默认全选四档），页面加载不做 GET 反推多选。

## 验证方案

1. 后端单测（`tests/unit/worker/test_rust_log_level_api.py` 更新 + strategy_manager 聚合单测）：
   - 空数组 → 422；非法字符串 → 422；
   - `{error}` → `error`；`{info, error}` → `info`；`{debug, info, warn}` → `debug`（聚合正确性矩阵）；
   - mock axon 层断言 `set_rust_log_level` 收到的单值 = 聚合结果；
   - 聚合发生在桥幂等预装之后（沿用上一轮 `test_set_level_preinstalls_bridge` 契约)。
2. 手测矩阵（6 种非空组合）：POST → GET 回读一致 → `_emit_test_info_event` 产出符合门限；
   清空尝试被守卫回滚，面板与门限均不变。
3. 前端：`bun run build` 通过；eslint 无新增 error；i18n 审计基线不破。
4. 文档同步：`docs/testing/pages/strategy-worker.md` W15a 改写为多选联动描述；
   `docs/testing/MANIFEST.md` POST body 描述更新；`check-coverage.mjs` 全绿。
