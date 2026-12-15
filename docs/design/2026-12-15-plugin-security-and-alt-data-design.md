# 插件安全定位与另类数据接入（决策稿）

日期：2026-12-15 ｜ 状态：待拍板（本稿不含实现；P0 文档纠偏已提交 `09de5a04`）
触发：GitHub issue #48「plugin idea: daily mentions and mood as factor columns」
关联：`docs/plugin.md`、`docs/plugins/overview.md`、`docs/testing/pages/settings.md`（历史雷区）

## 1. 结论先行

| issue 的前提 | 判定 | 依据 |
|------|------|------|
| 插件跑在沙箱里 | **假** | 插件经 `importlib` 加载进 FastAPI 主进程（`backend/plugins/plugin_loader.py:74`）；`PluginSandbox` 只有 try/except（`backend/plugins/plugin_security.py:54-71`）；`permissions` 仅安装时校验枚举（`plugin_installer.py:157-159`、`plugin_manager.py:271-272`） |
| 外部数据变成「因子模块能吃的新列」，core 不动 | **不成立** | 取数固定 7 列（`factor/engine.py:48`）；表达式可用列是 `_column_env` 里 9 个硬编码名（`engine.py:572-588`）；面板刻意不做 merge/asof（`factor/features.py:1-8`）；目录已占位 `social_buzz` 且 `supported=False`（`engine.py:318-322`） |

两个待定项由此拆出：**A 插件安全定位**、**B 另类数据怎么进因子体系**。唯一交点是：**抓取可以放插件，但「列」不能由插件在运行期注入。**

## 2. 决策项 A：插件安全定位

### A0 现状

插件 = 后端进程内的第三方 Python 代码，拥有服务进程全部权限（DB、文件、环境变量、任意出网），生命周期只有 register/start/stop + 一条 FastAPI 路由前缀。manifest 里的 `permissions` 是给人看的标签，`validate_permissions` 只校验字符串合法。

### A1 接受现状 + 降低误装风险（推荐，0.5-1 人日）

不做隔离，把「不知情」变成「知情」：

1. **安装期静态扫描**（新函数，`plugin_installer.py`）：AST 扫源码 import 与危险调用（`socket`/`httpx`/`requests`/`subprocess`/`os.system`/写文件/`sqlalchemy`），与 manifest `permissions` 求差集，输出 warnings 由安装确认弹窗逐条展示。**不是安全边界**，只是让「声明 database:read 却 import httpx」这种事暴露。
2. **安装弹窗明示**（`frontend/src/pages/setting/PluginManagement.tsx`）：固定文案 + ZIP 字节 sha256，写明「安装＝以服务进程身份执行其中任意代码，无沙箱」。
3. 文档口径已改（`09de5a04`）；`PluginSandbox` 保留但语义固定为异常兜底。

验收：装一个声明 `database:read` 却 import `httpx` 的测试插件，弹窗必须列出该不一致。

### A2 半隔离：抓取/重计算走子进程（可选，暂不实现）

复用 `BoundedJobPool`（`backend/jobs/pool.py:103`，spawn 进程池），把慢/不可信的抓取与逐日重算挪出主进程；插件通过宿主 API 提交任务、读结果落盘。

- 不解决 `register_plugin()` 在主进程执行（import 即执行的任意代码仍在）。
- 成本：中，约 2-4 人日（任务契约、进度、超时/取消）。
- 触发条件：出现第一个要跑不可信重计算的插件，或主进程被插件阻塞过。

### A3 真隔离：独立 worker + 网关 + IPC（明确不做）

| 依赖面 | 现状 | 拆进程代价 |
|--------|------|-----------|
| 路由注册/卸载 | `app.include_router`（`plugin_loader.py:79-81`）+ 按 prefix 从 `app.routes` 原地删（`:171-187`） | 高：需网关代理 `/api/plugins/*`，注册/卸载机制失效 |
| EventBus / 插件间调用 | 进程内同步回调 + 内存服务表（`plugins/event_bus.py:19-81`、`plugins/api.py`） | 高：必须 IPC 并重定顺序/异常/异步语义 |
| 数据库 | 模块级 `SessionLocal`（`plugins/plugin_store.py`），默认 SQLite（`collector/db/database.py:136-145`） | 中：子进程各自 init，SQLite 多进程写锁冲突 |
| 桌面打包 | PyInstaller onefile sidecar（`backend/quantcell-backend.spec`） | 高：每插件一进程＝每进程一份解压，冷启动代价叠加 |

收益只有「一个插件崩溃不拖垮主进程」；权限隔离要做了进程隔离才第一次真正存在。**结论：上第三方插件市场之前不做 A3**，写进文档作为已知限制。

### A 推荐

