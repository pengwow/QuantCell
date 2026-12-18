# 策略研究（/research、/research/:id）

## 前置
- 环境与 token 注入见 `../README.md` 第一节
- 列表页无数据依赖：库里没有研究会话时应渲染空态引导（R2），不是白屏
- 详情页（R4）需要**至少一条已存在的会话**：先跑 R1 看列表是否为空；为空则 R4 标记"跳过"并记录原因，
  或由 API 预置一条（`POST /api/v1/research/sessions`，**按需**——会真实调用 LLM，见 R9）
- R14/R15 需要**至少一条 `场景=strategy` 且有 trial 代码的会话**。本地开发库通常只有 `factor` 会话
  （实测 28 条全为 factor），此时 R14/R15 记"跳过"并写明原因；要真验就先新建一条 strategy 会话
  （同样会真实调用 LLM，按 R9 口径用 `zz_test` 命名并当场删除）。**不要**为了凑数据手改库或伪造 trial
- 回测侧只读：R15 会真的创建一个回测任务（`POST /api/v1/backtest/run` 同一实现），任务会出现在
  `/backtest` 列表里；验证后按回测页自身的删除方式清理，不要直接改库
- 导航入口：左侧菜单「策略研究」，或直接访问 URL
- 视图类型跟随系统设置「默认展示类型」（`defaultViewType`，默认 list）：验证卡片视图（R12）前先在
  设置→通用 把默认展示类型切「卡片」，不要误判为"页面没有卡片"

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| R1 | 直接打开 `/research` | 页头「策略研究」+ mono 副标「共 N 个会话」（N 与 `GET /api/v1/research/sessions` 返回的 total 一致）；页头右侧「新建研究」主色钮（30px 高/0 12px 内边距/radius 8）与「回测中心」默认钮；工具栏：搜索框（32px 高 / radius 8 / 宽 min(240px,58vw)，占位「搜索」）、模式下拉（默认「全部模式」）、状态胶囊组（全部状态/排队中/运行中/已暂停/已完成/失败/已取消，26px 胶囊 11.5px；选中项主色字 + 主色 45% 边 + 9% 底 + 550 字重）、右侧 mono 计数「显示 x-y / 共 z」、「刷新」按钮；主区域为卡片网格（12 卡/页）或表格（列头「会话 / 标签 / 状态 / 进度 / 成本 / 最优 IC_IR / 创建于 / 操作」）或空态文案 | L1 |
| R2 | 在无任何会话的数据目录下看主区域 | 空态（§6.13：46×46 图标块 + 主文案）显示「还没有研究会话。用 AI 提出假设、自动编码与验证，或先跑一轮快速验证。」，下方两个按钮「深度研究」（主色 mini-btn）「快速验证」和一条说明「深度研究会多轮提出假设并自动编码/评估；快速验证复用现有挖掘，成本更低。所有会话都受 LLM 调用与 Token 预算约束。」 | L1（仅当列表为空） |
| R3 | 模式下拉选「深度研究」 | 列表刷新并发出 `GET /api/v1/research/sessions?...&mode=deep&...` 且返回 200；工具栏计数与筛选联动且页码归 1；若结果为空，空态为「没有符合条件的会话」而不是 R2 的引导态 | L1 |
| R4 | 点击列表中任意一行（或卡片） | 就地展开详情面板（不再直接跳页），点面板内「查看 详情」（或操作列「查看」）才跳转 `/research/{id}`；页面标题为该会话名（无名时「研究会话 #id」），标题下 chip 组为「状态 / 场景 / 模式」，副标 mono「创建于 … · 进度：x/y 轮 · 最优 IC_IR：…」；主/侧栏两列出现「运行状态」（左，含「进度：x/y 轮」「LLM 调用（已用 / 上限）：…」「最优 IC_IR：…」与 Token 圆圈）与「运行事件」（右）两张卡片，左右列无内容重叠/溢出 | L1（需已有会话） |
| R5 | 在详情页点标题行左侧返回箭头 | 回到 `/research`，列表重新加载（`GET /api/v1/research/sessions` 200） | L1 |
| R6 | 详情页看试验表 | 表格可见（列头「轮次/候选 / 状态 / 假设 / IC / IC_IR / OOS / 决策 / 异常 / 操作」）或空态「暂无试验记录」；表上方有「勾选 2–5 条试验进行对比」与按钮「对比（已选 n）」且按钮在未选满 2 条时置灰；表格下方为分页条（1px 上边线，左「共 N 条 · 每页 [12|24|36|48|96]」右页码+跳至） | L1 |
| R7 | 研究运行中，停留在列表页约 6 秒 | 网络面板可见重复的 `GET /api/v1/research/sessions?...`（间隔约 5s）；详情页运行中为约 3s；会话进入终态（已完成/失败/已取消）后详情页轮询停止。全程无控制台错误；搜索激活时同一周期多一条 limit=100 的窗口请求（见历史雷区） | L2 |
| R8 | 点「新建研究」→ 不选品种直接「开始研究」 | 抽屉标题「新建策略研究」，chrome 按规范：面板底色 --bge、左缘 1px --bd、无圆角，header 内边距 12px 16px、标题 13.5px/650，body 内边距 16px，输入/下拉控件高 32px、radius 8；含「研究场景 / 研究模式 / 名称 / 资产类别 / 交易所 / 交易品种 / 标的 / 周期 / 数据窗口」；未选品种时表单红字「请至少选择一个标的」，**不发** `POST /api/v1/research/sessions` | L2（不建数据） |
| R9 | 以 `zz_test` 为会话名新建一条快速验证，创建后立即「取消」，再删除该会话 | 创建后跳转 `/research/{新id}`；详情页点「取消」弹出「取消研究会话」（正文「取消后当前进度保留，但不会继续执行。」，按钮「确认取消 / 再想想」），确认后状态 chip 变「已取消」；回列表对该行点删除 → 弹「删除研究会话」，确认后提示「已删除」，`DELETE /api/v1/research/sessions/{id}` 返回 200，行消失。**用 `zz_test` 前缀命名并当场删除**；真实发起研究会消耗 LLM 配额，属外部依赖 | L2（外部依赖：LLM 提供商与配额） |
| R10 | 对「运行中」的会话点删除按钮 | 删除图标置灰，悬浮提示「仅已结束的会话可删除」；若绕过前端直删，后端返回 409 | L2（可仅验置灰） |
| R11 | 搜索框输入某会话名/ID 片段 | 列表**即时过滤**（无需回车）、页码归 1；计数变为「显示 1-x / 共 x」（x=命中数，客户端过滤）；命中为 0 → 空态主文案「没有符合条件的会话」（与无数据引导态 R2 文案不同）；清空搜索框 → 恢复服务端分页口径 | L1 |
| R12 | 系统设置=卡片时，检查卡片与分页条 | 卡片：底 --card、边 --bd、圆角 10px、卡名 mono（13px/650）、chip 组（场景 info / 模式 quiet；运行中 info 带 5px 脉冲点、已完成 ok、排队/取消 quiet）+ 右侧 mono 11px 时间、底部 mini-btn 文字动作（查看/暂停/继续/继续研究/取消/复制配置，删除在卡片右上角）；分页条：1px 上边线、上距 12px、内衬 9px，左「共 N 条 · 每页 [12|24|36|48|96 ▾]」右页码（28px 钮，当前页主色 10% 底）+「跳至 [__] 页」；切档位页码归 1 | L1 |
| R13 | 点状态胶囊「已完成」 | 列表请求带 `&status=completed` 返回 200 且仅显示已完成会话；胶囊选中态转主色；切回「全部状态」恢复 | L1 |
| R14 | 打开一条 `场景=strategy` 的会话详情，看试验表「操作」列 | 每行在「详情」旁多一个「转回测」小钮（与「详情」同尺寸默认钮，不是彩色 Tag）；无代码的 trial（`has_code=false`）按钮置灰并悬浮「该 trial 没有可回测的代码」；已采纳过的 trial 悬浮提示「策略 xx 已入库，将直接用它建回测任务」；`场景=factor/model` 的会话**不出现**该动作（不是置灰） | L1 |
| R15 | 点某一行的「转回测」 | 发出 `POST /api/v1/research/sessions/{sid}/trials/{tid}/to-backtest` 返回 200，响应 `data={task_id, strategy_name:"rs_<sid>_<tid>", reused_promotion:false}`；成功提示「已创建回测任务（策略 rs_<sid>_<tid>）」并带「查看回测」链接；该行按钮就地变「查看回测」，**再点只跳 `/backtest` 不再发请求**（不重复建任务）；到 `/backtest` 列表能看到该任务，`GET /api/v1/backtest/progress/{task_id}` 能轮询到进度。库内无 strategy 会话时本项记"跳过"（见前置）：本次实现落地时库内 28 条会话全为 factor，200 路径只有单测覆盖（`test_run_backtest_task_keeps_real_validation_and_persists`），400/404 路径已在真实服务上实测 | L2 |
| R16 | 依次触发四类失败：无代码 trial、factor 会话直连接口、会话缺数据窗口、用别的会话 id 调同一 trial | 分别看到后端原文：400「该 trial 没有可回测的代码」、400「场景 factor 的 trial 不是可回测的策略代码，只有 strategy 场景支持转回测」、400「会话配置缺少 start, end，无法确定回测标的与数据窗口」（缺哪个字段就列哪个）、404「trial 不属于该会话」；前端原样展示，不替换成通用错误文案（不出现 `[object Object]`） | L2 |
| R17 | 在浏览器网络面板检查 R15 的请求体/后端日志及生成的回测任务 | `strategy_params` 等于该 trial 的 `task_json.params`（没有就是 `{}`）；后端从会话 `config_json` 读取同序 `symbols`（仅行情定位）与 `instrument_ids`（策略/回测身份），以及 `interval`/`start`/`end`，**没有**全市场/全历史/默认窗口或默认 BINANCE 的兜底值被填进去；生成任务的完整 ID 与会话一致 | L2 |
| R18 | 列表页看一条 `场景=strategy` 的会话卡片（表格视图看操作列） | 卡片/操作列出现「转回测」动作，作用于该会话的 `best_trial_id`；无最优轮次时按钮禁用 + Tooltip「会话还没有最优轮次，暂不能转回测」；点击时校验 `has_code`，无代码提示「该 trial 没有可回测的代码」且不发请求；成功后 toast 内含「查看回测」深链至 `/backtest/detail/{task_id}` | L2（写操作：创建并启动回测任务） |
| R19 | 打开一条 strategy 会话详情页看页头按钮组 | 按钮组**首位**出现会话级「转回测」钮（仅 `场景=strategy` 且有 best trial 时出现，factor/model 会话不出现）；建任务成功后**本次会话内**该钮就地变「查看回测」并直接跳 `/backtest/detail/{task_id}`（再点只跳转不发请求）；刷新页面后映射丢失、钮回到「转回测」（详情接口不返回已建任务 id，属已知限制；再点会**新建一个回测任务**，策略文件复用不重写）；trials 表行内「转回测」入口仍保留（R14） | L2 |
| R20 | 看详情页「结论」卡 | 有 best trial 时该卡出现，md 渲染含 依据（`judge.reason`）/ 指标（metrics）/ 配置（会话 config）；某字段缺失时该段**整段省略**（不留空标题/空段）；无 best trial 时整卡不渲染 | L1 |
| R21 | 分别打开 factor 与 strategy/model 新建抽屉 | 三种场景都显示同一组 `MarketSelectionFields`（资产类别 / 交易所 / 交易品种）与 `InstrumentSelect`，只列 `research` feature 的 ready 组合；未选 venue 时标的禁用，不默认 BINANCE。选定后可多选：自选组当场展开为该 Venue 的完整 ID，搜索 raw symbol / 组名可命中；切换资产类别、交易所或交易品种会清空旧标的。提交体同时含 `symbols`（由完整 ID 反解的 raw，供行情/因子计算）与 `instrument_ids`（完整 ID），两者同序等长；`candle_type` 由 `instrument_class` 映射（swap→`future`，其余→`spot`）。旧会话复制时从 `instrument_ids` 推导 venue/class，旧会话无完整 ID 则留空要求重选 | L1 |
| R22 | 选一个本地无 Parquet 的标的（如 `ETHBTC.BINANCE` 1h）后点「开始研究」 | 提交前直接发 `GET /api/v1/backtest/precheck-data?instrument_ids=…&intervals=1h&asset_class=crypto&venue=BINANCE&candle_type=spot`（三种场景都用完整 ID 预检，不再先反解 raw；`asset_class+venue` 取表单市场三元组，`candle_type` 由交易品种映射 swap→`future`），命中缺失则**不发** `POST /api/v1/research/sessions`，弹「缺少分析所需行情数据」：Tag 显示完整 `ETHBTC.BINANCE · 1h`（老响应才显示 raw）、可跳「数据管理」、主钮「立即下载并继续」；点主钮发 `POST /api/v1/data/download`（`instrument_ids` 优先取预检回传 ID，老响应按本次完整 ID ∩ 缺失 raw 反查、Venue 不被改写，`interval` 为数组、`data_type=kline`、`mode=inc`，起止取数据窗口），进度条 + 逐品种状态跑到 100% 后自动续跑提交建会话；若历史 raw 请求没有可映射的完整 ID，则只显示可读错误「无法确定要下载的品种…」、不发下载请求，绝不能报 `INVALID_INSTRUMENT_ID`。取消只中止前端轮询、后台任务继续。数据齐备时该步骤跳过，直接创建 | L2（真实下载会写数据目录；验证后可在数据管理页删除该品种） |
| R21 | 看 trials 表上方的「Top 5 轮次」小表 | 按 OOS Sharpe 降序排列，列「排名 / 轮次 / 假设 / IC / IC_IR / OOS Sharpe / 决策」；无 Sharpe 数据的 trial **不入榜**（不按 0 参与排序）；不足 5 条按实际条数渲染；全部无数据时整卡不渲染 | L2 |
| R22 | 列表态点首行 / 卡片态点首卡（系统设置切卡片前后各验一次） | 行/卡不再直接跳页，而是就地展开详情面板：`.qc-exp-panel` 含会话名 + 场景/模式 chip、进度 `x/y`、最优 IC_IR、成本（LLM 调用次数 + tokens）、创建于、状态，以及「查看 详情」主色按钮；**列表与卡片展开的是同一块面板**（`innerText` 空白归一后逐字相等）；点面板内「查看 详情」（或操作列「查看」）才跳 `/research/{id}`；卡片态面板落在该卡所在视觉行下方、跨整行且同行卡数不变；再点同卡收起；Esc / 搜索 / 筛选 / 翻页 / 切视图均收起；首载不自动展开，全程无 console error | L2 |

