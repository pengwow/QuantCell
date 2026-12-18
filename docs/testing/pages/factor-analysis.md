# 因子分析（/factor-analysis）

## 前置
- 环境与 token 注入见 `../README.md` 第一节
- 页面两个 Tab 由 URL 驱动：`?tab=library`（缺省）／`?tab=compare`；选中因子写在 `?factor=<name>`
- 因子库目录由后端内置 + 自建因子组成，**无需预置数据**即可渲染列表（空库时显示空态）
- 分析/对比依赖本地已采集 K 线（见 F6，标"按需"）
- 导航入口：左侧菜单「因子分析」，或直接访问 URL

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| F1 | 直接打开 `/factor-analysis` | 页头标题「因子分析」+ mono 副标「因子库 N 个 · 有效 x · 观察 y · 失效 z」（N/x/y/z 与 `catalog` 按状态聚合一致：LIVE=有效，DISCOVERED/INSPECTED/PAPER_TRADING=观察，RETIRED=失效）；页头右侧主色「新建因子」；工具栏有搜索框（占位「搜索因子名 / 名称」）、状态胶囊 chips「全部/有效/观察/失效」、下拉「全部分类」「全部来源」、「刷新」、「策略研究」、右侧计数「显示 x-y / 共 z」；主区为表格（**6 列**：「因子 / IC / ICIR / 覆盖率 / 状态 / 操作」，类别与来源/AI 徽章已并入「因子」列，不再单独占列）或空态
（搜索/筛选无结果时文案为「没有匹配的因子」，库为空时为「因子库为空，可新建因子或使用 LLM 挖掘」，两者不同） | L1 |
| F1a | 因子库表格「覆盖率」列（位于 ICIR 与「状态」之间） | 列头文本为「覆盖率」（en 为 `Coverage`），单元格右对齐 mono、形如 `98.2%`（一位小数，与右侧概览「覆盖率」同口径）；取首行因子名对照 `curl -s http://localhost:8000/api/v1/factor/catalog` 中该条 `last_metrics.coverage`，单元格文本 = `(coverage × 100).toFixed(1) + '%'`；`last_metrics` 缺失或 `coverage == null` 时显示 `—`（**不是 0.0%**） | L1 |
| F2 | 观察 F1 加载过程中的网络与 URL | `GET /api/v1/factor/catalog` 返回 200；目录加载后若选中了某因子，URL 变为 `?factor=<name>`（replace 写入，不新增历史）；切换/刷新后选中项保持（记住上次查看因子） | L1 |
| F3 | 点「因子对比」Tab | URL 变为 `/factor-analysis?tab=compare`（同时保留 `factor` 参数，参数顺序不限）；出现卡「分析参数」，字段「资产类型 / 交易所 / 合约类型（三元组独占一行，`MarketSelectionFields feature="research"` 的 row 变体）/ 因子 / 标的 / 周期 / 时间范围 / IC方法 / 分组数 / 滚动窗 / 前瞻(根) / 衰减滞后 / 单边成本(bp) / FDR校正」与按钮「开始对比」；下方空提示「选择 2-5 个因子后点击「开始对比」」；`GET /api/v1/factor/list-detail` 返回 200，`GET /api/v1/markets/catalog` 返回 200（周期下拉的 intervals 从这里取）；**不再调用 `GET /api/v1/factor/instruments`**（逐品种周期交集已废弃）；标的下拉发 `GET /api/v1/data-pools/collection/symbols` | L1 |
| F3a | 对比表单点开「标的」下拉 | 统一身份 `InstrumentSelect`（多选）：顶部为自选组（组色圆点 + 组名 + 「N 标的 · 自选组」，数据源 `/data-pools/collection/symbols`，按当前交易所/合约类型映射），下方平铺标的；**选中项 tag 与提交值都是完整 ID**（如 `BTCUSDT.BINANCE` / `BTCUSDT-PERP.OKX`），不再出现裸 `BTCUSDT`；改「交易所」或「合约类型」会清空已选标的（旧身份不能残留）；默认值为 `crypto / BINANCE / 现货`（`SYSTEM_CONFIG.exchange` + 现货），与改造前 Binance 现货口径一致 | L1 |
| F4 | 回「因子库」Tab，点任意一行 | 该行**就地展开轻摘要**（不再直接弹抽屉）：行首三角 ▸→▾（`.qc-cell-caret.is-open`，主色），行高亮 + `aria-selected=true`/`aria-expanded=true`；同一时刻只有一行展开（点另一行时上一行收起）；行内面板底部「查看详情」按钮或行操作列「眼睛」图标才打开右侧详情抽屉（宽约 68% 视口），标签行用胶囊 chip（内置/代码/合成/AI/无数据） | L1 |
| F4a | 观察行内展开面板内容（对齐 demo #view-factors） | 头部：「展示名 + 英文标识（mono）+ 类别 chip + 状态 chip + 右侧「最近快照 <yyyy-mm-dd hh:mm>」」；指标网格 6 格：「IC 均值 / ICIR / 覆盖率 / IC 胜率(即 IC>0 比例) / 换手率 / NW t-stat」，覆盖率与 IC 胜率为一位小数百分比，NW t 两位小数；底部「快照数 <n>」+「查看详情」按钮。字段来自 `catalog.last_metrics` / `snapshot_count` / `last_snapshot_at`，**不发起新请求**；目录没有 IC 时序序列，**行内没有 IC 柱状图**（时序在抽屉「分析」页签） | L1 |
| F4b | 展开一个 `last_metrics == null` 的因子（新加未分析的因子） | 6 个指标全部显示 `—`，面板正常渲染、无白屏、无 `NaN` / `undefined` / 控制台报错；「最近快照」显示 `—`。**卡死态回归项：不要修成隐藏面板或 0 值** | L1 |
| F4c | 展开状态下按 Esc；或改搜索词 / 切换状态 chip / 改分类或来源下拉 / 翻页 / 切换每页条数 | Esc 立即收起；搜索、筛选、翻页任一变化也会自动收起（面板不与行失联）；**初次进入页面不自动展开任何行**；键盘 Tab 聚焦行后 Enter / Space 切换展开 | L1 |
| F4d | 行内面板点「查看详情」；或点操作列「眼睛」/「删除」按钮 | 「查看详情」与「眼睛」都打开右侧抽屉（完整详情），行内面板不复刻抽屉内容；点「删除」只弹确认气泡，**不触发行展开/收起**（按钮 `stopPropagation`），当前展开态保持不变 | L1 |
| F4e | 系统设置把默认展示类型改为**卡片**后回本页，点第一张卡；再切回列表点同一因子行 | 卡片与列表是同一块详情面板（`ExpandableCardGrid` + 同一个 `renderExpanded`）：两种视图展开面板 `innerText`（空白归一后）逐字相同（同取一个因子，如 `high` 对比）；卡片面板插在**该卡所在视觉行之后**，`grid-column` 跨全宽（宽 = 网格宽），同行卡数不变（1440px 视口 lg=6 → 每行 4 张）；再点同卡收起；卡内「查看详情」只开抽屉（不切换展开）、删除按钮不切换展开；Esc 收起、Enter/Space 切换；搜索/状态 chip/分类/来源下拉/翻页/切条数自动收起；首次进入无面板 | L2 |
| F5 | 页头点「新建因子」（用 `zz_test_` 前缀）→ 名称填 `zz_test_momentum`，展示名 `zz_test 动量`，表达式填 `close / Ref(close, 5) - 1` → 先点「校验」再「保存」 | 弹窗标题「新建因子」，字段「因子名称（英文标识） / 展示名（可选） / 分类 / 描述（可选）」与模式切换「表达式 / Python 代码」；「校验」发出 `POST /api/v1/factor/validate` 200 并提示「校验通过」；「保存」发出 `POST /api/v1/factor/add` 200，提示「因子已保存」；弹窗关闭、目录刷新，列表出现该因子并被选中（右侧详情抽屉随之打开）。**必须用 `zz_test_` 前缀命名并在 F6 清理** | L2 |
| F6 | 清理：在列表对该 `zz_test_momentum` 行点删除（红色垃圾桶图标） | 确认气泡标题「删除因子」，正文「将删除该因子及其本地实现，因子档案同步清理：zz_test 动量（zz_test_momentum）」；确认后 `DELETE /api/v1/factor/delete/zz_test_momentum` 返回 200，提示「已删除因子」，行消失。**这一步就是 F5 的清理动作，不可跳过** | L2 |
| F7 | 对任意内置因子点删除按钮 | 按钮置灰不可点，悬浮提示「内置因子不可删除」；不发任何 DELETE 请求 | L2（只读校验） |
| F8 | 「分析」Tab 跑一次单因子分析（选内置因子 + 品种 + 周期） | 提交后出现进度卡（圆圈进度 + 阶段文案），`POST /api/v1/factor/analyze-async` 返回 job_id；完成后展示 IC 序列/分组收益/分位净值等结果区块。**按需**：需要本地已有该品种+周期的 K 线，且为后端重计算，耗时随窗口增长 | 按需（本地行情数据） |
| F8a | 缺数据引导：「分析」Tab 选一个本地**没有该周期**数据的标的（如只有 15m 的 BNBUSDT 选 1h），点「开始分析」 | 提交前先发 `GET /api/v1/backtest/precheck-data?instrument_ids=…&intervals=…&asset_class=crypto&venue=OKX`（完整 ID 分支必须带 asset_class；venue 可选——给了就要求整批同 Venue，不给则按**每个 ID 自己的** Venue + spot/future 逐个查盘，所以同一 raw 在 BINANCE/OKX 两份文件不会互相覆盖；A 股预检仍必须带 venue）；有缺失时不启动分析，弹窗标题「缺少分析所需行情数据」，正文「发现 N 个品种缺少本地 K 线数据，需下载后才能分析」+ 橙色 Tag（ID 分支显示 `BNBUSDT.OKX · 1h`，老 raw 响应才显示 `BNBUSDT · 1h`）；未填时间范围时另有小字「未设置时间范围时默认下载最近 1 年」。点「立即下载并继续」→ `POST /api/v1/data/download`（`instrument_ids` = 预检直接回传的缺失 ID；老响应没有该字段时才回退到「本次所选 ID ∩ 缺失 raw」，**Venue 不被改写**、`interval`=[当前周期]、`data_type=kline`、`mode=inc`；不再对 raw 请求猜 Venue 或退回显式 `SYMBOL.BINANCE` 映射——后端未回传 ID 且请求不是完整 ID 时，点下载只显示「数据下载失败：无法确定要下载的品种，请关闭后重新选择标的」，不发下载请求。不再发已废弃的 `symbols`/`candle_type`/`exchange`——那三个字段会被 422 拒收），弹窗内出现进度条 + 逐品种行（`BNBUSDT · 1h` / 百分比 / 完成后「已完成」），每 2 秒 `GET /api/v1/data/task/{task_id}`；任务 `completed` 后弹窗自动关闭、提示「数据下载完成，正在继续分析…」并**直接开始分析**（不再重复预检，无死循环）。「因子对比」Tab 的「开始对比」同流程 | 按需（需外网下载数据） |
| F8b | 缺数据弹窗的异常分支 | 点「取消」或关闭弹窗（下载中）：只停止前端轮询，提示「已停止刷新下载进度，下载任务在后台继续，可稍后在数据管理页查看」，弹窗关闭、不开始分析；下载任务 `failed` → 弹窗内红字「数据下载失败：…」，主按钮变「重试下载」；10 分钟无终态 → 「下载超时（10 分钟）…」；两种失败态都不自动续跑。弹窗底部始终有「可前往 **数据管理** 页下载或查看进度」，点击跳到 `/data-management` | L1（可手动断网/停后端复现） |
| F8c | 兜底：预检漏网导致分析任务仍以缺数据失败 | 任务 `failed` 文案命中「未找到 `<symbol>` `<interval>` 的Parquet文件」时，**不弹原始长报错**，而是重新预检并按当前表单参数打开同一个缺数据弹窗（预检也失败时用报错里解析出的品种·周期）；其它失败文案照旧 `message.error` 顶栏提示 | L1 |

