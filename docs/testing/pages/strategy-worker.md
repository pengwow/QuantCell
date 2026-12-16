# 策略任务（/strategy-worker、/strategy-worker/:workerId）

## 前置
- 环境与 token 注入见 `../README.md` 第一节
- `/strategy-worker`（列表）无数据依赖：**空列表是合法状态**，表内/卡片区显示「暂无Worker」
- `/strategy-worker/:workerId`（详情）需要列表里至少有 1 个 worker；一个都没有时 W2 记为「跳过（无 worker）」，不算失败
- 造数据（仅 L2 的行级操作需要）：策略库需先有策略（见 `strategy-editor.md`）→ 在 `/strategy-worker` 点「创建Worker」，名称用 `zz_test_probe_worker`，交易模式保持默认「**本地模拟**」，**不要点「启动」**（启动会接行情源，属外部依赖）。收尾：删除该 worker（确认框「确定删除此Worker？」→ 是）
- 列表页每 30 秒自动重拉一次，验证时以最后一次请求为准，不要用请求次数当断言

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| W1 | 直接打开 `/strategy-worker` | 页头为 §5 page-head 制式：标题「策略任务」（16px/650）+ 副标 mono 11px 真值行「任务 N · 运行 N · 已暂停 N · 停止 N · 错误 N · 累计盈亏 $N」随列表实时口径变化（四项状态之和应等于任务数，paused 单独成档）；统计区为 §6.4 四张 `.qc-kpi`（label 11px 灰 + mono 22px/650 数字，「总盈亏」按方向染涨跌色、计数类恒中性），「总任务」卡副标同为含「已暂停」的五档口径；工具栏为 §6.6 单行（搜索框 + 状态筛选 + 右侧计数「显示 x-y / 共 z」+「刷新」与「创建Worker」30px 钮）；列表视图表头为 4 列：**名称**（行首三角 `.qc-cell-caret` + 名称 mono 截断 + 弱化 `#id` + 状态 chip + 名称格内 9px 类型徽章 rule=info「规则」/ rl=pri「RL」/ 取不到显示 `—`，同一格第二行弱化次级信息「策略名 · 交易所 · 周期」单行省略并带 title）、**累计盈亏**（mono 右对齐涨跌色，0 中性）、**运行时长**（mono 弱文本）、**操作**（「详情」文字钮 + 眼睛图标「就地展开」+「更多」下拉）；独立的「类型」「交易所」「周期」列已移除；空表显示 `.qc-empty` 空态；`GET /api/v1/workers` 返回 200；URL 保持 `/strategy-worker`（不被踢回 `/login`） | L1 |
| W2 | 在列表点某行操作列的「详情」文字钮（卡片视图是文字按钮「详情」） | URL 变为 `/strategy-worker/<id>`；页头为 PageContainer 详情制式：返回箭头 + worker 名称标题 + 副标 mono「#ID · 交易对 · 交易所」+ 右侧状态 chip 与「分享」「归档重锚」两个 30px 钮；标题下有一条 `.qc-strip` 事实条（周期/交易模式/累计盈亏/初始资金/杠杆/下单方式 + 最右「最后更新于 …」）；页签「总览」「交易」「决策」「风控」「参数」「日志」六个齐全（§6.8 下划线式，无边框无底色）；`GET /api/v1/workers/<id>` 返回 200。注：操作列的眼睛图标是「就地展开」，不跳转 | L1 |
| W3 | 点「创建Worker」 | 弹窗标题「创建Worker」，分区「基本信息」「交易配置」可见；**「策略」在左、「Worker名称」在右（位置互换）**；名称非必填——选策略后自动填充 `<策略名>_<4位短码>`（去掉易混淆字符），再次切换策略会重新生成不冲突名称；用户手动键入过名称后不再被覆盖；交易模式默认「本地模拟」；改名称为 `zz_test_probe_worker` + 选交易标的 → 点「创建」→ 提示「Worker创建成功」，`POST /api/v1/workers` 200，列表出现该行。另验一条：只选策略不改名称直接提交，应成功（名称兜底自动生成）。收尾删除（见前置） | L2 |
| W3a | 在「创建Worker」弹窗点开「交易标的」下拉（编辑弹窗同项） | 上部自选组组项在前（组色圆点 + 组名 + 弱色『(自选组)』小字，圆点颜色与数据管理页该组自定义色一致，不再用固定警示色星标图标）、下部裸标的后；搜索输入组名或 symbol 均能过滤；选组提交创建后，worker 详情页「交易对」事实条/参数页签显示组内全部货币对（`pool_` 前缀在提交时展开） | L2 |
| W4 | 在搜索框输入一个必然不存在的关键词 | 列表区变为空态「暂无Worker」；上方四张统计卡数字**不变**（统计取自全量，不受搜索影响）；不发起新请求 | L2 |
| W5 | 状态筛选选「已停止」 | 列表只剩状态标签为「已停止」的行或空态；不发起新请求 | L2 |
| W6 | 勾选任意一行 | 出现批量栏「已选择 N 个 Worker」及「批量启动」「批量停止」「批量重启」「取消选择」；点「取消选择」后批量栏消失且**未发起** `lifecycle/*` 请求 | L2 |
| W7 | 点某行的删除图标 | 弹「确定删除此Worker？」；点「否」关闭且该行仍在（不发起 `DELETE /api/v1/workers/<id>`） | L2 |
| W8 | 在列表页静止停留 35 秒 | 观察到 `GET /api/v1/workers` 出现第二轮请求；期间**无整页加载遮罩**（轮询是静默刷新，页面交互不中断），无报错弹窗 | L2 |
| W9 | 在运行中的 worker 卡片点「日志」 | 弹窗标题「Worker 日志」，内含「实时日志」标题、级别筛选、「暂停」「清除日志」；日志流断开时显示「⚠ 日志流已断开」而页面不崩（SSE 经反代可能被缓冲，属环境类，如实记录） | L2（外部依赖，不断言日志有内容） |
| W10 | 详情页「总览」页签 | 顶部 8 张 §6.4 `.qc-kpi` 卡（`--qc-border` 边 + `--qc-surface` 底，数字 mono 22/650）：「总盈亏」「收益率」「胜率」「盈亏比」「Profit Factor」按方向染涨跌色，「Sharpe」<1 为警示色，「最大回撤」「交易次数」恒中性；四张持仓摘要 KPI（总持仓价值/总未实现盈亏/总保证金/总 ROE）同制式；**键盘可操作**：KPI 卡有 `role="button"`，Tab 聚焦后按 Enter/空格触发与点击一致；时间档 24h/7d/30d/90d/全部 可切换；「累计收益曲线」「每日盈亏」「当前持仓实时」三张 `.qc-card` 可见（持仓激活时标题带 info chip + pulse 圆点；持仓表 symbol/杠杆 mono、方向多空涨跌色）；无数据时图表区显示「暂无数据」；加载骨架与实况同构不跳变；`GET /api/v1/workers/<id>/stats/overview?window=...` 200 | L2 |
| W11 | 详情页切到「交易」页签 | 卡片标题「交易详情」，激活时带「实时」chip（info 档 + pulse 圆点）；表头含「订单号」「交易对」「方向」「类型」「数量」「状态」；订单号/交易对/时间为 mono 弱文本，状态列为语义 chip（FILLED=ok、OPEN=info+圆点、CANCELED=quiet、REJECTED=down）；分页档位 12/24/36…（12 的倍数）；无数据时显示 `.qc-empty` 空态；`GET /api/v1/workers/<id>/monitoring/trades` 200（激活期每 3 秒轮询，属预期） | L2 |
| W12 | 详情页切到「决策」页签 | 卡片标题「决策记录」，副标「最近 N 条（含历史运行）」；`GET /api/v1/workers/<id>/decisions` 200；该 worker 从未跑过 cascade 时显示「该 Worker 未运行过 cascade 决策策略，或尚未产生决策（P2 之前的旧录制文件不展示）」；有录制行时**点整行**即打开决策详情抽屉（同操作列「详情」按钮，`_seq` 为空的行不响应、鼠标不变手型），抽屉四页签「最终决策 / 状态 / 提问 / 模型输出」内容与回测决策抽屉同源 | L2 |
| W13 | 详情页切到「风控」页签 | 「风控状态」「风控参数」两张 `.qc-card` 可见；「风控状态」右上角来源为语义 chip（人工管控=info 蓝、继承策略参数=quiet 灰），无彩色 Tag；「风控参数」卡头为盾形图标（非 emoji），启用时带 ok chip「风控管控已启用」；未配风控时分别显示「风控未装配：策略参数未配置 risk，且无人工管控」与「继承策略参数配置」；`GET /api/v1/workers/<id>/risk-status` 与 `GET /api/v1/workers/<id>/risk-control` 均 200（激活期 30 秒轮询属预期） | L2 |
| W14 | 详情页切到「参数」页签 | 「策略参数」卡可见；无可配置参数时显示「该策略没有可配置参数」；worker 存在按标的参数覆盖（`config.strategy_params_by_instrument` 非空）时，卡下方出现「覆盖参数」只读卡，逐标的列出覆盖键值（`BTCUSDT.BINANCE：{"lower": …}`（永续为 `BTCUSDT-PERP.BINANCE`） 形态）；`GET /api/v1/workers/<id>/strategy/parameters` 与 `GET /api/v1/workers/<id>/strategy/param-overrides` 均 200（worker 带策略元信息时另显示「策略信息」卡） | L2 |
| W15 | 详情页切到「日志」页签 | 「实时日志」区与「最近对账」卡同屏；无对账数据时显示「暂无对账记录（resume 或运行期对账后展示）」；`GET /api/v1/workers/<id>/logs/recent` 与 `GET /api/v1/workers/<id>/reconciliation/summary` 均 200 | L2（外部依赖：SSE 日志流按需） |
| W15a | 详情页「日志」页签控制行的级别多选 | 多选默认全选四档；尝试清空被受控回滚（至少保留一档）；改选如 {INFO, ERROR} → 提示「Rust 引擎日志门限已生效: info」，`POST {levels:[...]}` 与 `GET /api/v1/workers/rust-log-level` 均 200 且 GET 读到聚合门限 info（取最详细档）；**进程级全局**：其他 worker 日志面板生效同一门限；后端进程重启后多选复位全选（页面态）、Rust 门限回退 warn（会话态，不落盘） | L2 |
| W16 | 点「分享」 | 弹窗标题为「分享策略：<worker 名>」；**不要点「生成链接」**（会真实落库生成分享 token） | L2（只读断言） |
| W17 | 悬浮/查看「归档重锚」按钮 | 非 stopped/error 状态下按钮不可点；交易模式为「本地模拟」(paper) 时悬浮提示「paper 模拟盘不产生 journal 文件，启动即全新开始，无需归档」 | L2（只读断言） |
| W18 | 打开 `/strategy-worker/<id>#performance` | 提示「该视图已合并到 总览」，随后 hash 变为 `#overview` 且「总览」页签激活（旧分享链接兼容） | L2 |
| W19 | 把某页签（如「交易」）的 hash 复制后刷新页面 | 刷新后仍停在同一个页签（切换页签会同步 URL hash，刷新按 hash 恢复） | L2 |
| W20 | 详情页点「停止」（worker 为 running/paused） | 详情页头出现「停止」按钮；点击弹二次确认，确认后发起 `lifecycle/stop` 并刷新状态 chip；`stopped`/`stopping` 时该钮不出现；访客身份下按钮禁用并带 Tooltip | L2（写操作） |
| W21 | 观察详情页头部事实条持仓三件 | 「周期/交易模式」之后出现「当前持仓 / 开仓价格 / 未实现盈亏」；无持仓时整项省略（不留占位）；未实现盈亏正绿负红、`0` 不染色；多持仓时只显示未实现盈亏合计（数量与均价省略，不造均值） | L2 |
| W22a | 观察列表「运行时长」列 | running 行显示自 `started_at` 起的时长（`14h 22m` 形制，不刷新页面也会随下次 30s 重拉更新）；`stopped` 且有 `stopped_at` 的行显示历史定值（不随停留时间增长）；`paused`/`error` 且无 `stopped_at` 的行显示 `—`（不拿当前时间冒充暂停时长）；无 `started_at` 的行显示 `—` | L1 |
| W22 | 列表页状态筛选选「已暂停」 | 下拉新增「已暂停」项；选中后只显示 `status=paused` 的 worker（无匹配时为空态「暂无Worker」） | L1 |
| W23 | 观察列表页头左侧 | **无返回箭头**（2026-11-25 删除，与其他一级页同构：标题行 + 副标行，左侧无前缀钮，页头高度与 `/home` 等一致）；返回出口 = 侧边栏导航 / 首页快捷卡 | L1 |
| W24 | 点列表任一行（名称 / 累计盈亏 / 运行时长单元格） | 该行下方就地展开 `.qc-exp-panel`：首行为名称 + `#id` + 状态 chip，右侧为「累计盈亏」真值（0 不染色）；网格含「类型 · 交易模式」「策略名称」（`strategy_info.name` 有才显示）、「交易所（VENUE）」「交易品种」「周期」「运行时长」「启动时间」（有 `started_at` 才显示）、「停止时间」（有 `stopped_at` 才显示）；「资金配置」摘要只在 `worker.config` 真实存在 `initial_capital` / `leverage` / `max_position_size` 或 `trading_config.instrument_class` 时出现（缺的不渲染，不造手续费字段）；同一时刻只展开一行；**初次加载不自动展开**；筛选/搜索/翻页变化后自动收起 | L1 |
| W24a | 展开任一行面板（同 W24 操作），并与该 worker 详情页总览对照 | kv 网格下方出现「累计盈亏 · 30d」图卡：头行左『累计盈亏 · 30d』、右 mono 末点值（涨绿/跌红/平中性，0 不染色）；指标条 4 项（收益率带符号涨跌色、胜率 ≥50% 绿、最大回撤/交易次数中性）与详情页总览 KPI **同接口同口径**（`GET /workers/<id>/stats/overview?window=30d`，200）；SVG 折线带渐变面积 + 虚线网格 + 末点圆标 + 下缘 8 档日期刻度，画法对齐回测中心行内权益曲线；鼠标沿曲线滑动出现竖参考线 + 高亮点 + 浮动提示（日期/累计盈亏/每日盈亏/交易次数），移出消失，靠右半区时提示翻到锚点左侧不裁切；无成交 worker 画中性水平线（不隐藏卡片、不画假波动）；接口失败且无缓存时显示「加载失败」弱文本不阻断展开；60s 内反复展开/收起**不再重复发请求**（模块级缓存），缓存过期命中先渲染旧数据后台静默刷新；列表/卡片两种视图的面板内图卡一致（不受 W30 末卡参数坑影响，经 `expandedId` 反查） | L1 |
| W25 | 勾选行政复选框，再点表头全选复选框 | 行只被选中、批量栏出现，**不展开面板**（勾选列自带 stopPropagation）；全选也不展开任何行 | L1 |
| W26 | 点操作列眼睛图标（悬浮提示「查看详情」） | 跳转 `/strategy-worker/<id>` 详情页（2026-12-03 起：文字「详情」按钮已删除，眼睛即详情入口；就地展开只保留行点击 / 行首三角 / Esc 与面板内按钮，操作列不再承担展开） | L2 |
| W26a | 展开任一 worker 行，点首行右侧「策略详情 →」按钮（累计盈亏旁，形制对齐回测中心「查看策略」）；无策略名与卡片视图对照 | 跳 `/strategy-management?focus=<strategy_info.name>`，策略管理页自动预填搜索词 + 定位展开该策略行（地址栏 query 消费后即清，属设计预期）；`strategy_info.name` 缺失的 worker 面板不显示该按钮；卡片视图展开面板同样有该按钮（同一 renderExpanded），列表操作列与卡片操作区**没有**策略详情入口（2026-12-03 二次调整：从操作列移入展开面板） | L2 |
| W27 | 键盘：Tab 聚焦某行后按 Enter / 空格；展开后按 Esc（行或面板内聚焦任意位置均可） | Enter / 空格切换该行展开；Esc 收起面板且 `aria-expanded=false`；焦点在行内按钮/下拉时按 Enter 只触发按钮，不会连带切换展开 | L2（键盘） |
| W28 | 展开一条 `status=error` 的 worker 行（造数据：让 worker 进入错误态，或直接看现网异常行） | 面板出现红色「失败原因」块，正文是 `GET /api/v1/workers/<id>` 返回的 `_state_info.error_message` 原文——列表接口不含该字段，展开瞬间才发起这次单查；详情接口也没给 `error_message` 时该块整块不渲染（不拿状态码顶替）。停止行有 `stopped_at` 时另显示「停止时间」；`paused` 行没有原因字段，只显示状态 chip、不显示原因块 | L2 |
| W29 | 在展开面板点「进入完整详情」；再点面板内「启动 / 停止 / 重启」 | 「进入完整详情」跳 `/strategy-worker/<id>`；启停/重启复用列表下拉同一 handler（停止仍弹二次确认；提交期间按钮 loading/disabled）；点击面板内按钮不改变展开态 | L2 |
| W30 | 系统设置把「默认展示类型」切为「卡片视图」后打开本页，点任意一张 worker 卡片（卡片有 `role="button"` + `tabIndex=0`，Enter/空格亦可展开） | 卡片**所在视觉行的最后一张卡之后**插入与列表完全相同的 `.qc-exp-panel`（跨全宽、同行卡数不变），面板内文字 normalize 后与列表点首行得到的面板逐字相等，且展示的是**被点那张卡**的数据（不是同行末卡）；再点同卡收起，Esc / 搜索 / 状态筛选 / 翻页均收起，首载无面板；卡片右上角勾选、编辑、删除与卡内启停/详情/策略详情/优化/重启/日志不触发展开（「详情」仍跳详情页，2026-12-03 起另有「策略详情 →」跳策略管理 focus 定位）；异常卡（`status=error`）展开同样能看到「失败原因」`error_message` 块 | L2 |
| W31 | 详情页「交易」tab（对齐币安/OKX/Bybit 四页签）：仓位(n)｜当前委托(n)｜历史委托｜历史成交 | **仓位为默认页签**：列对齐币安——合约（+`永续`tag+杠杆tag）、数量（多正空负+方向色）、开仓价格、损益两平价、标记价格、强平价格（danger 色）、保证金比率（<50% 绿 / 50-75% 黄 / >75% 红）、保证金、盈亏（回报率双行，ROI 分母优先 margin_used、无则按杠杆折算名义本金）；live/testnet 数量/方向来自引擎影子账本（`LiveTradeSync.sync_positions` 以 driver.snapshot 的 positions 净额为 per-worker 权威源），富化列（开仓/标记/两平/强平/杠杆/保证金）取 Rust 签名直连的账户级仓位（SignedBinanceAdapter.get_positions，2026-12-01 起带密钥段弃 ccxt），保证金比率引擎未透出恒显示「—」、维持保证金占位 0，paper 的两平/强平/比率显示「—」、杠杆取引擎配置；无持仓空态「当前无持仓」。**当前委托/历史委托**：同一订单表接口，当前委托只取 `status=OPEN`、历史委托服务端 `exclude_open=true` 排除 OPEN（精确 total），有注脚说明撤单/拒单事件链路未接线。**四页签统一分页+筛选**：订单/成交页签走服务端分页（page_size 档位条+页码），仓位走 DataTable 本地切片（交易所对账行数天然个位数）；筛选面板全页签可展开——仓位=标的+持仓方向（long/short），订单/成交=标的+交易方向（buy/sell）+类型+时间（side 语义两域不同，切页签自动清空筛选防脏值）；提交筛选回第一页，切每页档位回第一页；四页签徽标为服务端精确计数（挂载时 `page_size=1` 预取，不随翻页重发）；CSV 按当前筛选导出（上限 100 行）。**历史成交**：服务端分页 + 筛选（标的/方向/类型/时间）+ CSV；每页签独立导出 CSV；重新进入页面默认激活仓位 | L2 |
| W32 | 对实现了 price_plan 的策略所属 worker 点「启动」 | 弹「启动前价格计划确认」modal（宽 520）：**无参考价输入框**——打开即对 worker **全量标的**静默取实时价（GET /api/v1/marketdata/price），多标的时顶部 Segmented 可切标的、预览区为**真实K线图**（GET /api/v1/marketdata/klines，默认 15m，周期条可切 1m/5m/15m/1h/4h/1d，切周期/标的重拉）+ compact 明细；各标的预览按「公共参数 + 该标的覆盖参数」合并后计算（存在按标的覆盖时档位区间随标的不同）；首标的取价失败（如断网）时显示「{{symbol}} 参考价获取失败，将阻断启动提交」warning Alert（不阻塞弹窗），此时点「确定」被 warning 阻断（弹窗保持）；取价成功后点「确定」启动请求按标的带 `ref_prices` map（后端逐标的固化，缺失标的落 pending）；启动后 worker **每个标的各挂一个独立策略实例**（共享账户/统一风控），详情页价格计划 tab 各标的快照与各自参数一致 | L2 |
| W33 | 对未实现 price_plan 的策略 Worker 点「启动」 | 不弹确认框，行为与改造前一致（直接启动）；network 无 preview 请求 | L1 |
| W34 | 「创建Worker」弹窗选实现了 price_plan 的策略 | 「交易配置」之后、「初始资金/最大仓位」之前出现「策略参数」区块（2026-11-28 顺序调整，编辑弹窗同步）；「初始资金/最大仓位」之后、提交按钮之前出现「价格计划自检」卡：参数区逐字段渲染策略 schema（int/float/bool/select/string/json，初值=策略 default，可改可清，description 走 Tooltip），清空策略时参数区消失；**无手填参考价输入框、无参数覆盖 JSON 框**——先选交易所再填标的后自动取实时价渲染**真实K线图**（周期条可切）+ compact 明细；改参数或切标的后预览档位自动重算（params 未给 lower/upper 时由参考价 ±20% 推导）；多标的自检卡内 chips 切标的；未选 symbol 时显示引导；把交易所选成不支持实时行情的项（如 okx）时显示取价失败 Alert 如实暴露、不降级；提交时空值参数不落库（落 worker.config.strategy_params）；选无 price_plan 的策略时整卡不出现 | L2 |
| W34a | 「创建Worker」弹窗选 grid 策略 + 两个同 venue 标的（BTCUSDT.BINANCE、LTCUSDT.BINANCE），公共参数 lower/upper 留空；点 BTC 旁的「覆盖参数」 | 参数区下方每个标的旁出现「<标的> · 覆盖参数」按钮（Badge 显示已覆盖项数，初始为 0）；点开 Popover 为逐字段表单（顶部弱色注「留空 = 继承公共参数」，字段值与公共表单同 schema，继承字段 placeholder 显示公共当前值）；给 BTC 填 lower/upper → Badge 变 2、自检卡切到 BTC 时档位区间 = 覆盖值；切到 LTC（未覆盖）档位区间 = LTC 参考价 ±20% 推导（两标的区间不同）；清空覆盖字段后该键消失、Badge 归 0；提交后 `POST /api/v1/workers` 的 body 带 `params_by_instrument`，详情页参数 tab 可见 BTC 覆盖（键为 `BTCUSDT.BINANCE`；永续为 `BTCUSDT-PERP.BINANCE`）；RL 策略 + 多标的时参数区出现「RL 策略暂只对首个标的生效」info Alert | L2 |
| W35 | worker 详情页切「价格计划」tab | 顶部标的 chips 来自 `resp.instrument_ids`（按存储顺序，pending 标的追加「（未固化）」）；切 chip 以 `?instrument_id=` 读对应固化快照（只换数据源，不重算）。fixed：状态 Tag + 参考价 + 「已触发 x / 共 N 个档位」 + 下一触发档位文案 + **真实K线图**（周期条可切；档位虚线、已触发实线加粗、参考价强调线、右侧价签）+ 明细联动；pending 标的显示 Empty 引导（chips 常驻）；`GET /api/v1/workers/{id}/plan` 返回 200 且响应含 `instrument_ids: [{instrument_id, state}]`（迁移后的 v2 结构；v1 旧单份计划由后端按 worker 首标的确定性读取）。**实时化**（2026-11-29）：① K 线图 10s 重拉 `/marketdata/klines`（limit=120）；② plan 快照同频轮询，`_plan_runtime_progress` 现同时返回 `last_price`（worker runtime 的泵循环每次 tick 更新）→ PricePlanKlineChart 画**当前价虚线**（黑色粗一点、带右侧黑灰底价签），档位线/参考价线/当前价虚线/已触发加粗 四者每 10s 同步刷新；停机/未启动时 `last_price=null`，虚线不画；后端 `/marketdata/price` 缓存 TTL 30s→3s 为将来 ticker 高频轮询降级做准备（本轮未实际启用）；失败静默（不覆盖已显示数据） | L1 |
| W36 | 列表页展开任一有计划的 worker 行 | kv 网格下方出现「价格计划」摘要 chips（已触发 x/y，百分比，取缺省标的快照、不随详情页 chip 联动）；plan 接口失败时该段静默隐藏（无 console error，不阻断展开功能） | L2 |
| W37 | 后端 API 探针（无前端入口）：`GET /api/v1/marketdata/klines?symbol=BTCUSDT&interval=15m&limit=120` | 200，`data` 为 `[{ts,open,high,low,close,volume}]` 时间升序、ts 毫秒原样；`interval=2m` → 422（invalid_interval）；`limit=999` → 422（Pydantic `le=500` 在路由边界拒绝，不静默截断；服务层 `fetch_recent_klines` 内部仍 clamp None→120 / >500→500 供非 HTTP 调用方）；`market_type=futures` 走 fapi 域名且响应同构；`exchange=okx` → 400（unsupported_exchange）；断网/回源失败 → 502（exchange_unreachable，不降级） | L1 |
| W38 | 详情页打开**无 price_plan 能力**策略的 worker（策略文档未实现 price_plan 协议，`strategy_info.has_price_plan === false`） | 详情页 tab 栏**无「价格计划」项**（参数后直接是日志，共 6 个 tab）；当前停在别的 tab 时无扰动；仅当显式 `false` 才隐藏——旧后端/registry 探测失败等字段缺失场景 tab 照常显示，不误隐藏 | L2 |
| W38a | 详情页打开**无决策能力**策略的 worker（纯规则：grid / dual_ma / martingale / trend_follow 等，`strategy_info.has_decision === false`） | 详情页 tab 栏**无「决策」项**（交易后直接是风控，共 6 个 tab）；当前停在 `#decisions` hash 时自动回退默认 tab 并 replaceState 清 URL；仅显式 `false` 才隐藏——缺失=显示（旧后端兼容） | L1 |
| W38b | 详情页打开**有决策能力**策略的 worker（cascade_signal 或 RL 训练产物） | 「决策」tab 正常出现；`strategy_info.has_decision === true`；cascade_signal 源码显式 import decision_service（registry AST 探测命中 `has_decision_layer`）；RL 策略 registry 探测虽为 False，但 `strategy_type=='rl'` 分支合并后 has_decision=True | L2 |
| W39 | 有 price_plan 能力策略（马丁/网格类）的 worker 详情页 | 「价格计划」tab 仍在（显隐之外行为不变）；参考价格取**自动固化**兜底：启动时未手填参考价的标的按启动那一刻现价固化，个别标的取价失败该标的固化落 pending（详情页该标的 chip 带「（未固化）」） | L1 |
| W40 | 点某运行中 worker 的「重启」（下拉菜单 / 卡片按钮 / 展开面板按钮） | 转圈只出现在**该 worker 自己的重启按钮**上（行级 `submittingWorkerIds`），整页无加载遮罩——其余行的「详情/展开/重启」在整个重启期间均可正常点击；W29 同步回归：展开面板内启停/重启钮也是行级 loading；重启后约 3 秒静默刷新一次，该行状态 tag 按 stopping→starting→(running/error) 流转，其余行数据仅正常例行更新 | L2 |
| W41 | 多 worker 共享 testnet 账户的数据隔离（P0-03，2026-11-29）：至少两个同账户 live/testnet worker 各产生过成交，逐个打开详情页「交易」tab | 每个页签只显示该 worker 自己的数据——①「历史成交」= 仅本 worker 引擎成交（写入侧 `LiveTradeSync.sync_once` 按影子账本 `fill_ids` 锚点过滤，共享账户里他人/无法归属的成交不落库，日志可见「归属他人/无法归属跳过」计数）；②「仓位」= 仅本 worker 影子账本净值，账户级仓位（Rust 签名直连 get_positions）里其他 worker 的仓位不得出现（如他人 1.217 ETH 而影子账本 0）；③ 对照口径：账户级 myTrades 总笔数 > 各 worker 页面成交之和（差额=未归属笔数，不再被张冠李戴） | L2 |
| W42 | 创建 / 编辑 Worker 的市场字段 | 资产类别 / 交易所 / 交易品种来自共享 `MarketSelectionFields`，交易所直接取 `/api/v1/markets/catalog` 的 `worker` 能力矩阵：ready 项可选，disabled 项置灰并在选项内显示 reason 文案（悬停 title 为 reason code）；不再读 `config.exchange.*.is_enabled`，下拉里也没有未接入的 BYBIT，后端放行 OKX 后刷新即出现；改资产类别/交易所/交易品种会清空已选标的与参数覆盖；未选好市场或组合不 ready 时提交被阻止 | L1 |
| W42a | 交易所选 OKX（后端已把 `crypto/OKX/swap` 标 ready） | 交易配置区出现「OKX 当前接入 Demo（testnet）环境：下单走 OKX 模拟盘，不触及真实资金」提示；交易品种只留永续；标的列表按 OKX 过滤，选项为 canonical `BTCUSDT-PERP.OKX`（目录 raw `BTC-USDT-SWAP` 按市场后缀归一，不再拼成 `BTCUSDTSWAP-PERP.OKX`）；保存后编辑弹窗回显 OKX 与已选标的；提交 payload 只含 `asset_class/venue/instrument_class/instruments_config/interval/trading_mode` | L1 |
| W43 | 编辑一个迁移脚本标为 `migration_status=unresolved` 的 Worker | 弹窗顶部出现「该 Worker 的市场配置需重新选择」警告；三个市场字段为空且不自动回填默认值，保存按钮禁用；用户显式选择 ready 组合后警告消失、可保存；未重选时直接调 PUT/启动接口返回 422，不静默补默认值 | L2 |

