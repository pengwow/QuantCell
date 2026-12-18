# 模型中心（/model-hub，含 ?tab=train|ensemble|history）

## 前置
- 环境与 token 注入见 `../README.md` 第一节
- 数据依赖：模型总表以「文件 = 唯一事实」扫描数据目录下 `models/*.zip`，**空目录也合法**（走空态分支）。
  - 有数据分支种子：`$DATA_DIR/models/` 下存在 `*.zip`；若同名 `<zip>.meta.json` 存在，sidecar 启动时会把它自动注册进注册表（幂等：注册表非空即跳过），并挑一个 `enforce_oos_gate=False` 晋升为 production
  - 集成页签依赖「此前创建过集成」；RL 回测历史页签依赖「此前跑过 RL 回测」，两者为空均属正常
- 展示形态跟随系统设置「默认展示类型」（`configStore.defaultViewType`，**缺省为卡片**）：断言不要只认表格
- 训练（M9）烧算力/耗时，默认只到「请求发出」为止，**L1 不断言训练完成**
- 旧地址 `/rl-training`、`/model-registry`、`/ensemble` 是 SPA 内 replace 重定向，分别落到本页 train / 总表 / ensemble 页签，不单列文档

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| M1 | 直接打开 `/model-hub` | 标题「模型中心」与三个页签「模型总表 / 训练工作台 / 模型集成」可见（RL 回测历史已并入回测中心，不再单列页签）（下划线式页签）；页头副标为 mono 口径行，只含接口可算统计：`共 N 条 · production x · staging y`，且仅当计数 > 0 时追加 `shadow / archived / 未注册 / 文件缺失` 段（数据全部来自 `GET /api/v1/models/unified` 全量口径，筛选不改变它）；unified 返回 **200**；URL 保持 `/model-hub`（不回 `/login`） | L1 |
| M2 | 观察模型总表数据区与工具栏 | 工具栏：搜索框（32px 高/8px 圆角，占位「搜索文件名 / 模型 ID」）+ 状态胶囊 chips（26px 高、圆角 13px，选中主色 tint）「全部/production/staging/shadow/archived/未注册/文件缺失」+ 算法下拉（占位「算法」）+ 右侧 11px mono 计数「显示 x-y / 共 z」+ 刷新钮。有 zip 时渲染卡片（每卡含 Sharpe / 创建时间 / 大小 行，状态为 chip）**或** 表格（10.5px 表头「模型名称 / 状态 / Sharpe / 创建时间 / 大小 / 操作」，模型名 mono 截断带 Tooltip、Sharpe/大小右对齐 mono、时间 `MM-DD HH:mm`、状态 chip：production 绿 / staging 琥珀 / shadow 蓝 / 归档·未注册中性、操作列为 24px 图标钮）；无 zip 时渲染「暂无模型」+ 图标块空态（`.qc-empty`，非 antd 灰图）。两分支都算过 | L1 |
| M2a | 依次点状态 chips「production / 未注册 / …」 | 过滤即时生效（**不发新请求**，纯前端过滤）、计数联动且页码归 1；点「全部」恢复全量 | L2 |
| M2c | 切到卡片视图，观察各卡片 Sharpe 行（含正/负/0/无值四种样本） | Sharpe 染色与表格列同规则（同一阈值函数）：> 0 用 `.qc-cell-up`（`var(--qc-success)`）、< 0 用 `.qc-cell-down`（`var(--qc-error)`）、= 0 与无值不染色（继承卡片次要文本色）；亮/暗主题切换后颜色随 token 变，无写死色值 | L1 |
| M2b | 单击某数据行（卡片视图则点卡片） | 行打选中样式（primary 5% tint + 左侧 3px 主色条，hover 后仍保持）；工具栏出现「回测选中模型」主色钮；点同行取消、点别行切换。未注册/文件缺失行点击不选中（预期行为，见雷区） | L2 |
| M3 | 依次点击三个页签 | 训练工作台 → URL 变 `/model-hub?tab=train` 且出现配置卡标题「强化学习训练配置」；模型集成 → `?tab=ensemble` 且出现「创建集成」「集成列表」两卡；点回模型总表 → URL 无 `?tab` | L2 |
| M3a | 直接打开旧书签 `/model-hub?tab=history` | 不发生页签选中，直接 replace 重定向到 `/backtest`（回测中心），`GET /api/v1/backtest/list` 不带 `source` 参数；模型中心页签只剩三个 | L2 |
| M4 | 直接打开 `/rl-training`、`/model-registry`、`/ensemble` | 分别落到 `/model-hub?tab=train`、`/model-hub`、`/model-hub?tab=ensemble`，且对应页签为选中态 | L2 |
| M5 | 在模型总表搜索框输入一个不存在的关键字 | 数据区立即变「暂无数据」+ 说明文案的图标块空态（`.qc-empty`，非 antd 灰图），计数变「显示 0-0 / 共 0」；network **不出现**新的 `/api/v1/models/unified`（纯前端过滤）。清空关键字后数据恢复 | L2 |
| M6 | 点某行「详情」（表格内为图标按钮，用 tooltip「详情」定位） | 抽屉标题含该文件名；`GET /api/v1/models/{model_id}/detail` 返回 200。「未注册」/「文件缺失」行不发该请求（抽屉内容为空），属正常 | L2 |
| M7 | 训练工作台：清空「训练步数」后点「开始训练」 | **不发出** `POST /api/v1/rl/train`；表单出现必填校验红字（形如 `'训练步数'是必选字段`）；「Walk-Forward 验证」「超参数优化 (HPO)」两个开关为禁用态（点不动） | L2 |
| M8 | 训练工作台：保持默认（PPO / 加密·BINANCE·现货 / BTCUSDT.BINANCE / 1h / 10000 步 / 奖励 pnl），点「开始训练」 | 发出 `POST /api/v1/rl/train/async` 返回 202 + `task_id`；按钮文案变「训练中...」并出现进度卡；随后 Network 每 ~2s 出现 `GET /api/v1/rl/train/{task_id}` 轮询快照。点「取消」发出 `POST /api/v1/rl/train/{task_id}/cancel`，后在阶段边缘（秒级）转为「已取消」提示并停止轮询；**不落模型文件**（模型总表刷新不出现新 zip） | L2（按需：烧算力/时长，默认跳过） |
| M9 | 模型集成页签：点「选择模型」 | 弹窗「选择模型」渲染候选模型表（列「模型名称 / 算法 / 大小」），**文件缺失条目不出现**；搜索框占位「搜索模型名称」 | L2 |
| M10 | 选中 ≥1 个模型后点「创建集成（N）」 | `POST /api/v1/ensemble/create` 返回 200，提示「集成 xxx 创建成功」，集成列表刷新出该行；若额外提示「跳过 N 个模型」仍是合法结果（成员加载失败不算失败） | L2（按需：写操作） |
| M11 | 集成行点冒烟预测图标（图标无文本，用 tooltip「零观测冒烟预测」定位） | `POST /api/v1/ensemble/{id}/predict` 返回 200，弹窗「冒烟预测 — {id}」显示聚合动作 BUY/HOLD 与成员 ratio 表 | L2（按需：外部依赖可加载的模型文件） |
| M12 | RL 回测历史页签 | `GET /api/v1/backtest/list?source=rl&page=1&…` 返回 200（page_size 走全站档位，12 的倍数）；工具栏为搜索框 + 状态 chips（与回测中心同款）；无记录时表格空态为图标块 + 文案「完成一次 RL 回测后，历史记录将在此展示。」；表格行时间为 `MM-DD HH:mm` mono、状态同回测中心三色 chip；列头「收益率 / 最大回撤 / 创建时间」可点击触发服务端排序 | L2 |
| M13 | 在 RL 回测历史点某行「查看」 | 跳转 `/backtest/detail/{id}` | L2 |
| M14 | 卡/弹窗 chrome 全覆盖抽查 | 总表空态卡/模型卡、训练配置卡、集成「创建集成」与「集成列表」卡头部呈现 qc 卡头（13px/650 标题、无底色分隔线）；注册模型 / RL 回测 / 集成的挑选模型、冒烟预测、集成回测弹窗均为 §6.11 qc-modal chrome（14px 圆角 + 1px 边 + 虚线分隔页脚），DOM 上带 `qc-modal` 类；详见抽屉走全局抽屉样式 | L1 |
| M15 | 训练进度 / 结果区形制（打开训练页签观察静态渲染即可，不必真跑训练） | 训练中进度卡：Progress 条（percent = 快照 `progress`×100）+ 三槽 KPI（当前阶段 / 已耗时 / 任务状态，快照 `stage/elapsed_ms/status` 驱动，未到达前阶段显示「排队中」）+ mono 弱色 `message` 行（缺省不渲染）；done 后结果卡 Sharpe 正绿负红、最大回撤恒红、状态语义 chip（completed→ok 值大写） | L1 |
| M16 | 打开 `/model-hub`，模型总表加载完成后读页头副标 | 在角色计数之后出现双闸状态段：`auto_retrain_enabled`/`auto_promote_enabled` 同为 true →「双闸开启」、同为 false →「双闸关闭」、一开一关 →「双闸：重训开 · 晋升关」（对称文案同理），取值来自 `GET /api/v1/rl/lifecycle/state`；接口失败或字段缺失时该段**不渲染**（不得兜底成「双闸关闭」） | L2 |
| M17 | 点页头「重训台账」 | 打开只读 Modal，三段「重训候选 / 待审晋升 / 晋升记录」，字段 family / model_id / reason / evidence / status / created_at 均取自同一 `GET /api/v1/rl/lifecycle/state`；空段显示「暂无记录」；加载失败显示错误提示且**不渲染空表**（不出现零行表头）；弹窗内无任何审批/写操作按钮 | L2 |
| M18 | 点页头 primary「新建训练」 | 切到训练工作台页签（URL 变 `/model-hub?tab=train`），训练配置表单就绪；发起后为 async 任务形态（202 + task_id + 轮询快照，见 M8），**不再**是同步直跑 | L1 |
| M19 | 表格视图点某数据行（避开操作列图标） | 该行下方就地展开轻摘要面板（`.qc-exp-panel`：模型 ID / 文件名 / 算法 / 版本 / 状态 / OOS Sharpe / 创建时间 / 大小 / 路径；缺字段的格子整格省略，指标缺失显示 `—` 而非 0）；行首三角由 ▸ 转 ▾ 且升为主色；同一行再点收起。页面初次加载时**不**自动展开任何行 | L1 |
| M20 | 集成列表点某集成的「回测」 | 弹窗市场区为共享 `MarketSelectionFields`（资产类别 / 交易所 / 交易品种）与单选 `InstrumentSelect`，只列 `ensemble` feature 的 ready 组合；股票/期货不可选并显示 reason；切换市场会清空已选 `instrument_id`；提交只发 `instrument_id + candle_type + interval + initial_capital`，`candle_type` 由交易品种映射（swap→`future`） | L1 |
| M20 | 展开一行后再点另一行；再改筛选/翻页 | 一次只保留一行展开（前一行收起、三角回 ▸，互斥）；任意状态 chip / 算法下拉 / 搜索词 / 页码 / 每页条数变化后展开自动收起 | L2 |
| M21 | 在展开面板内点「打开完整详情」 | 右侧 Drawer 打开（与操作列「详情」图标钮同一逻辑）：已注册行标题含文件名且 `GET /api/v1/models/{id}/detail` 200；未注册/文件缺失行不发 detail 请求，也展示同一份「基本信息」摘要（模型 ID（有则）/ 文件名 / 算法 / 版本 / 状态 / OOS Sharpe / 创建时间 / 大小 / 路径）；**Drawer 是外层展开面板的超集**：已注册行「基本信息」必须含外层全部 9 个字段且同值（状态同口径、OOS Sharpe 同 `toFixed(2)`、创建时间到秒、路径不截断），再补「Walk-Forward(OOS 汇总) / 评估指标（`detail.metrics` 为空则整段不渲染）/ 观测与特征规格 / 训练元数据（symbol / interval / candle_type / data_type / reward_type / reward_terms / transaction_cost / total_timesteps / elapsed_seconds / obs_mode / obs_window / obs_features，来自 `detail.metadata`）/ 特征表 / 文件（artifact_size_bytes / artifact_hash / storage_uri）」 | L2 |
| M22 | 键盘：行获焦点后按 Enter / Space，再按 Esc | Enter/Space 切换该行展开态（仍单行互斥），Esc 收起当前展开行；点操作列图标按钮（详情/晋升/删除）不会误触发行展开 | L2 |
| M23 | 系统设置把默认展示类型改为**卡片**后回「模型总表」，点第一张卡；再切回列表点同一模型的表格行 | 卡片与列表是同一块详情面板（`ExpandableCardGrid` + 同一个 `renderExpanded`）：两种视图面板 `innerText`（空白归一后）逐字相同；卡片面板插在**该卡所在视觉行之后**、宽 = 网格宽（跨全宽），同行卡数不变（1440px 视口 lg=6 → 每行 4 张）；被点卡带 `qc-card-selected`；再点同卡收起；卡内删除/操作按钮不触发展开；筛选/翻页/切条数/Esc 收起；初次进入无面板 | L2 |
| M24 | 训练工作台「新建训练」表单的标的区 | 分两段：上面市场三元组（资产类型 / 交易所 / 合约类型，`MarketSelectionFields feature="research"` 的 row 变体，只加密 × BINANCE/OKX × 现货/永续可选），下面「标的」为统一身份 `InstrumentSelect`（值为完整 `SYMBOL.VENUE`，如 `BTCUSDT-PERP.BINANCE`）；默认 `crypto / BINANCE / 现货 / BTCUSDT.BINANCE`（沿用改造前的 BTCUSDT 默认，用户可改）；改交易所或合约类型会清空已选标的；选中值提交到 `POST /rl/train/async` 的 **`instrument_id`**（Network 请求体核对：**没有** `symbol`/`candle_type`，这两个字段现在会被 `extra=forbid` 打成 422，后端按 ID 派生 raw 与 spot/future） | L2 |
| M25 | 模型总表选中一行 → 「回测选中模型」弹窗的标的区 | 与训练表单同款：市场三元组 + `InstrumentSelect`（完整 ID，默认 `BTCUSDT.BINANCE`），改市场即清空标的；提交 `POST /api/v1/rl/backtest` 的 `instrument_id`（完整 ID）+ `candle_type`（由合约类别派生：swap→future）；旧 `symbol` 请求 422；任务文件与结果键用完整 ID，行情加载仍走 raw symbol；换模型重开弹窗下拉仍可正常取数（模块级缓存不串模型） | L2 |
| M26 | 「模型集成」页签：新建组合 → 选中组合点「回测」 | 新建组合只提交 `model_paths`（`POST /api/v1/ensemble`），**不含标的口径**（该页已无 raw `symbol` 手输入口）；组合回测弹窗走市场三元组（`feature="ensemble"`，加密 × BINANCE/OKX × 现货/永续）+ `InstrumentSelect`，提交 `POST /api/v1/ensemble/{id}/backtest` 的 `instrument_id`（完整 ID）与 `candle_type`（由合约类别派生，swap→future，后端校验与 `-PERP` 一致），改市场即清空已选标的 | L2 |
| M27 | 点某行「下载」图标钮 | 发出 `GET /api/v1/models/{model_id}/download`，请求头带 `Authorization`（axios 发起，非浏览器直跳），响应 200 + zip blob，浏览器触发保存 `{model_id}.zip`；接口报错时弹 toast「下载失败：…」（不出现 `[object Object]`） | L2 |