## 历史雷区
- **缺数据守卫把 raw 当完整 ID 反解，研究新建点击下载报 `INVALID_INSTRUMENT_ID`（2026-12-18，已修）**：研究抽屉仍把 raw 传给 `useFactorDataGuard.ensureData`，且没传 `market`；`startDownload` 在判断 `requestedIds.every(isInstrumentId)` 前就无条件 `instrumentIdToRawSymbol(id)`，抛 `INVALID_INSTRUMENT_ID`，被 catch 拼成「数据下载失败：INVALID_INSTRUMENT_ID」。现在研究新建同因子页一样用完整 `instrument_ids` 预检并向 hook 传表单的 `asset_class+venue`，`startDownload` 用 `resolveMissingInstrumentIds` 先校验完整 ID 再反查缺失 raw；raw/混合列表不再反查、不猜 Venue（原硬编码 `SYMBOL.BINANCE` 已删），无法映射时给可读错误且不发下载请求。`useFactorDataGuard.test.tsx` 覆盖完整 ID 下载载荷（OKX 身份保留）与历史 raw 不崩；改动守卫或研究提交字段都要跑。
- **研究会话的 raw `symbols` 与完整 `instrument_ids` 不能混用（2026-12-05；2026-12-07 起 factor 也提交两者）**：`symbols` 用于建会话后研究执行/回放的本地行情定位，下载不用它；`instrument_ids` 用于身份/市场校验、strategy/model 回测、参数覆盖和账务；两者必须同序等长，后端还会逐项校验 raw 相同、现货/永续类型与 `candle_type` 一致；错序、类型不匹配或同一 raw 对应多个 ID 会拒绝创建/转回测，不能只校验数量。前端现在所有场景都只用 `InstrumentSelect` 产出完整 ID，提交前再反解 raw，不再让 factor 走 raw-only 分支。复制缺少 `instrument_ids` 的旧会话时，交易所留空并要求用户重新选择，禁止按历史 raw 代码猜 BINANCE。预检接口接收完整 ID 时会在行情边界反解 raw，但 `/api/v1/data/download` 只收完整 `instrument_ids`，不要再反解成 raw 下发；研究执行/回放目前仍按 `symbols`（raw）定位 Parquet，同 raw 跨 Venue 多个本地文件会歧义，待后续贯通。
- **列表/卡片点开是详情面板，不是跳页**（2026-11-24 起）：行/卡点击只切换展开态（两种视图共用同一个 `expandedKey`），进详情必须点面板内「查看 详情」或操作列「查看」。不要再把「点行没跳页」判成 bug。
- **`ExpandableCardGrid` 的 `renderExpanded` 入参不是展开项**：组件为定位插槽会把面板渲染在「展开卡所在视觉行的最后一张卡」之后，回调参数就是那张卡的 item。页面侧必须用 `expandedKey` 自己取会话再传给面板（当前实现是闭包 `expandedRow`），否则首行/首卡打开会显示同行末位卡的数据。改动该组件前先修这个语义。
- **轮询是常态，不是 bug**：列表 5s、详情 3s 自动刷新（详情在终态后停）。验证"页面在动"时先看是不是轮询；同一请求短时间重复出现属预期。
- **搜索是客户端窗口过滤**：`/research/sessions` 无 keyword 参数，页面在「当前模式/状态筛选下 limit=100 的窗口」内做名称/ID 匹配——命中数可能小于全库真实命中数；数量口径以返回的 total 为准。窗口上限 100 是后端 limit 校验（le=100）决定的天花板，升级路径是后端补 keyword 检索。
- **事件可能重复追加**：详情页按 `seq` 增量拉 `/research/sessions/{id}/events`，曾出现 StrictMode 双挂载导致同一 seq 追加两次（React key 重复警告）。现已用"单飞"标志（同一时刻只允许一个 load）防护——若看到表格/事件区 key 重复告警，即该防护被破坏。
- **非终态会话删除被后端拦**：`DELETE` 对 pending/running/paused 返回 409，前端只对终态放开删除；不要用"删不掉"判断为前端 bug。
- **快速验证不支持暂停**：`quick` 会话没有暂停入口（后端 409），只在 deep + running 时显示「暂停」。
- **新建即触发真实 LLM**：`POST /research/sessions` 会启动真实研究作业，无 provider 时创建成功但会话很快「失败」。属环境问题，不是页面缺陷；失败态会话同样可删除，可用来做 R9 的清理样本。
- **`?seed=<factor>` 会自动弹新建抽屉**：因子详情「基于此因子研究」跳进来时 URL 带 seed，抽屉自动打开并清掉 query。验证列表页时若抽屉莫名弹出，先检查 URL。
- **卡片/表格视图跟系统设置走**：页面不提供视图切换（`useViewType` 读 `defaultViewType`）；截图对不上视图时先看设置→通用→默认展示类型，再怀疑页面。
- **转回测只用真实记录，缺项就报错**：`to-backtest` 的 `strategy_params` 必须来自 trial 的 `task_json.params`，`symbols`/`interval`/`start_time`/`end_time` 必须来自会话 `config_json` 的 `symbols`/`interval`/`start`/`end`；任一必需项缺失返回 400 并列出缺的字段名。**不许**为了"能跑"默认成全市场/全历史/默认窗口——那会让回测结果与研究记录对不上且无法追溯。
- **`/backtest` 不支持用 URL 定位任务**：转回测成功后的「查看回测」只跳 `/backtest` 列表，**不要**为了"定位"伪造 `task_id` 之类查询参数；需要看具体任务请到列表里找（任务 id 已在成功提示里给出）。
- **转回测必须复用 `POST /backtest/run` 的构造与校验**：后端 `research/routes.py::_run_backtest_task` 直接构造 `BacktestRunRequest` 并调用 `run_backtest`，目的是继承 LLM replay 校验、时间范围处理、任务行落库与进度跟踪。**禁止**为了省事改成直接调 `BacktestService.create_task`——那会绕过校验、且任务在回测页不可见（无 `backtest_tasks` 行/无进度）。改这里时先看 `test_run_backtest_task_keeps_real_validation_and_persists` 是否仍绿。
- **转回测成功后跳任务详情**（2026-11-23 起）：`/backtest/detail/{task_id}`，只有拿不到 `task_id` 才退回 `/backtest` 列表。退回列表会让用户以为任务没创建（旧行为，已迭代）；上文「`/backtest` 不支持用 URL 定位任务」只约束「伪造查询参数」，详情页有 id 路径即可直达
- **OOS Sharpe 取值口径**：优先 `metrics_oos.sharpe_ratio`；未启用 OOS 段（`test_ratio=0` → `metrics_oos` 为 null）时回退样本内 `metrics.sharpe_ratio`；两者皆非有限数（null / NaN / Infinity）才算「无数据」，不按 0 处理（R21 的入榜过滤与 R18 禁用判据共用此口径）