## 策略事件回调与受控簿回放（无独立页面）

该能力通过 worker 的策略参数启用，前端没有新增开关；验证时使用实现了 `on_quote` / `on_trade` / `on_order` / `on_fill` 的测试策略，并在回调内记录事件与 `ctx`。

- [ ] **默认关闭**：不配置 `enable_event_callbacks` 或将其设为 `false` 时，原有 `on_bar`、成交落库、持仓和 snapshot 行为不变，不收到行情/订单/成交事件。
- [ ] **行情与上下文**：设 `enable_event_callbacks=true` 并启动 paper worker；有实时簿或回放簿时，`on_quote` 收到 `symbol`、`timestamp_ns`、`book.bids/asks`，`ctx.instrument` 为本策略实例的规范标的（加密 `BASE/QUOTE`），事件原始 `symbol` 保持不变，`ctx.books` / `ctx.last_price` / `ctx.positions` / `ctx.account_equity`（Rust `equity` 映射）为只读快照；多标的时 ETH 事件不能广播给只注册 BTC 的策略实例。
- [ ] **成交只通知一次**：触发目标调仓或显式市价单后，`on_fill` 收到 `price`、`quantity`、`side`、`fill_id` 和订单号；同一 `fill_id` 不因后续 `tick()`、`run()` 或成交落库轮询重复出现。`on_order=submitted` 不保证存在：内部 Submit / bar 末目标调仓可能直接进撮合与账务，不能把缺少 Submitted 误判为成交丢失。
- [ ] **异常隔离**：让回调抛出一次异常，driver 不退出，后续行情仍能进入；Python 异常不得穿透 Rust 主循环。回调返回值会被忽略，本阶段不支持在回调内下单。
- [ ] **受控回放路径**：把符合 axon book JSONL 格式的文件放入 `get_book_data_dir()` 指向的目录（桌面/数据目录模式为 `<data_dir>/books`，开发态为 `backend/data/books`），配置 `book_replay_path=<相对路径>`、`book_replay_rows_per_tick=<非负整数>`、`book_replay_tick_interval_ms=<正整数>`，并同时开启事件。启动后按行收到 quote；`rows_per_tick=0` 时暂停推进（该值仅在启动时读取，需以正数配置重启后继续，不支持运行中动态修改）。文件不存在、绝对路径或 `..`/符号链接解析后越界应在启动前报错；只配 `book_replay_path` 却未开事件也必须拒绝。
- [ ] **回放不放大 REST 落库节拍**：两次收市 K 线轮询之间 driver 可高频 `tick()`，但 K 线拉取、成交落库和 snapshot 推送仍按原 bar 轮次执行。JSONL 耗尽后的行为以 Rust 回放器为准，不把它当作实时行情或 tick 级历史回测。
- [ ] **live 边界**：testnet 外部订单/成交回报按内核订单号归因；未实际连接 testnet WS 前，不得把该项记为已验证。未知品种或无法确认归属的订单/成交不应猜测后广播。