| F9 | 代码编辑器 chrome（§6.16）：抽屉「代码」Tab 选**代码类**因子（如 `rs_17_21`，表达式类因子 `volume * close` 只是纯文本块、无 Monaco），再看新建弹窗的「Python 代码」模式 | 代码区容器 `rgb(30,30,30)`、圆角 10px、1px 边框；`.view-lines` 为 `12.5px / 19px` mono；底部状态条 `rgb(0,122,204)`、10.5px、`Ln x, Col y` 随光标变化；亮色主题下代码区仍是 `rgb(30,30,30)`；注释 `rgb(106,153,85)` 斜体、字符串 `rgb(206,145,120)`、关键字 `rgb(197,134,192)`、括号为 `rgb(212,212,212)`（不出现金/紫成对括号）。**回归哨：本页样式收口不得动 Monaco 主题** | L1 |
| F10 | 2026-12 因子库扩容回归：工具栏「分类」下拉展开逐项核对 | 下拉含 8 类：量价类 price / 动量类 momentum / 波动类 volatility / 量价交互 volume_price / 技术类 technical / 基本面 fundamental / **情绪 sentiment / 宏观 macro / 另类数据 alternative**（后三类为本批次新增，中文词条 `factor_lib_cat_sentiment`=情绪、`factor_lib_cat_macro`=宏观、`factor_lib_cat_alternative`=另类数据，en 为 Sentiment/Macro/Alternative）；逐一筛选各新类别：情绪类出 `funding_premium`+`margin_balance`、宏观类出 `market_breadth`、另类数据出 `social_buzz`，均带「内置」徽章、删除按钮置灰 | L1 |
| F11 | 搜索本批 22 个可用新因子（抽 4 个代表：`hv_20`、`atr_ratio_14`、`pv_corr_20`、`rsi_6`） | 均可命中、展示名为中文（如「历史波动率(20)」「ATR相对值(14)」）；展开行内面板 6 指标为 `—`（新因子无快照，不得显示 NaN/白屏，对齐 F4b）；`curl -s http://localhost:8000/api/v1/factor/catalog` 中 `kind=builtin`、`category` 与下表一致 | L1 |
| F12 | 占位因子报错分支：目录搜 `funding_premium`（情绪类，supported=False）→「分析」Tab 选它提交分析 | 提交后任务以可读错误终态：文案含「依赖行情外数据源（财务/情绪/宏观/另类），当前数据源不支持」，**不是** 500/堆栈/空白；因子对比 Tab 提交含占位因子同理。这是预期兜底行为，不是缺陷 | L1（只读校验） |