A1 立即做；A2 只留设计位；A3 明确排除并记录触发条件。当前插件生态是「自建 + 少数可信来源」，隔离成本远大于风险收益，先把「假安全」改成「真描述」。

## 3. 决策项 B：另类数据接入

### B0 先过 YAGNI 三问

1. **能合法落盘吗？** assetfeed 这类第三方 API 的再分发/存档条款、是否允许本地缓存 365 天；密钥放哪（现只有交易所凭证的加密存储，没有通用 secret store）。
2. **365 天够吗？** 日频列在 `rolling(30)`/`rolling(60)` 上有 warmup 缺口，因子有效样本显著缩水；正经历史研究通常要 3-5 年日频。
3. **有真实需求吗？** `social_buzz` 从 2026-12 占位至今无使用者，issue 也没给策略假设。

任一为「否/不确定」：不该接供应商，最多做 B1 的本地文件导入。

### B1 最小路线：独立数据集 + asof 拼列（推荐，2-3 人日 + 测试）

| 改动点 | 现状 | 改成 | 风险 |
|--------|------|------|------|
| `engine.py:572` `_column_env` | 9 个硬编码列 | 内置列 ∪ 已注册数据集列 | 中：未注册列当前落到「不允许的语法」通用报错（`engine.py:525`、`:568`），需改成「未知列」 |
| `engine.py:695` `load_raw_ohlcv` | 只读 K 线 parquet | 读后按数据集 schema 做 `merge_asof`（backward，容差=bar 周期） | **高**：PIT 错＝未来函数 |
| `engine.py:369` `_ALLOWED_COLS` | **死常量**（全仓零引用） | 删除，或改成注册表导出 | 低 |
| `service.py:442-455` 校验 probe | 3 行 5 列合成（`validate_factor_expression`） | 补合成 aux 列 | 中：漏改则新表达式存不进去 |
| `routes.py:1068` `/factor/validate` | 合成 OHLCV | 同上 | 中：该路由目前**零测试** |
| `sandbox.py:330` `with_derived_columns` | 代码因子列契约（7+vwap/amount） | 与 `_column_env` 同步扩列 | 中：两份手工对齐清单，容易漂 |
| `llm_miner.py:53-56/372` 挖掘 prompt | 只承诺 OHLCV 派生列 | 按标的/区间是否具备数据集动态给列清单 | 中：不改则模型不会用；乱给则候选全失败 |
| `engine.py:318` `social_buzz` | `supported=False` | 转正 | 低 |
| 落盘 | 无 | `data/alt/<dataset>/<symbol>.parquet`（timestamp, 值列, `published_at`） | 低 |
| 摄入 | 无 | CLI `quantcell data alt import --dataset mentions --symbol BTCUSDT --file x.csv`（第一版只收本地文件） | 低 |

**最小集合 vs 端到端**：只让 `evaluate_expression("cs_rank(mentions)", df)` 通过，只需改 `_column_env` 一处；要能保存、回测、挖掘，则需要上表前 6 项全改（loader 不给列，raw 永远没有该列）。

**自动跟随、不用改**：`factor/features.py` 的 `build_feature_frames` 与回测特征注入（`backtest/engine_service.py:688-703`）共用同一份 `raw_map`，列拼进 raw 即生效；代码因子沙箱拿到同一 df，列自动可见（沙箱只管 AST 白名单，不管列）。

### B1 的两个已知反例（必须避开）

- **ffill 不等于 PIT 安全**：`backtest/data_adapters/deriv_adapter.py:127-157` 的 `_align_feature_to_dataframe` 用 `reindex(method=ffill)` + `fillna(0.0)`。资金费按结算时点发生，ffill 够用；但日频聚合值若同一时间戳 ffill，会让当日 bar 看到「当日收盘后才知道」的值——可复用路径、不可复用语义。
- **实盘注入会悄悄消失**：`strategy/factor_injector.py:56-78` 用逐 bar 的 6 列（open/high/low/close/volume + 估算 quote_volume）喂 `evaluate_factor`，且异常只 `logger.debug` 后跳过。aux 因子在实盘必然算失败并静默消失 → 回测有信号、实盘无信号。要么同步给注入器接 asof 查询（需 bar 历史够），要么在因子元数据上标 `requires_dataset` 并禁止其进入实盘。**这条不做，B1 不能上线。**

### B2 进阶：插件作为数据源（B1 之上，触发后才做）

插件只做「抓取 + 写 dataset」，不往面板塞列；契约＝dataset schema（列/类型/粒度/时区/PIT 字段）+ 幂等写入 + 数据集版本号。成本：B1 + 3-5 人日。触发条件：B1 跑通且出现**第二个**数据源。

### B3 拒绝：把列拼进 K 线 parquet