### 实时 gateway 簿与逐笔（无 API Key，paper）

该模式只用于规则/LLM paper worker，RL paper 暂未接入。worker 的公共 `params` 配置：

```json
{
  "enable_event_callbacks": true,
  "book_gateway_enabled": true,
  "book_gateway_tick_interval_ms": 50
}
```

- [ ] **无 Key 启动**：不要配置 `credentials_account`，并清空/不设置该交易所的 testnet Key；保持 `book_gateway_enabled=true`、`enable_event_callbacks=true`，以 `binance` + 合约/paper 启动（`spot` 是历史表单缺省值，但 paper K 线一直走 USDT-M fapi，因此与 `future` / `futures` / `swap` 一样按永续别名接受；未知市场仍在启动前拒绝）。启动日志出现 `gateway_books=True, bar_source=REST`，不需要 `/fapi/v1/listenKey`，连接与 start 成功后才进入 running。若要求 Key、报鉴权错误或 worker 启动失败，记为不通过。
- [ ] **真实 quote/trade**：保持 worker 运行，`on_quote` 收到非空 BTC 盘口（`bids/asks`、sequence/timestamp），`on_trade` 收到真实逐笔价格/数量；`ctx.books`、`ctx.last_price` 有对应 `BTCUSDT.BINANCE`（永续为 `BTCUSDT-PERP.BINANCE`）数据。多标的时只注册 BTC 的实例不得收到 ETH 事件。
- [ ] **REST 是唯一 K 线来源**：观察同一根已收市 K 线只触发一次 `on_bar`/决策；gateway 不订阅/不处理 WS Kline，也不触发 WS 缺口补灌。两轮 REST 之间日志不出现按 50ms 放大的 K 线 REST 拉取、成交落库或 snapshot 请求；`driver.tick()` 只推进行情与簿。
- [ ] **失败与簿降级**：断开网络或使用不可达代理时，驱动线程的初始连接失败应使启动返回失败、worker 保持 error 并显示原因，不得被迟到的 running 覆盖；单个品种 `subscribe_book` 失败只告警，不得阻断其他品种的 trade/bar，也不得给失败品种伪造空盘口为有效快照。恢复网络后的重连行为按现有监督日志记录，不把“进程仍在”当作行情已恢复。
- [ ] **停止清理**：正常停止后线程退出，driver shutdown 断开行情 WS/簿任务，不再出现该 worker 的行情回调或重连日志；重复停止不应抛错。若线程超过 5 秒仍未退出，停止接口必须返回失败并保持 error/运行条目，不得显示 stopped 或提前 shutdown 仍在使用的 driver；此时重启操作不得自动拉起新实例，只有旧线程退出且运行条目清理后才允许重新启动。
- [ ] **互斥与默认兼容**：`book_gateway_enabled` 未配置时走原 feed_bar 路径且不调用 connect；与 `book_replay_path` 或 `book_recording_path` 同配、未开事件开关、非 binance 均应在启动前报可读错误。QuantCell 不开放录制路径，即使传入 `book_recording_path` 也不得创建文件。
- [ ] **真网记录口径**：若当前环境无法访问 testnet 公共 WS，本项记为「blocked（网络/代理）」，不能用 mock 测试或 ignored 测试的 `0 passed` 代替真实 quote/trade 验收。报告记录启动时间、worker id、品种、quote/trade 计数、最后事件时间、REST bar 次数和停止清理结果，不记录任何 Key/Secret。