## 历史雷区
- **缺数据守卫把 raw 当完整 ID 反解（2026-12-18，已修）**：研究新建此前仍把 raw 传给 `ensureData`，而 `startDownload` 在判断 `every(isInstrumentId)` 前就无条件 `instrumentIdToRawSymbol(id)`，点击下载抛 `INVALID_INSTRUMENT_ID` 并被 catch 拼进「数据下载失败：…」。现研究新建与因子页共用完整 `instrument_ids` + `market`；守卫抽出 `resolveMissingInstrumentIds`，先校验完整 ID 再按缺失 raw 反查，raw/混合列表不反查、不猜 Venue，无法映射时给可读错误；回测预检弹窗也去掉 `?? item.symbol` 兜底。`useFactorDataGuard.test.tsx` 覆盖完整 ID 下载载荷（OKX 身份保留）与历史 raw 不崩，改守卫/研究提交字段都要跑。
- **占位因子 supported=False 是有意的兜底（2026-12 增补批次）**：pe/pb/roe/roa/profit_growth（基本面）与 funding_premium/margin_balance（情绪）、market_breadth（宏观）、social_buzz（另类）共 9 个，`FACTOR_META` 与 `UNSUPPORTED_FACTORS` 两处一一对应（有测试守卫）。analyze/calculate 命中时抛 `FactorError`，文案是「依赖行情外数据源（财务/情绪/宏观/另类），当前数据源不支持」——看到这个报错**不要当 bug 修成静默空值**，也不要把它们从目录隐藏（目录展示是正常的，只是分析不可用）。
- **内置因子数量是动态的**：目录副标「因子库 N 个」随 `FACTOR_META` 演进（现为 57 = 48 可用 + 9 占位），`test_catalog_service.py` 与 `test_factor_engine.py` 均用 len 动态断言；后续再增因子不用改前端，但 docs/testing 的断言若写死数字要同步。
- **卡片视图曾经整卡不可点、详情只能走按钮（已修）**：卡片现在是「选中 + 就地展开」与列表行同语义，面板由 `ExpandableCardGrid` 插到被点卡片所在视觉行之后。注意 `ExpandableCardGrid` 里那个「找视觉行末尾」的循环曾**反向扫描时覆写了 `last`**，导致面板被插到行首之前（点第 2 张卡却展开在第 1 张后面）。现在只向后扫到行尾；改这段必须回归「点非首卡（如第 4 张）面板仍落在本行末尾」。
- **详情只有右侧大抽屉、列表下方无提示，用户不知道能点开（已修）**：旧版列表点行 = 直接弹 68% 大抽屉，行本身没有轻摘要，快照数/最近快照还各占一列（10 列挤到 984px）。现改为 demo #view-factors 范式：6 列 + 行内展开轻摘要（三角自绘在因子列、单键互斥、Esc/搜索/筛选/翻页自动收起），完整详情仍走「查看详情」→ 抽屉。**别把行内面板做成第二个抽屉**，也别把「操作」列的删除/眼睛按钮做成会触发展开。
- **行内展开不做 IC 柱状图**：demo 的展开面板有「近 24 日 RankIC 时序」柱状图，但目录接口 `last_metrics` 只有标量、没有 IC 序列（时序要打快照接口）。**故意不画、也不为了凑图去加请求**；时序只在抽屉「分析」页签出现。同理 demo 的「半衰期 / 入库日期 / 贡献组合权重」在目录接口里没有字段，行内不写。
- **因子快照曾落临时目录（已根治）**：`data/factor/snapshots` 与 `.trash` 归档桌面端此前写进 PyInstaller 临时解压目录，升级/重启即丢。现已统一落 `QUANTCELL_DATA_DIR`
- **目录是一次性全量请求**：`GET /api/v1/factor/catalog` 返回**全部**因子（含 `last_metrics`），搜索/分类/来源筛选与分页都在前端对全量数组做。因子库很大时列表首屏慢、翻页无额外请求——看到"翻页没有网络请求"不是 bug。
- **异步任务双通道**：分析/对比走 `analyze-async` / `compare-async` 拿 `job_id`，进度优先由 WebSocket 主题 `factor:job` 推送，WS 未证明存活时降级轮询（1s→2s→5s 退避），**10 分钟无终态判超时**（提示"任务超时（10 分钟无结果），请重试"）。进度卡长时间不动先看 WS 是否连上，再看 `/api/v1/factor/jobs/{id}` 是否在刷。
- **内置因子不可删**：删除按钮只对自建因子可用，置灰 + "内置因子不可删除"；后端同样有保护，别把置灰当缺陷。
- **选中项来自三处决策**：`?factor=`（命中才生效）> `localStorage['factor.lastViewed']` > 目录第一条。刷新后"选中跑偏"通常是上次查看的因子被删或 URL 参数不合法。
- **状态只有一组演示口径（有效/观察/失效）**：接口给的是 5 态生命周期，页头副标与筛选 chips 共用同一映射：LIVE=有效、DISCOVERED/INSPECTED/PAPER_TRADING=观察、RETIRED=失效（映射写在 `FactorAnalysis.tsx` 的 `statusGroupOf` 与 `FactorLibraryPane.tsx` 的 `inGroup`，改口径两处要同步）。demo 副标的「样本 1h 全品种 · RankIC（日频）」接口没有返回，**不写**。
- **新建因子入口在页头右侧**（demo page-actions），不在工具栏；弹窗本体仍在 `FactorLibraryPane`，页头只持有开/关状态。
- **列表删除已从 modal.confirm 换成 Popconfirm 气泡**（与回测中心同款，避免键盘 Delete 直删的老雷区复发），确认文案保持「删除因子 / 将删除该因子及其本地实现…」不变。
- **因子页标的已迁到 `instrument_id`**（2026-12-08，阶段 4）：`FactorCompare` / `FactorAnalyzePanel` 的标的字段改为市场三元组 + `InstrumentSelect`，提交值与 URL `?syms=` 预填都走完整 `SYMBOL.VENUE`；后端 `load_raw_ohlcv` 按 ID 解析 Venue 与 spot/future 后按分区读盘。三处不要再退回去：① 周期下拉取市场目录的 `intervals`（`/factor/instruments` 的逐品种交集已不再驱动 UI，缺数据交给守卫）；② 缺数据预检走 `instrument_ids` 并带 `asset_class+venue`，否则后端 400；③ 下载用「本次所选 ID ∩ 缺失 raw」反查，别把 ID 拍平成 raw 再用 Binance 默认值拼回去（OKX 标的会被指到 Binance 行情）。
- **工具栏状态筛选是 `.qc-ichip`（26px 胶囊）**，表格内状态是 `.qc-chip`（10px 徽章），是两个原语，不许混用（spec §6.6/§6.2）。
- **抽屉无标题栏**：详情抽屉不带 title，靠内容里的展示名/英文标识识别；自动化断言请取 `body.innerText` 而不是找 `.ant-drawer-title`。
- **（2026-12-15）沙箱内存防线两处已修，别按老数字改回去**：① 子进程峰值内存改用 Linux 的 `/proc/self/status:VmHWM`（`ru_maxrss` 会跨 exec 继承父进程峰值——父 pytest 吃到 1.1GB 时，任何合法因子都被判「峰值 1126MB 超限」）；② 限额 `SandboxLimits.memory_mb` 由 400 上调到 512（Linux + Python 3.15 下 400MB 连 `import pandas` 都 MemoryError）。480MB 内存炸弹仍被拦（Linux 走 RLIMIT_AS，macOS 走峰值 RSS 兜底）。
- **（2026-12-15）缺 `quote_volume` 的 parquet 不再 KeyError**：老采集 / 股票 / 期货数据没有该列，`factor.engine._column_env` 与 `factor.sandbox.with_derived_columns` 已统一按 `volume*close` 合成（vwap 退化为 close）。分析报错「KeyError: quote_volume」属回归，按这两处排查。
- **（2026-12-15）CLI `factor list/get` 会先同步内置因子**：档案表读取方只认 DB 行，全新库（从未调过档案接口）此前列不出任何内置因子。现 `list` / `get` 入口幂等 `sync_builtins`，与 `catalog` 命令同口径。
- **图标按钮无文本**：列表操作列是纯图标（查看详情/删除），只能用 Tooltip 文案或 `aria-label` 定位，文本扫描会漏。
- **`FactorFormModal` 曾漏登记 4 个词条**（`factor_lib_form_label` / `_label_hint` / `_label_ph` / `factor_ai_polish`）：i18next 缺键时返回 key 本身（truthy），代码里的 `t('k') || '中文兜底'` 兜不住，弹窗直接显示 `factor_lib_form_label`。已在 zh/en 两侧补键；**以后再写 `|| '中文'` 兜底必须先确认词条存在**，否则等于没兜。