日频与分钟 bar 粒度不匹配；`ParquetDataProvider.get_kline_data` 投影列固定（`quality/parquet_provider.py:82-105`）；不同数据源列本就不全（已按 footer schema 取交集）。污染 K 线口径、复算难。**不做。**

### B 推荐

B1 先做「本地文件导入 → 因子列 → 回测可用」，不接供应商；供应商/HTTP 抓取属 B2。若 YAGNI 三问都为否，连 B1 也先不做，只保留占位因子。

## 4. 交叉约束（选哪条都要写进实现）

1. **PIT**：日频「D 日观测」≠「D 日可用」。默认口径：D 日数据在 D 日收盘后可用，最早作用于下一根 bar；`published_at` 与 `date` 分开存，asof 用 `published_at`。
2. **时区**：数据集显式声明 tz；对齐按 UTC bar 边界（加密 1h/1d 均为 UTC，美股日线另说）。
3. **缺失值**：无讨论 ≠ 0，保留 NaN；`cs_rank` 的 `na_option` 语义要固定（当前 pandas 默认 keep），否则截面排名会因缺失悄悄变化（`engine.py:495-521` 截面路径）。
4. **可复现**：`factor_catalog.provenance`（`factor/models.py:30`）现在只记 `{"source": ...}`，需扩为记录数据集版本/hash；`code_hash` 只哈希代码（`engine.py:329`），数据集被供应商修订后同一因子结果会漂。`research/replay.py:92` 的重放同样要钉住版本。
5. **三模式一致**：paper/live 必须能读同一数据集，否则回测与实盘因子分裂（见 B1 反例二）。
6. **生存偏差**：美股 ticker 变更与退市需按「当时」身份对齐。

## 5. 测试与守护

| 位置 | 现状 | 改造后 |
|------|------|--------|
| `tests/unit/factor/test_factor_engine.py:302-308` | `unknown_col` 等必须抛错 | 保留负例，新增「已注册 aux 列可解析」正例 |
| `tests/unit/factor/test_sandbox.py:120-127` | 断言真实 parquet 只有 7 原始列 | 同步列契约，否则与表达式引擎漂移 |
| `tests/unit/factor/test_features.py:89-97` | 特征帧值 == 直接求值 | 新增 asof 对齐用例 |
| `tests/unit/factor/test_cs_operators.py:165-181` | `cs_rank(close)` 校验通过 | 增 `cs_rank(mentions)` 有/无数据集的两种用例 |
| `tests/unit/factor/test_inspection.py:239-242` | load→panel→close 对齐 | 不改（列只增不改） |
| `tests/unit/research/test_research_routes.py:316` | `lambda(*a, **k)` 打桩 loader | 新增 kwargs 需保持兼容 |
| `/factor/validate` 路由 | **无测试** | 补一条 |
| 新增 | — | **PIT 守护测试**：构造 D 日突刺值，断言 D 日当根 bar 因子值不含它 |

## 6. 分期与验收

| 阶段 | 内容 | 前置 | 估算 | 状态 |
|------|------|------|------|------|
| P0 | 文档纠偏（README、docs/plugin.md、docs/plugins/*、安装命令、历史雷区） | 无 | 0.5 人日 | 已完成 `09de5a04` |
| P1 | 拍板：A1 是否做静态扫描；B 是否启动、数据源选谁 | 本稿 | 决策 | 待定 |
| P2 | A1 实现：安装期静态扫描 + 弹窗明示 | P1 选 A1 | 0.5-1 人日 | 未开始 |
| P3 | B1 实现：dataset 存储 + asof 拼列 + 列注册表 + 两处校验 + 沙箱列契约 + `social_buzz` 转正 + PIT 守护测试 | P1 选 B1 | 2-3 人日 | 未开始 |
| P4 | B1 收口：日频刷新任务（`core/scheduler.py` 已有 APScheduler）+ 数据管理可见性 + 因子库「数据可用」标记 + 实盘注入拦截 | P3 | 1-2 人日 | 未开始 |
| P5 | B2 插件数据源契约 | P3 且出现第二数据源 | 3-5 人日 | 未开始 |

## 7. 明确不做

- 不为单个数据源造「插件注入因子列」的 ABI（破坏可复现性与三模式一致）。
- 不做 A3 整插件进程化（见 §2）。
- 不把另类数据列写进 K 线 parquet（§3 B3）。
- P3 之前不接任何第三方 API（无密钥托管、无许可证结论、无真实需求）。

## 8. 待拍板

1. A1 的安装期静态扫描做不做？（不做则只剩文档口径，误装风险仍在）
2. B 是否启动？启动则第一个数据集选谁（自建 CSV 试水 vs 直接接供应商）？
3. 另类数据是否需要进入回测特征注入，还是只做因子分析/IC 统计？
4. PIT 默认规则（D 日数据 D 日收盘后可用）是否接受？