### 真实 testnet WS 验证（会真实下单，仅用专用合约测试网账户）

当前可直接执行的是 axon_quant 的 Rust 真网冒烟，它验证真实 depth/trade 推流、user data stream 撤单/成交回报与内核归因。**QuantCell 的 testnet `LiveDriver` 装配尚未透传 `enable_events`，因此不能通过给 QuantCell worker 配置 `enable_event_callbacks=true` 来宣称 live 事件已接通**；该项在接通前记为「阻塞/未验证」，不是「通过」。

前置与安全要求：

1. 使用独立的 **Binance USDⓈ-M 合约 testnet** API Key/Secret（`testnet.binancefuture.com`），不能用现货 `testnet.binance.vision` 凭证，也不要使用存有真实资金的主网 Key。
2. 账户允许合约交易；测试会把持仓模式切成**单向持仓**，撤销该账户的遗留挂单、平掉遗留持仓，并开/平固定 **0.001 BTCUSDT**。不要与其他正在运行的 testnet worker 共用账户，避免互相撤单/平仓或污染持仓归因。
3. 确认网络可访问 REST `testnet.binancefuture.com` 与 WS `fstream.binancefuture.com`；需要代理时在 shell 的 `HTTPS_PROXY` / `ALL_PROXY` 中配置（该测试自身的 `testnet_config` 不读取 QuantCell 系统代理设置）。先校准本机时钟，签名请求持续 `-1021` 时不要继续重试下单。
4. 在 axon_quant 仓库执行，凭证只放环境变量，不写入命令历史文件、源码或文档：