## 历史雷区
- **RL 训练/回测的标的身份已迁到 `instrument_id`**（2026-12-08，阶段 5）：`POST /rl/train`、`/rl/train/async`、`/rl/walk-forward`、`/rl/backtest` 都只收完整 ID，`symbol`/`candle_type` 由后端按 `-PERP` 后缀派生（请求里出现旧字段直接 422）。训练时身份写进模型旁车 meta（`instrument_id` + 派生 `symbol`/`interval`/`candle_type`），`deploy-spec` 缺省就用 meta 里的身份——**旧模型 meta 没有该键时留空由前端补，不要为兼容去猜 BINANCE**。agent 工具 `submit_rl_train` 的入参也同步改成 `instrument_id`。
- **卡片曾只「选中」不「展开」**：卡片整卡点击只置 `selectedKey`（视觉仅描边），详情只能去列表态或点详情图标——与 demo/其余 6 页「点卡就地展开」不一致。现已改为点卡 = 选中 + 切换 `expandedKey`，面板走 `ExpandableCardGrid` 落位到本视觉行之后。**改动这里要回归**：点非首卡时面板仍落在本行末尾（别用「插在被点卡正后方」的写法，否则同行卡会被挤走）。
- **训练进度源已修复（2026-12-04）**：曾只走同步 `POST /rl/train`（无进度推送，进度条恒 0）。现走 async 任务快照轮询（M8/M15），进度/阶段/耗时均为真实口径。回归点：done 终态快照带 `result`（model_id + metrics），结果卡不展示假 0
- **「取消」已修复（2026-12-04）**：曾只 abort 浏览器侧 fetch、后端训练线程继续跑并落模型。现调 `POST /rl/train/{task_id}/cancel`（后端 cancel_event + 阶段边界协作检查，终态 cancelled/error 均不落模型文件）。回归点：取消后模型总表**不得**出现新 zip
- **训练请求不再依赖长连接（2026-12-04）**：曾必须手写 fetch 防 axios 30s 超时掐断同步训练；现训练在后台任务执行，前端只有短轮询快照请求，axios 默认超时无害。若未来引入流式接口再考虑超时豁免
- **视图形态取决于系统设置**：默认 `card`，只按表格选择器断言会误判"列表没渲染"。先读系统设置「默认展示类型」，或同时接受卡片/表格两分支
- **删除不可逆**：删除按钮打的是 `DELETE /api/v1/rl/models/{stem}`，删的是真实 zip；确认弹窗已写明「文件删除后不可恢复；已注册条目将变为『文件缺失』」。自动化**不要**在真实数据目录跑
- **（2026-12-05）下载已改走 axios blob，不再浏览器直跳**：全局认证中间件上线后 `window.location.href` 无法带 Authorization 头会被 401 拦截。现改为 axios `responseType: 'blob'` 请求后由前端创建 `<a download>` 触发保存——**整个 zip 先进内存**，超大模型注意占用；文件名取 `model_id` + `.zip` 与后端 FileResponse 对齐。自动化链路里别点（大文件）
- **`/models/unified` 503**：模型注册表子模块缺失时后端抛 `registry not available`，会被包成 503 + 前端 toast「加载模型总表失败：…」。若出现，先查打包是否漏了注册表子模块，不是前端问题
- **旧路由是 replace 重定向**：从 `/ensemble` 进入后浏览器后退回不到 `/ensemble`（历史被替换），断言用 pathname 而非后退行为
- **未注册/文件缺失行点了没反应是预期**：行选中以 `size_mb == null` 判禁（无文件不可回测），这类行不出现「回测选中模型」，详情入口只能走操作列「详情」图标钮
- **详情只在 Drawer，列表行看不出可点 → 行内轻摘要 + 明确入口**：模型总表原先只有「操作列详情图标」一个入口，行点击仅打选中样式，用户看不出行能点。现改为行点击就地展开 `.qc-exp-panel` 轻摘要（只读 `UnifiedModelRow` 已有字段：模型 ID/文件名/算法/版本/状态/OOS Sharpe/创建时间/大小/路径；缺字段整格省略），面板右下「打开完整详情」再开原 Drawer。**Drawer 才是完整详情（walk-forward/指标/特征规格/文件），摘要不重复拉 `detail` 数据**；改这块时别把两者合并成一处
- **展开是单行互斥、且会随筛选/翻页自动收起**：`expandedRowKeys` 只存一个键（多展开时取最后一个）；状态 chip / 算法下拉 / 搜索 / 页码 / 每页条数变化即清空。初次加载不展开任何行——自动化断言不要假设首行默认展开
- **删除确认是操作列 Popconfirm（原为 modal.confirm）**：表格内点删除图标钮 → 就地弹出气泡确认（文案仍是「文件删除后不可恢复……」）；卡片右上角删除同样走 Popconfirm。M 系列按鼠标路径验证即可，真实数据目录不要真删
- **页头副标统计只在总表页签加载后出现**：统计由 UnifiedModelTable 加载 `/models/unified` 后上报给页头，直开 `?tab=train` 等页签时副标为空属预期；带筛选操作不改变副标（全量口径）
- **训练进度 KPI 空槽显示 0**：RLTrainingProgress 在 progress 为空时四槽 KPI（含 Episode 奖励 0.00）常驻渲染——原实现奖励槽在 undefined 时整块隐藏，形制统一为 §6.4 常驻 KPI 卡后不再隐藏。别据此判「奖励异常归零」；真实进度仍以上报报文为准
- **集成「挑选模型」的已选标签仍是可关闭 antd Tag**（默认灰、无彩色）：`qc-chip` 语法没有关闭槽位原语，本轮按「缺原语只报告」保留现状；感兴趣的切入点：给 global.css 增加 `.qc-chip` 关闭按钮变体后替换
- **RLTrainingResult 状态值是后端大写原码**：chip 文案直接渲染 `COMPLETED` / `FAILED`（无 i18n 映射），与状态列 chip 口径一致，别当乱码
- **该页文案硬编码中文**（2026-11-23）：页签 label、页头钮（含「重训台账」「新建训练」）与 M16-M18 的双闸/台账文案均为写死中文，本轮未接 i18n，与页面既有现状一致；英文界面下出现中文**不是缺陷**，不要当 i18n 漏翻追
- **双闸关闭是默认部署态**：`/rl/lifecycle/state` 正常返回 false/false 时副标显示「双闸关闭」是正确断言（M16）；只有请求失败或字段缺失才应整段缺席，反之「接口错误却显示双闸关闭」才是 bug（默认兜底造假）
- **「打开完整详情」曾比外层摘要还少字段（2026-12-18）**：Drawer 旧版只展示 `detail.name/version/stage/algorithm` + metrics/walk_forward/spec/features/artifact，外层展开面板里的 文件名 / OOS Sharpe / 创建时间 / 大小 / 路径 都没有（「名称」还叫法不同），未注册分支更只有 文件名/大小/创建时间/路径/算法（连 OOS Sharpe 都没有）。现 `ModelDetailDrawer` 用同一份 `summaryItems`（模型 ID/文件名/算法/版本/状态/OOS Sharpe/创建时间/大小/路径，与 `UnifiedModelTable.renderExpanded` 同字段同值）作为已注册与未注册两个分支的「基本信息」，并新增「训练元数据」段（`detail.metadata` 白名单 13 键；`features` / `observation_stats` 不整包 dump），空 `detail.metrics` 不再渲染空表头；`mdd_sec_file_info` 文案键已无引用。回归：外层 `2802.11` 必须在抽屉里也能看到；未注册带 oos 的行（如 `rl_model_ppo_1797299800.zip`）不发 detail 也显示同样的 OOS Sharpe。