```bash
cd /Volumes/ExtDisk/workspace/quant/axon_quant
read -s "BINANCE_API_KEY?testnet API Key: " && export BINANCE_API_KEY
read -s "BINANCE_API_SECRET?testnet API Secret: " && export BINANCE_API_SECRET
CARGO_TARGET_DIR=target cargo test -p axon-worker --test testnet_smoke \
  testnet_book_and_strategy_callbacks \
  -- --ignored --exact --nocapture --test-threads=1
```

执行与判定：

- [ ] 连接与行情：日志出现「合约 testnet 已连接」或等价成功信息；30 秒内拿到非空完整盘口，随后 `quote > 0`、`trade > 0`。`on_quote` 时 `ctx.books` 含同一 BTC 品种，盘口买价/卖价与 testnet 行情量级一致。
- [ ] 撤单订单回报：测试提交远离盘口的限价买单，先通过 REST 确认订单为 `NEW`，再**故意用 REST 撤单**；WS 终态回报驱动 OMS 进入 `Cancelled`，并出现 `on_order`，而不是仅由测试本地合成撤单事件。记录 `order_id`、状态和事件时间。
- [ ] 市价成交回报：市价买入 0.001 BTCUSDT 后，OMS 累计成交量达到 0.001；出现至少一条 `on_fill`，事件含 `price`、`quantity`、订单号和品种。允许部分成交产生多条事件，**不能要求第一条的数量/持仓立即等于 0.001**；最后一次成交回调后的 `ctx.positions` 应累计到约 0.001 BTC。
- [ ] 账户归因与去重：`strategy_positions` 与 `/fapi/v2/positionRisk` 的 `positionAmt` 一致；同一交易所 `trade_id` / 内核订单号不重复广播。外部 live Fill 不写 paper 的 `fills_detail`，因此不得同时出现一条相同成交的账务补偿回调。
- [ ] 收尾：测试市价平仓并确认 `positionAmt=0`、无遗留挂单。若断言失败或进程中断，立即在 testnet 网页/API 检查并手动撤销全部挂单、平仓；测试的 Drop 清理只覆盖部分 panic 路径，清理失败会打印警告，不能假定它一定完成。
- [ ] 网络失败归类：连接超时、WS 握手失败或 `-1021` 属于环境/链路失败，应记为「未通过（外部依赖）」并保留错误，不能把 ignored 测试的 `0 passed` 当成验证成功。

补充边界：

- 该 Rust 用例直接实现 `StrategyHost`，**不经过 Python `PythonEventHost` / `RustStrategyAdapter`**。Python 事件 dict、异常隔离和 QuantCell ctx 映射目前由 paper 真实扩展链路覆盖；testnet 的 Python 投影仍需另做一次 `PyLiveDriver` 真网演练（或新增自动化用例）后才能勾选。
- 若要验证 QuantCell 页面上的 live 成交落库与多 worker 隔离，可在 live 事件开关接通后按 W41 同口径检查「历史成交」、`fill_ids` 归属和共享账户跳过计数；当前不得用页面有成交反推策略 `on_fill` 已收到事件。
- 验证报告应记录：执行时间、commit、命令、testnet 环境、quote/trade/order/fill 计数、订单号/trade_id（脱敏）、最终持仓与清理结果；不要记录 API Key/Secret。

## Resume 自动恢复（以交易所为准）

- [ ] 开关验证：`worker.resume_auto_recovery.enabled` 置 false（系统配置表）→ 制造切换为 error 的 live worker（如改端口/断网启动）→ worker 落「实盘连接/恢复失败」错误，行为与旧版本一致，不触发归档
- [ ] 正常路径验证（testnet）：live worker 正常交易中断电/重启 → resume 对账通过时不触发自动恢复（对账一致本来就不会拒绝）
- [ ] 止损验证：手工向 `backend/data/live/worker_{id}.auto_recovery.ndjson` 追加 3 行（`{"ts":"<当前 UTC ISO>","worker_id":N,"verdict":"adopted"}`）→ 启动一个 resume 守卫拒绝的 worker（有真实对账差异）→ 不自动归档，落错误 + 日志出现「需人工排查漂移根因」
- [ ] 审计验证：自动恢复成功后 `worker_{id}.auto_recovery.ndjson` 多一行，`verdict` 为 `adopted`，`reconcile_report` 含 `position_breaks` 或 `cash_break`
- [ ] 前端文案验证：恢复成功的 worker 日志面板出现「对账不一致，已归档并按交易所为准自动重建（fresh start adopt）」，worker 状态回到 running

## 驱动线程监督自愈（2026-11-29，worker 意外停止根治）

live/testnet worker 的驱动线程已从「一次 connect 失败即终态停机」改为「监督自愈」：
connect 秒级快速重试（3 次，5s/10s 退避）→ 上层慢退避重跑整轮（30s ×2 到 480s 封顶，
上限 5 轮）→ 连败熔断落 error。验证步骤（testnet 环境）：

- [ ] connect 瞬时抖动自愈：live worker running 时断网 ≤1 分钟再恢复 → 后端日志出现「live 驱动第 N 轮自愈重连成功…恢复 tick」，期间 worker 状态**不落 error**，恢复后成交/决策继续；对照修复前一次性断网即停机落 error
- [ ] 持久断网熔断：断网保持超过自愈窗口（connect 重试 + 5 轮退避，约 15 分钟）→ worker 落「…连续 5 轮自愈失败，已熔断…」error 终态，失败原因前端可见；熔断后**不会无限重启**；恢复网络后手动启动可正常运行（重试上限由熔断兜底，恢复不自动进行）
- [ ] 监护线程兜底：驱动线程意外死亡且未走任何收口路径时（测试可注入），后端日志出现「监护扫描发现驱动线程已死但状态仍 running，兜底落 error」，worker 不再永远显示 running；生产后端启动即显式启动该监护，不依赖未被调用的 `StrategyManager.initialize()`
- [ ] 进程崩溃恢复：运行中的 Worker 用 `kill -9` 杀后端（或模拟断电）后重新启动，残留 `running` 必须经状态机变为 `interrupted`、PID 清空，且**不会自动拉起交易**；检查交易所挂单/持仓与 journal 后再手动启动。testnet 应走 `driver.resume(journal)` 对账，paper 不继承内存模拟账务
- [ ] 多后端同数据目录（如验证）：进程 A 启动 Worker 后，进程 B 的启动扫描不得把它标记为 `interrupted`，B 的启动/停止请求应被所有权检查拒绝；停止 A 的 Worker 后锁释放，B 可接管。`data/worker_locks/worker_{id}.lock` 由 OS 在进程崩溃后释放；跨主机共享数据库不适用此本地锁方案
- [ ] 指标观测：`observability.metrics_enabled` 开启后 `GET /api/v1/metrics` 出现 `qc_worker_self_heal_total`（自愈次数）、`qc_worker_pump_exceptions_total{phase=connect|run}`（异常计数）、`qc_worker_pump_last_success_timestamp_seconds`（心跳，长期不涨=疑似卡死）、`qc_process_memory_bytes` / `qc_process_cpu_percent`（监护线程 10s 采样）

## 存量 Worker 配置迁移（2026-12-07）

`trading_config` 已切到 `asset_class + venue + instrument_class + trading_mode`，旧 `exchange / market_type` 会被 API `extra="forbid"` 拒绝。上线新后端前必须停掉 Worker 驱动线程并备份 SQLite：

```bash
cd backend
cp data/quantcell_sqlite.db data/quantcell_sqlite.db.bak-$(date +%Y%m%d%H%M%S)
DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m collector.scripts.migrate_worker_configs --dry-run
DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m collector.scripts.migrate_worker_configs --apply
DB_FILE=$PWD/data/quantcell_sqlite.db .venv/bin/python -m collector.scripts.migrate_worker_configs --apply  # 应输出 changed=0
```

- dry-run 只报告 `scanned/changed/unchanged/unresolved/errors`，不写库。
- `paper` 且全部为 `-PERP` 的旧配置迁为 `asset_class=crypto, venue=<旧 exchange 大写>, instrument_class=swap`；纯 spot 迁为 spot；`margin`、未知 Venue、股票/期货一律不猜，保留旧字段并写 `migration_status=unresolved`、`migration_error`。
- unresolved 的 Worker 在编辑页会清空三个市场字段并禁用保存，用户显式选择 ready 组合后才能保存/启动；脚本重复执行仍报告同一条 unresolved，不会自行变绿。
- 迁移后抽查一条 Worker 的创建/编辑/启动，以及回测、research、Ensemble 各一次。

## OKX Demo（testnet）+ USDT 永续（2026-12-16）

- [ ] **能力矩阵**：`GET /api/v1/markets/catalog` 的 worker feature 中 `crypto/OKX/swap` 为 `ready`；`crypto/OKX/spot` 仍 `disabled` 且 reason 为 `worker_venue_not_supported`，`crypto/BINANCE/spot` 仍为 `worker_spot_execution_not_ready`。
- [ ] **凭证 passphrase**：`quantcell account add --exchange okx --passphrase ...` 后 `get_credential_bundle` 能解出 passphrase；`create_exchange_instance("okx", ..., api_passphrase="...")` 不再丢 passphrase。日志/报错/repr 不得出现 secret 或 passphrase。
- [ ] **Demo 装配**：worker `venue=OKX`、`instrument_class=swap`、`trading_mode=testnet`、标的 `BTCUSDT-PERP.OKX`，启动装配为 `ExchangeId.Okx`、REST `https://www.okx.com`、WS `wspap.okx.com`、`testnet=True`，交易所原生代码映射为 `BTC-USDT-SWAP`。
- [ ] **主网闸门**：`venue=OKX` + `trading_mode=live` 启动失败，错误含 `okx_live_not_ready`；不得因矩阵放行 OKX swap 而误开主网。
- [ ] **paper 复用（非验收）**：`venue=OKX` paper worker 拉 OKX 公共 K 线（响应降序需翻正序，`confirm=1` 才喂 bar），本地模拟撮合可跑。
- [ ] **缺 passphrase**：OKX Demo 启动失败并提示 passphrase 来源（凭证管理或系统配置），不得用空 passphrase 静默连交易所。
- [ ] **订单/成交同步**：OKX 走应用层 v5 签名 REST（`/trade/orders-pending`、`/trade/orders-history`、`/trade/fills`，HMAC + OK-ACCESS 头 + `x-simulated-trading: 1`），不把 secret/passphrase 写日志。

## 历史雷区

- **`create_exchange_instance` 曾吞掉 OKX passphrase（2026-12-16 修）**：工厂参数表没有 `api_passphrase`，连通性测试/采集侧传入的 passphrase 被静默丢弃，OKX 签名请求因缺 passphrase 失败且报错指向不明。现工厂显式接收并只向 OkxExchange 透传；改工厂签名时同步更新 `tests/unit/exchange/test_exchange_core.py` 的调用断言。
- **OKX 永续统一 ID 不能直接用原生 instId（2026-12-16）**：引擎 Swap 内核只认 `...-PERP.VENUE`（如 `BTCUSDT-PERP.OKX`）；OKX 原生 `BTC-USDT-SWAP` 必须经 `instrument_ids.to_venue_symbol` 在交易所边界转换。直接把 instId 当统一 ID 会在引擎注册期报「缺少 -PERP 身份后缀」。
- **Worker 创建/编辑的交易所下拉曾读部署配置并硬编码 BYBIT（2026-12-16 修）**：两个弹窗的 `fetchExchanges` 解析 `config.exchange.*.is_enabled`，取不到就回退 `BINANCE/OKX/BYBIT` 三项，并用这份列表过滤 capability 目录的 venue——后端放行 OKX 后前端仍可能看不到 OKX，未接入的 BYBIT 反倒常驻下拉，且部署配置与能力矩阵两套事实源容易互相打架。现交易所完全由 `/api/v1/markets/catalog` 的 `worker` 矩阵决定（ready 可选 / disabled 置灰带 reason），`venueFilter` 与静态交易所列表一并删除；同时 `buildCryptoInstrumentId` 把 OKX 永续 instId 的 `-SWAP`/`:SWAP` 当市场后缀剥离，避免目录 raw `BTC-USDT-SWAP` 被拼成 `BTCUSDTSWAP-PERP.OKX`。改这块时别再引入第二套交易所开关
- **Worker 归属不能只看 DB 状态或 PID（2026-12-13）**：Worker 是后端进程内线程，PID 是后端进程 PID；多后端共用 SQLite/数据目录时，启动扫描必须先取得 `data/worker_locks/worker_{id}.lock`，拿不到就说明仍有存活 Owner，不能把 `running` 改成 `interrupted`。启动和停止都要先过所有权检查；停止超时且 Driver 仍存活时必须保留锁，只有确认线程退出、运行条目清理或进程退出后才释放。该锁只覆盖同机同数据目录，跨主机部署需另做数据库租约
- **目标调仓/显式 Submit 的即时成交不会重新进入 `Event::Fill` 队列**：它们由 `BacktestSink` 直接撮合，只写 `fills_detail`；只监听内核事件队列会漏掉 `on_fill`。现由内核账务成交游标增量补发，游标先推进再回调，重演期只推进不通知，EOD 强平也不补发策略回调。改这条链路时必须同时验证目标调仓、显式 Submit 和重复 `tick()` 的 fill ID 去重；`FillRecord.taker_side` 是实际提交方向，不要拿交易所逐笔主动方方向替换。
- **列表行收起后 `.ant-table-expanded-row` 隐藏节点不卸载（2026-12-03 确认存量行为，非 bug）**：收起后 tbody 会残留一条 `display:none` 的 expanded-row（DOM 计数不回落），切行还会累计多条隐藏面板——antd v6 rc-motion 的 motion-first 固有实现（收起仅隐藏不卸载），旧代码同样如此（git stash 对照已证实），视觉与 aria-expanded 语义均正常、console 无错。做 DOM 断言时必须过滤 `display:none` 的 expanded-row，别把隐藏节点计数当幽灵面板 bug 上报
- **live 成交落库轮询连续 -1021 / 首启拉不到 exchangeInfo（2026-12-01 修）**：worker 启动后 `live 成交落库轮询失败` 反复报 Binance `-1021 Timestamp outside of recvWindow`（请求 URL 里的 timestamp 与日志时间差 -12min/+4.4h/-18min 震荡 → 宿主机时钟被跳变式修改，睡眠唤醒/NTP 步进；本地时钟偏差超出 recvWindow 后所有签名请求全挂，`adjustForTimeDifference` 只对齐 load_markets 一次，长跑中时钟再校正反留反向偏差）。三层修复：① `BinanceExchange` ccxt options 开 `adjustForTimeDifference`（loads 市场时校准 timeDifference）；② `LiveTradeSync` 用 `_signed_call` 包住 `fetch_my_trades`/`fetch_positions` 两处签名调用，捕 `-1021` 后 `load_time_difference()` 重校准再重试一次（只重试一次，不吞其他错误码——ccxt 对 -1021 异常类型不统一，按错误码匹配）；③ 该实例 recvWindow 放宽到 60s（切签名 timestamp 在本地生成，慢速代理链路下签名到抵达可超 10s）。**同场雷**：`LiveTradeSync` 构造 `BinanceExchange` 不带 proxy_url，是国内网络直连交易所首启拉 exchangeInfo 即被重置的根因，现经 `resolve_exchange_proxy_url` 读系统交易所代理设置（键位与 kline_factory 同口径）。验证：`tests/unit/worker/test_live_trade_sync.py` 三个 `-1021` 用例；机器时钟跳变的根因在宿主机侧（保持自动对时开启），代码层只做自愈不掉队- **共享 testnet 账户下的跨 worker 脏数据（2026-11-29 修，P0-03）**：`LiveTradeSync` 原本把账户级 `fetch_my_trades` 全部成交以 `worker_id=self.worker_id` 落库、`fetch_positions` 账户级仓位直接落行——同 API key 下多 worker 互相张冠李戴（worker 9 页面 273 条成交全是 worker 3/10 的，仓位 1.217 ETH 也是别人的）。现写入侧统一以引擎影子账本（driver.snapshot）为归属锚点：成交按 `fill_ids`（Rust 归一 `binfut:{SYM}:{trade_id}`，与 ccxt trade id 同源）过滤、仓位以 positions 净额为权威（fetch_positions 降级为富化列）；影子账本拿不到时保守跳过（None=宁漏勿脏）。注意存量数据不会自愈：修复只管新写入，历史脏行要手工清理（本例已备份 /tmp/worker9_dirty_backup_20261129_131125.json 后清空 worker 9 的 trades/orders/positions）。**改 sync 逻辑时别把 skip 分支的游标推进会去掉**，否则每轮空转重拉同一批
- **worker_8 意外停机根因链与根治（2026-11-29 修）**：现场 = 行情 WS 假活下 Rust `connect_wss` 无握手超时（SYN 黑洞挂死），user stream 看门狗 30s 击落后 Python 侧**一次 connect 失败即线程退出的规则终止**，worker 直接停机无人重启。三层修复：① Rust 层 `connect_wss` 15s 握手超时 + 行情 stream ready 门（20s fail-fast，`MARKET_STREAM_READY_TIMEOUT`）+ 重连超限不再放弃（升级日志，binance/okx 同步）；② Python 层 `_driver_live_thread_main` 改监督循环（快速重试 → 慢退避自愈 → 连败 5 轮熔断落 error），journal 归档路径与 resume 守卫语义不变；③ 监护线程 10s 兜底扫描死驱动线程。改监督循环时注意熔断计数与 auto-recover 交互：守卫拒绝（账务处置）不计连败，别把恢复路径的拒绝误当网络故障
- **`resume_auto_recovery.py` 曾藏 Python2 语法 `except OSError, json.JSONDecodeError:`（2026-11-29 修）**：与 `/ws/worker` 那条同型的历史雷——该文件被执行到 import 即炸，worker 包全量失效。修此类「莫名 import 失败」时先 `ast.parse` 全包扫一遍 Python2 遗留语法
- **pytest 曾把 FakeLiveDriver 假日志写进生产 worker_{id}.log（2026-11-28 修）**：`worker/log_utils.py` 的 per-worker 路径按 `__file__` 写死在 `backend/logs/worker/`，pytest 同根运行时 `test_rule_live_driver`（worker_id=7）等驱动线程测试会把「实盘 tick 循环启动 / 'FakeLiveDriver' object has no attribute 'snapshot' / 策略已停止」成批追加进生产日志——日志面板看起来像 worker 从 10-28 起一直启动失败，实为测试噪音（真实故障另有其因，如旧 .so GIL 冻结）。现已由 `tests/conftest.py` 的 autouse fixture `_isolate_worker_log_files` 把所有 per-worker 日志重定向到 pytest 临时目录；**测试里要断言 worker 日志文件时必须经 `log_utils._worker_log_file_path()` 动态取路径**（from-import 会绑死原函数对象绕过 monkeypatch）。历史混写文件已归档至 `backend/logs/worker/archive/worker_7.log.test-pollution-archived-20261128`
- **live resume 守卫拒绝时的自动恢复（2026-11-28）**：worker_3 实盘重启曾触发 Rust resume_guard 拒绝（venue 宕机期间成交 4 笔、journal 漏记，现金差≈手续费+资金费）。人工归档是正解但每次都要手点，已在 `_driver_live_thread_main` 挂钩自动恢复：归档 → fresh start（adopt）。注意守卫拒绝错误的前缀「恢复守卫拒绝继续交易」是 Rust 接口契约（axon_quant 有测试锁定），改前缀必须两侧同步
- **创建/编辑 Worker 弹窗「策略参数」已移到「交易配置」之后（2026-11-28）**：按标的「覆盖参数」依赖已选标的，原「策略参数在前、交易配置在后」的顺序对用户是倒的；两弹窗现统一为 交易配置 → 策略参数 → 资金配置（→ 价格计划自检/风控）。验证时按此顺序断言分区位置
- **Worker 多标的已从「只跑首标的」改为「逐标的独立实例」（2026-11-28 行为修正）**：此前 `_assemble_rule_paper_driver` / `start_crypto_live` 只把策略挂到 `symbols[0]`（其余标的只拉行情不出决策）；现按标的一一 `add_strategy`（指标窗口/持仓状态隔离，共享账户与统一风控，资金/风控参数取公共值）。验证多标的行为时别再用旧口径（「只首标的成交」）当预期。RL 策略例外：仍只挂首标的（启动日志 warning + 前端提示），按标的执行在路线图
- **按标的参数覆盖的存储与合并（2026-12-05 身份迁移）**：`worker.config.strategy_params_by_instrument` 的键是完整 `instrument_id`（`BTCUSDT.BINANCE`，永续为 `BTCUSDT-PERP.BINANCE`）；合并序 = 策略默认值 < 公共 `strategy_params` < 标的覆盖，`None/''` 视同未覆盖；唯一合并出口 `strategy/param_resolver.py`（预览、启动加载、价格计划固化、回测共用），**不要在前端或别处再写一套合并逻辑**。旧 `strategy_params_by_symbol` / `params_by_symbol` 不再作为新请求字段，历史配置由显式迁移器处理，缺 venue 时不会默认 BINANCE
- **Worker 市场契约已切三元组（2026-12-07）**：`trading_config` 只接受 `asset_class / venue / instrument_class / trading_mode`，旧 `exchange / market_type` 因 `extra="forbid"` 直接 422；前端创建/编辑/详情/启动确认都读新字段。历史配置必须跑 `collector/scripts/migrate_worker_configs.py`（先 dry-run、备份 DB），`margin`/未知 Venue/股票/期货写成 `migration_status=unresolved`，编辑页强制用户重选，不能自动猜 BINANCE 或永续。
- **paper 只接受永续完整 ID（2026-12-06 修）**：paper 行情泵固定请求 Binance USDT-M fapi，不能用 `futures=False` 把永续行情喂给现货账务。装配时任何非 `-PERP` ID 都在构造驱动前明确拒绝（spot 与 perp 混合也拒绝）。历史 paper 配置的 `market_type=spot` 只是旧表单默认值，JSON/Alembic 迁移按既有 fapi 语义把旧 raw 转成 `BTCUSDT-PERP.BINANCE`；live spot 不做此转换。验证历史 paper 迁移、perp 启动、普通/混合 spot 拒绝。
- **`update_worker` 的 config 曾整体替换清掉参数（2026-11-28 修）**：编辑弹窗只提交部分 config 键（initial_capital 等），整体替换会把创建时写入的 `strategy_params` / `strategy_params_by_instrument` 清空。现 config 字段改为「读现有 + update」合并写（与 update_worker_config 同口径）；改这块时别退回整体替换
- **`PUT /workers/{id}/strategy/parameters` 曾写快照表导致编辑参数不生效（2026-11-28 修）**：旧实现写 `worker_parameters` 表，而启动链路只读 `config.strategy_params`——编辑保存的参数永远不生效。现写入 config.strategy_params（启动事实源），旧表仅作只读 fallback；新增 `GET/PUT /workers/{id}/strategy/param-overrides` 管按标的覆盖（PUT 整体替换、键服务端规范化）
- **grid 的 lower/upper 不能再加数值缺省（2026-11-27）**：D2 要求未配置区间时由参考价 ±20% 推导，但策略代码/模板里一旦写出 `get_param("lower", 60000.0)` 这类数值缺省，AST 会把 60000/70000 登记成参数 default，`preview_price_plan` 的注册表默认值合并与创建表单初值都会把它当「显式配置」——任何标的的档位都停在 60k-70k，切标的重算（D2）静默失效。现两处 grid 均为无默认读取（default=null，表单渲染成空文本框，填数字即显式区间）；存量 DB 策略参数用 `POST /api/v1/strategy/grid/reparse` 刷成新 AST 口径（本机已执行）。详见 `strategy-worker.md` W34 与 MANIFEST klines 行
- **多标的启动 `ref_prices` 的值允许 null（2026-11-27）**：启动确认弹窗对 worker 全量标的取价，取不到的标的按 `{instrument_id: null}` 上报（后端 Partial 固化为 pending）。schema 若写成 `dict[str, float]` 会在 Pydantic 校验层直接 422，把「某标的取价失败」升级成「整个 worker 启不了」——契约是 `dict[str, float | None]`，回归见 `test_start_accepts_ref_prices_with_null_values`
- **klinecharts v10 没有 `applyNewData`，自定义 indicator 的 draw 回调签名也和 v9 示例不同（2026-11-27）**：`PricePlanKlineChart` 走 v10 裸实例——数据注入用 `chart.setDataLoader({ getBars })`（内部触发 resetData），坐标换算用 `yAxis.convertToPixel(price)`，draw 形参是 `{ ctx, chart, bounding, yAxis }`（不是 v9 的 `dataObj`）；`draw` 返回 true 跳过默认 figure 绘制。网上/旧代码里的 v9 写法（`applyNewData`、`dataObj`、`valueToY`）在这套依赖上直接不生效，改图前先读组件头注释与 `node_modules/klinecharts/dist/index.d.ts`。另：draw 回调拿不到业务数据，档位快照按 `chart.id` 存模块级 Map，多图实例（创建弹窗/启动确认/详情页）并存时不会串档
- **价格计划固化快照是 v2 按标的多份（2026-12-05 键迁移）**：`worker.config.price_plan` 的 `plans` 以完整 `instrument_id` 为键，entry 内也写 `instrument_id`（pending 占位同样如此）；读取端兼容迁移前的 v1 单份结构：无 `plans` 时按 worker 首个完整 ID 对齐。启动请求用 `ref_prices` map（旧 `ref_price` 数字仅用于读取历史请求/配置，只锚首标的）；`GET /workers/{id}/plan?instrument_id=` 按完整 ID 取，响应带 `instrument_ids` 列表给详情页 chips。手工造数据/断言时别再写裸 `symbol` 键，否则无法与 worker 身份对应
- **i18n 语言包是仓库根 `i18n/*.json` 的平铺带点键（2026-11-27）**：不是嵌套对象、也不在 `frontend/` 下（`frontend/src/i18n/config.ts` 里 `../../../i18n/*.json` 导入）。K 线周期文案键是 `period_1m…period_1d`（顶层，无 `pricePlan.` 前缀），价格计划相关新键才用 `pricePlan.*`；新增文案两份 json 同步补，硬编码中文会被 pre-commit 的 i18n 审计拦
- **预览接口对 params={} 500，创建弹窗「价格计划预览失败」（2026-11-27 修）**：`preview_price_plan` 平铺注册表默认值时不区分 `default=None` 的项（如 grid 的 `position_limit`——AST 提取不到 `self.config.xxx` 字面量），键存在但值为 None 顶掉公式函数 `params.get(k, default)` 的兜底常量，`float(None)` 直接 500；前端 `extractPreviewError` 拿不到 code/message 只能显示兜底文案。自动预览恒传 `{}`，所以弹窗里必现；worker 启动固化同走此函数、同样炸（静默落 pending 占位）。现平铺跳过 None default，公式函数兜底常量生效（回归：`test_preview_empty_params_uses_formula_fallbacks`）。**给策略新增 price_plan 参数时，若注册表提取不到字面量 default，确认公式函数里有兜底常量，别依赖「params 里一定有值」**
- **`apiRequest.get(url, params)` 第二参就是查询参数本体，不能再包 `{ params }`（2026-11-26 修）**：`apiRequest.get` 内部实现是 `api.get(url, { params, ...config })`，包装层再写 `apiRequest.get(url, { params })` 会把真参数嵌进 `params[...]` 键——FastAPI 只认 `?status=OPEN`，嵌套键全部静默丢失、接口白跑（表现为「当前委托 (40)」假计数：status 没上车，返回的是全量表）。曾同病 5 处（`strategy/positions`、`strategy/orders`、`logs/recent`、`stats/trade-history-chart` 的 days、`stats/trading-summary`），全部直传修复。**新增 API 包装函数时 grep 一遍 `apiRequest.get([^)]*{ params` 确认没有重包**
- **「交易」tab 是币安式四页签，旧的单张合并表已退役（2026-11-26）**：页签= 仓位/当前委托/历史委托/历史成交，各自独立加载（勾总是 fetchActive(subTab) 只刷当前页签）。「仓位」数据源 = `worker_positions`（live/testnet 由 `LiveTradeSync.sync_positions` 交易所对账落库，见 P1-11 条目；paper 引擎快照）。**HMR 改造期间页签激活态/计数会错乱（React Fast Refresh 状态槽重排），验证默认页签必须整页 reload 后再看**——曾据此误判"默认激活非仓位"和"当前委托 40 条"，干净加载后均为正确值
- **live/testnet「当前持仓」以本 worker 影子账本为归属，不是本地成交推导（2026-11-29 修正归属口径）**：详情页持仓曾从 `worker_trades` 未配对 fill 净额推导，live 跨重启聚合出幻影持仓；共享账户下又曾直接使用账户级 `fetch_positions`，把其他 worker 的仓位写进当前 worker。现 `LiveTradeSync.sync_positions` 每 10s 以 driver snapshot 的 `positions` 净额为唯一归属（None=本轮跳过，{}=确认无仓并收口 CLOSED），`fetch_positions` 仅富化开仓价、标记价、杠杆、两平价和强平价，账户共享时这些展示值仍是近似。`GET /workers/{id}/strategy/positions` 对 non-paper worker **不退回成交推导**（表空显示「暂无持仓数据」）。driver connect 失败时同步线程不启动，持仓显示空应先看 worker 日志
- **raw 与 instrument_id 不能混写，同 raw 多身份拒绝启动（2026-12-06）**：API/DB/前端使用 `BTCUSDT.BINANCE`、`BTCUSDT-PERP.BINANCE`，签名 REST 请求与回报匹配只用 raw `BTCUSDT`。`LiveTradeSync` 启动时经 `raw_instrument_map` 检查歧义；同一 raw 同时对应现货/永续或跨 venue 多个 ID 时直接报错，不能靠字典顺序猜。当前 Rust `PositionUpdate` 不带 venue，因此这不等于支持跨 venue 同 raw 的实时事件归属；回归见 `test_duplicate_raw_symbol_identity_is_rejected`
- **`ExpandableCardGrid` 的 `renderExpanded` 参数是「该行末卡」而非「被点卡」**：组件按 `data-qc-card` 定位到被点卡的视觉行，把面板插在该行最后一张卡之后，回调却传的是那个末卡 item。直接写 `renderExpanded={(w) => renderExpanded(w)}` 会在同排非末卡展开时显示别人的详情（列表/卡片文字比对会抓出来）。本页按 `expandedId` 反查真正的 worker 再渲染（见 `renderCardView`）；其他页面复用该组件时同样要自查
- **失败原因已随列表返回（2026-11-26 修）**：此前 `GET /workers` 不带 `error_message`，异常行要展开时单查详情接口补——重启失败后首屏看不到原因、进详情再返回才有。现列表项直接带 `_error_message`（来自 state_manager 快照），展开即显；前端旧的"展开时单查 GET /workers/{id}"逻辑已删
- **30 秒自动刷新会盖遮罩（2026-11-28 修）**：列表页定时器与启停/重启后的延迟刷新曾共用 `fetchWorkers` 的全局 loading，遮罩期间点击不生效（单 worker 重启会遮整个页面）。现 `fetchWorkers(params, silent)` 支持静默刷新：30s 轮询与启动(+2s)/停止(+1s)/重启(+3s) 的延迟刷新都走 silent，整页 Spin 只留给显式操作（初始加载/手动刷新/优化触发）；重启另补行级 loading（W40）。若再见到操作单个 worker 遮整页，先查是不是有人把延迟刷新改回了非 silent
- **重启是异步的，别用请求块断言状态（2026-11-26 修）**：`POST /{id}/lifecycle/restart` 曾在请求协程里 `_wait_for_terminal_state(15s)` 等 stop 收敛，前端转圈 15s+。现在接口只入队 stop 即返（实测按钮 550ms 恢复），stop 收敛+start 由后台线程接力，失败会 transition(error)。验证状态终态要轮询列表（stopping→starting→running/error），demo 环境下 martingale 可能因"user data stream 30s 未建立"进 error——那是环境/策略问题，不是重启链路 bug
- **interrupted 残留状态曾导致重启报「不允许停止」（2026-11-28 修）**：进程重启收口后状态缓存停留 interrupted，而转换表 INTERRUPTED 出边缺 STOPPING，停止/重启被拒且缓存永不自愈。现补边后走 interrupted→stopping→stopped 正常链路，重启链路通；日志里stopping→stopping、stopped→stopped 的「非法状态转换」warning 是幂等重入，无害
- **一级列表页不要加返回箭头**（2026-11-25）：`/strategy-worker` 列表页头曾带 `onBack → /home`（形制抄 demo 956），用户裁定删除——demo 的「← 返回首页」是原型演示形制，一级页（/home /chart /strategy-management …）都不带返回箭头，列表页带一个反而页头几何不一致。**只给详情页用 PageContainer 的 `onBack`**（如 `/strategy-worker/:id` W2），列表页新增时别顺手传 `onBack`
- **行内展开单键且会被筛选清掉**：搜索/状态筛选/翻页都会自动收起面板（面板与其行否则会失联）；30 秒自动重拉**不会**收起面板，但 `error_message` 只在展开瞬间单查一次，刷新后的新原因要重新展开才看得到
- **「创建/编辑 Worker」弹窗不归本页样式门禁**：两个 Modal 的表单交互属创建链路（W3），chrome 已挂 `qc-modal + qc-form`；若表单字段校验文案报错，先查 store 与 API 再怀疑样式收口
- **不存在的 workerId 会永久转圈**：详情页在找不到 worker 时整页渲染加载态（`if (!currentWorker) return <Spin>`），既没有 404 也没有「返回列表」入口。用错/已删除的 id 打开只会一直转，先用 `/strategy-worker` 确认 id 再断言，别把它记成"页面卡住"的新 bug
- **「最后更新时间」不是数据时间**：详情页头部该文案由本地 60 秒计时器驱动，接口没返回 `updated_at` 时会显示"几秒前"这类假新鲜度，不要拿它判断数据是否在刷新
- **多路轮询叠加**：交易页签 3 秒、风控页签 30 秒、列表页 30 秒，切换页签会重新拉一次（按 active 触发）。连续快速切页签时表格可能短暂显示上一版数据（请求竞态），以最后一次响应为准再断言
- **SSE 日志流经反代**：日志页签与日志弹窗走 `/api/v1/workers/<id>/monitoring/logs/stream`，打包预览的 `/api` 反代若缓冲 SSE，会显示「⚠ 日志流已断开」或日志不滚动——先查反代/网络，属环境类
- **旧 hash 会改写 URL**：打开 `#performance` 等旧 hash 会 toast 提示并 `replaceState` 成 `#overview`，脚本若监听 URL 变化会误判成"多跳了一次导航"
- **分享弹窗会写数据**：`POST /api/v1/workers/<id>/share` 真实生成 token 并落库，L1/L2 默认只验证弹窗打开，不点「生成链接」
- **带密钥调用已全量弃用 ccxt、走 Rust 签名直连（2026-11-29 计划 / 12-01 落地）**：live 成交落库轮询、仓位富化、周期对账、归档前自动撤单、资金费流水、账户总览快照的签名请求全部经 `SignedBinanceAdapter`（`exchange/axon_exchange_adapter.py`），HMAC 签名与 -1021 时钟自愈封在 Rust 进程内（`signed_request`：connect 校准 + 命中重同步重试），`api_secret` 不落 Python。契约踩雷点：① 签名 REST 的 symbol 一律传交易所 raw 代码（如 `BTCUSDT`），API/DB 的完整身份是 `BTCUSDT-PERP.BINANCE`；带 `:USDT` 结算后缀的 ccxt 形态不是合法输入；② 影子账本 fill_id 锚点用 Rust 归一串 `binfut:BTCUSDT:{trade_id}` 直接集合比对，不是裸数字 id；③ Rust dict 字段名与 ccxt 不同（`UserTrade.qty/quote_qty/time_ms`、`Position.side` 为 Buy/Sell 且 quantity 是绝对值、`OpenOrder.status` 为币安原生大写 NEW/FILLED/CANCELED），读侧改造照 `tests/unit/worker/test_live_trade_sync.py` 的样本字典取字段；④ `-1021` 不再是 Python 关注点——旧的 adjustForTimeDifference/load_time_difference/recvWindow 三层 ccxt 自愈已随 `LiveTradeSync._signed_call` 删除，测试口径从「断言自愈重试」变为「签名通道异常原样上抛、驱动线程监督循环兜底」；⑤ 保证金比率/维持保证金引擎未透出（前端恒「—」/0，W31/S41 已同步改口径）；⑥ 公共行情（K 线下载、交易对同步、fetch_tickers 估值、OKX 下载器）仍保留 ccxt，别顺手全删。退役落点：`BinanceExchange.get_balance/fetch_funding_fees` 与 `BaseExchange` 对应抽象方法已删，回滚 = git revert 不留垫片
- **删除 worker 不可撤销**：无回收站，只有确认框；验证删除只允许对 `zz_test_probe_worker` 执行，并当场 teardown
- **详情页不提供「暂停/继续」**：后端 `backend/worker/routes.py` 的 lifecycle 只有 start/stop/restart，`agentApi.pauseAgent`/`resumeAgent` 是死代码；加按钮会 404。要补必须先加真实 pause/resume 路由与泵线程语义，别只接前端
- **`/ws/worker` 现要求认证**（2026-11-25）：握手 token 走 query 参数（WS 无法带 Authorization 头），失败时 accept 后以 4401 关闭；dev/desktop 本地豁免认证是预期。另：该文件曾有 Python2 语法 `except TypeError, ValueError,` 导致整个后端 import 失败——见到 `SyntaxError: multiple exception types` 优先确认此处无回归
