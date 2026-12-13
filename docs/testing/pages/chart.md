# 行情图表（/chart）

## 前置
- 环境与 token 注入见 `../README.md` 第一节；本页在 `AuthGuard` 内，必须先注入 token
- 组件：`frontend/src/pages/chart/ChartPage.tsx` + 共享图表壳 `frontend/src/components/chart/ChartShell.tsx`（K 线渲染依赖 klinecharts）
- 数据依赖：`GET /api/v1/data/klines`（默认品种 `BTCUSDT`、周期 `1h`、limit 500）。**K 线为空不影响 L1**——L1 只断言页面骨架与图表容器渲染
- 实时行情（引擎启动 + 交易所连接）是外部依赖，标"按需"；L1 不断言数据推进
- 图表偏好（品种/周期/指标参数/盘口面板）存后端 `config` 的 `uiPrefs`，沿用旧数据目录时页面会恢复到上次品种，属正常

## 验证项

| # | 操作 | 预期（可观测信号） | 层级 |
|---|---|---|---|
| C1 | 注入 token 后打开 `/chart` | 页面按 §5 page-head + `.qc-card` 收口：页头标题「行情图表」16px/650、mono 11px 副标展示真值（`币安 USD-M · 数据模式 <realtime\|cache>`）、右侧动作区**只有现价块、没有任何按钮**（`切换品种`/`刷新` 已移除，与 demo `#view-charts` 的 `.page-actions.px-box` 同构）；图表装在单张 radius 10 卡内；品种名可见（全新数据目录为 `BTC/USDT`，沿用旧目录则为上次保存的品种）；周期条（antd Segmented）出现 `1m` `5m` `15m` `30m` `1H` `4H` `1D` `1W` `2H` `1M` `1Y`，内钮高 24px；工具栏文本 `指标` `信号提醒` `时区` `设置` `截图` `全屏` 可见；URL 保持 `/chart` | L1 |
| C1a | 页头右侧观察现价块（K 线数据 ≥2 根时出现） | 现价块独占页头右侧动作区、右边界与页头右边界对齐（无按钮占位、不加右外边距）。**单行基线式**：小字 tag「品种 · MM-DD HH:mm UTC 收盘」+ 价格 24px/650 mono（demo 22px 基础上经用户确认加大一档，行内字号勿再改小）+ 涨跌 chip 同一基线一行（块高 ~29px，head 高度仍与全站 44px 一致；两行形制已废——它会把 `qc-page-head` 撑到比其他页高）。价格与 `GET /api/v1/data/klines` 最后一根 close 一致（千分位）；涨跌 chip = 末根 close/前一根 close − 1，保留两位小数带符号（正数带 `+`）；涨绿跌红（涨/跌时价格同行染色，0.00% 为中性浅灰 chip 且价格不染色）；tag 时间与最后一根 bar 时间戳的 UTC 时间一致；数据不足 2 根时整块不出现（无占位符）；切周期（如 1H→4H）后价格/涨跌/tag 时间随新数据更新、无旧值残留；<768px 时现价块换行排到标题下方且右对齐，页面无横向溢出；亮暗两主题下颜色均随 token 换挡、无写死色值 | L1 |
| C2 | 页面加载完成后查 network | `GET /api/v1/data/klines` 返回 200（查询参数含 `symbol`、`interval`、`limit=500`）；`GET /api/v1/realtime/config` 已发出（返回 200 或失败，失败只落控制台，不阻塞渲染） | L1 |
| C3 | 观察图表绘图区 | 图表区域内渲染出绘图元素（canvas/SVG 节点）；有数据时可见价格与时间刻度，无数据允许空白；页面**无**`加载K线数据失败`错误提示。K 线为空导致的空白不算失败，如实记录"无数据" | L1 |
| C3a | 亮暗主题各开一次 `/chart`（页头右上主题切换） | 蜡烛涨跌实体的画布像素取自 palette 槽位（亮：涨 `#26A69A` 跌 `#EF5350`；暗：涨 `#52c7b8` 跌 `#ff8a80`，柱边/影线同值）；`candle_up_stroke`/`ohlc` 类型下边框影线也应随主题换挡，不残留 klinecharts 库默认色 `#2DC08E`/`#F92855`；网格线为 `--bd` 系 alpha 色。取色可用 canvas `getImageData` 采样，不要求截图 | L1 |
| C4 | 点周期条 `1D` | Segmented 选中态切到 `1D` 并重发 `GET /api/v1/data/klines`（`interval=1d`）；图表不残留上一周期形态（回归哨：切换竞态）；缩放/平移后画布仍正常渲染（不白屏） | L2 |
| C5 | 点图表顶栏品种名（如 `BTC/USDT`） | 弹出品种搜索弹窗（页头已无「切换品种」钮，切品种的入口只有顶栏品种名与图表内交互）：标题`搜索品种`、输入框占位`输入品种代码或名称`；`GET /api/v1/data/products` 返回 200，有结果则列出品种条目，无结果显示`未找到匹配的商品` | L2 |
| C6 | 点工具栏 `设置` | 弹出`图表设置`弹窗：含`恢复默认`按钮与`蜡烛图类型`等设置项，可关闭且不报错 | L2 |
| C6a | 全新配置（后端 config 无 `orderbook` 键，或点「恢复默认」后）打开`设置` | `成交流水` 开关**默认关闭**（`ORDERBOOK_DEFAULTS.tradeTape = false`），且因订单簿面板默认开启而可正常点开；打开后右栏出现成交流水、关闭后消失；已持久化过 `orderbook` 偏好的账号保留其上次选择（默认值只对未保存过的账号生效） | L2 |
| C7 | 点工具 `截图` | 弹出截图预览弹窗并展示当前图表截图；关闭后页面正常 | L2 |
| C8 | 点实时开关（播放/暂停图标按钮，无文本） | 触发 `GET /api/v1/realtime/status`；引擎未运行则依次 `POST /api/v1/realtime/start`、`POST /api/v1/realtime/connect`；按钮进入运行态。K 线随推送更新需交易所连通 —— 失败（无代理/无网络）不算页面缺陷，如实记录 | 按需（交易所实时探测） |
| C9 | 在设置里打开订单簿面板 | 右栏出现订单簿/成交流水；买卖价色 = `--qc-success`/`--qc-error` 实测 rgb（亮 `rgb(26,127,55)`/`rgb(209,36,47)`，暗色为对应 token 换挡值），不再出现硬编码灰 `#6a737d` 计量列。依赖 `depth`/`trades` 推送，未连通时面板为空态 —— 属外部依赖，不判失败 | 按需（交易所实时探测） |
| C10 | 观察图卡正下方 OHLC 联动条 | 出现一行「时间 UTC · O H L C · 涨跌% · 量」，默认显示末根 bar；十字光标移入图区并移动时数值随 hover bar 变化，移出图区恢复末根；无数据时整条不渲染（不留空壳）。O/H/L/C 为 mono 右对齐；涨/跌/平分别按 `--qc-success` / `--qc-error` / 不染色；量按 compact 记法（如 `1.2K`）。宽度 <1280 隐藏「量」段，<768 只留「时间 · C · 涨跌」 | L2 |
| C11 | 观察图卡顶栏常驻 MA 图例 | 工具图标右侧出现图例 chips（每枚 10×2 线色块 + 线名），颜色与图内实际线色一致；默认只开 VOL 副图时整区不渲染；`/data-management/market-replay` 回放页默认无叠加均线，同样不出现该图例 | L2 |
| C12 | 工具栏「信号提醒」→「新建提醒」弹窗的标的区 | 不再是裸 symbol 输入框，改为两段：上面市场三元组（资产类型 / 交易所 / 合约类型，走 `MarketSelectionFields feature="alert"`；只有加密 × BINANCE/OKX × 现货/永续可选，股票/期货置灰并给出 `market_reason_alert_asset_class_not_supported` 文案），下面「标的」为统一身份下拉 `InstrumentSelect`（紧凑 raw 显示为 `BTCUSDT.BINANCE`，可搜索）；默认值取图表当前品种 + 系统交易所 + 现货（图表 `BTC/USDT` → `BTCUSDT.BINANCE`）；改交易所或合约类型会**清空已选标的**（防旧身份残留）；`GET /api/v1/data/products` 不再被调用 | L2 |
| C12a | 在弹窗里选 `OKX` + `永续` + 标的 `BTCUSDT-PERP.OKX` 后点保存 | 保存后列表「标的」列显示 `BTCUSDT-PERP.OKX · <周期>` 且**无**「待迁移」标；请求体只有 `instrument_id`（`POST /api/v1/indicators/alerts`，body 里出现 `symbol`/`market_type`/`crypto_type` 会被 422 拒绝）；点「测试发送」时后端按 OKX 永续取行情（ccxt okx + `BTC/USDT:USDT`），不是 Binance 现货价 | L2 |
| C12b | 存量规则（改造前创建、`instrument_id` 为 NULL）的展示与迁移 | 「标的」列回退派生 `symbol`（如 `BTCUSDT · 1h`）可读，右侧带黄色「待迁移」标，hover 提示旧规则仍按 Binance 现货评估；规则只支持删除后按新标的重建（无编辑入口），重建后「待迁移」标消失 | L2 |
| C13 | 周期条收不下时的横滑收口：缩窄浏览器窗口（或开着订单簿面板挤压图卡宽），使顶部工具栏放不下全部 11 个周期 | 「指标」前的最后一个周期钮被截断一半（可视化的可滑动提示，非 bug）；在周期条上横向滚动可见 2H/1M/1Y；周期条与「指标」及后续工具钮**不重叠**（devtools `elementFromPoint` 打在 fx 钮左缘应命中 `item tools` 而非周期钮）；6 个工具钮完整不挤压 | L2 |
| C15 | 开启回放/成交标记（既有 signalTag）与计划线共存 + 切周期/品种 | 两类 overlay 同时存在互不清除；切品种后计划线按新品种末根收盘价重画（preview 重发），切周期线端点延伸到新区间；全程无 console error | L2 |
| C16 | 打开「指标」编辑器，对含 `df['ma'] = df['close'].rolling(5).mean()` 的草稿点预览；再保存一条 SMA 提醒并点「测试发送」 | 首次预览需等待沙箱冷启动（本机约 5s），随后预览/提醒评估在毫秒级返回；plots 正常渲染、前 4 个 NaN 显示为空；后端无 `Future attached to a different loop`，重复预览不会每次多出一个常驻 runner，异常退出后能自动重启。Linux 自托管若未安装 `bubblewrap`，预览应明确提示缺少 `bwrap`，不得静默执行用户代码 | L2 |
| C17 | 在预览草稿中分别执行死循环、经 `pd.io.common.os.system(...)` 的命令调用与大量 `print`（自动化回归覆盖单次 4000 万字符） | 死循环在预览超时后返回「指标执行超时」，超时只作用于用户代码、不包含首次依赖导入；命令/任意文件读取/杀父进程/网络调用被拒绝，后端进程仍存活且下一次正常预览可自动恢复；大量 `print` 不得因 stderr 管道积压造成假超时，父进程仅保留末尾 4 KiB 诊断文本 | L2 |

## 历史雷区
- **指标执行已是独立子进程，不是进程内 exec**（2026-12-13）：`indicator_sandbox_runner.py` 使用 JSON 行协议与父进程通信（禁止 pickle 反序列化），常驻复用最多 20 个任务；macOS 在 numpy/pandas 导入后启用 Seatbelt（禁网络/写文件/fork/exec/信号/非运行时目录读取；该平台 `RLIMIT_AS` 实测不可下调，别把它当内存防线），Linux 必须有 `bwrap` 并在启动时隔离 FS/PID/Network，另设 CPU/虚拟内存/FD rlimit。新增依赖若在首次任务时才延迟 import，需同步加入 runner 只读白名单；桌面冻结版走 `--indicator-sandbox` 内部入口，打包脚本已显式收集该模块并在 sidecar 自检中校验 preview 的业务成功码。不要把 `sys.executable` 直接当 Python 解释器——PyInstaller 下它是 sidecar 二进制。父进程必须持续并发读取 runner 的 stderr，不能等进程退出后再读：用户 `print` 全转发到 stderr，大量输出会触发管道反压并表现为用户代码假超时；诊断日志只保留末尾 4 KiB，避免无限占内存
- **提醒规则的标的身份已迁移到 `instrument_id`**（2026-12-08）：新建/更新只收 `instrument_id`，`symbol`/`market_type`/`crypto_type` 由后端派生——前端若再传这三个字段会被 `extra="forbid"` 打成 422。存量规则 `instrument_id IS NULL` 不自动迁移（raw 推不出 Venue，猜错会把提醒指到别的交易所），仍按 Binance 现货评估并在列表标「待迁移」；不要因为「列表看着一样」就去删这列派生字段，图表/通知深链还靠它兜底
- **蜡烛颜色断言要看全六个 bar 色**：`candle_up_stroke` / `ohlc` 类型（可在设置里切换并被 uiPrefs 记忆）下阳线实体透明、只画边框/影线。主题收口后六色（upColor/upBorderColor/upWickColor 及 down 同构）全部来自 palette 槽位；只断言 upColor 本体会漏掉边框影线的库默认色残留
- **周期偏好会被交互写回服务端**：点周期/切品种即经过 `saveUiPrefs`（800ms 防抖）落库，下次打开页面恢复上次选择。自动化探针/测试若断言「默认 1h」，先看当前选中态或先还原偏好
- **实时订阅必须先等引擎就绪**：`RealtimeToggleButton` 完成启动/连接后才置 `realtimeActive`，页面才订阅引擎频道。若测试在按钮点完后立刻断言盘口/成交，会看到"订阅失败"（仅控制台）。按需项要等状态回调，不是点击即可
- **WS 重连动态 topic 恢复已修复（2026-12-04）**：曾只靠 `wsConnected` 变化触发 ChartPage effect 重订阅，时序脱节即停在无数据态（"图表正常但右栏空"）。现 `websocketService` 维护 `activeTopics` 单一事实源，`onopen` 在队列重放后重发全部动态订阅（服务端幂等去重）。回归点：devtools 手动 kill WS 后等自动重连，盘口/成交流水应在数秒内恢复而**无需刷新页面**；断线期间退订的主题重连后不得复活
- **200 + 空数组 ≠ 加载失败**：`loadKlineData` 只在抛错时提示`加载K线数据失败`，接口返回空数组时图表静默空白。L1 判空白必须区分"请求失败"与"无种子数据"
- **品种/周期切换竞态**（已修）：并发拉取时旧响应会盖新图，现用请求序号丢弃旧响应并在切换前清空数据引用。若 C4 后仍显示切换前的形态，属该回归复发
- **现价块末根 close 会被 WS 推送超前**：C1a 的价格 = 页面内最后一根 bar 的 close；实时连通时最后一根是未收盘 bar，会被 WS 推送更新到比 `GET /data/klines`（cache 口径）快照更新的 tick，最小报价单位的差异属正常语义，不算 bug；对比时以「涨跌幅与 tag 时间自洽」为准
- **页头不再有动作钮**（2026-11-21）：`切换品种`/`刷新` 两个钮已删除，页头右侧只放现价块。切品种入口是图表顶栏的品种名（C5），数据刷新由 WS 推送 + 切品种/切周期触发（C2/C4）。**不要为了「好点」把刷新钮加回来**：现价块是页头唯一的右侧元素，右外边距也一并去掉（否则与页头右边界对不齐）
- **现价块是单行基线式，压头部的元凶是两行不是大字号**（2026-11-25，11-26 复原字号）：demo 原形「tag 行 + 22px 价格行」两行块高 ~44px，把 `qc-page-head` 撑得比其他页高——现改单行基线式（tag 10.5 + 价格 chip 同基线，head 仍 44px）。字号轨迹：22（demo）→ 16（嫌小）→ 22 复原 → **24 定稿**（用户确认再加一档，26+ 与标题比例失衡勿试）。守则：**行内字号 ≥22、不要加第二行**（任何第二行都会重新撑高头部）
- **偏好恢复会改默认品种**：挂载时读后端 `uiPrefs`，旧数据目录可能直接把品种恢复到上次的选择，C1 的 `BTC/USDT` 断言只在全新数据目录成立
- **自动连接失败是静默的**：`realtime_enabled=true` 时页面挂载 1s 后自动启动引擎并连交易所，失败只 `console.error`。打包链路无系统代理，交易所不通很常见，页面骨架仍应完好
- **OHLC 条时间必须与页头现价块同源**：两处都用 `formatUtcBarTime`（`components/chart/chartConstants.ts`），不要各写一套格式化；时间戳取 `bar.timestamp`（UTC）
- **不要照 demo 字面复刻 MA7/MA14**：现网 `sma` 是单 `length` 参数（默认 MA20），图例按「活跃指标的每条真实线」渲染；写死 MA7/MA14 会与图内线色/线名不一致
- **指标接口已加 router 级认证**（2026-11-25）：`/api/v1/indicators/*` 整组（含 `/ai-generate`）需登录态，匿名调用返回 401 是预期防护——此前 `/ai-generate` 可匿名触发 LLM 消耗配额；`/ai-generate` 同时迁移到 `fastapi.sse.EventSourceResponse`（自带 15s 心跳注释帧）
- **`/ws`、`/ws/task` 现要求认证**（2026-11-25）：WS 握手无法带 Authorization 头，token 走 query 参数 `?token=`；认证失败时服务端 accept 后以 4401 关闭。前端直连见到 4401 先查 token 是否携带，别当后端崩溃排查
- **周期条横滑是全宽默认行为，不是窄屏专属**（2026-11-25 修复）：`.chart-period-bar .period-strip` 的 `overflow-x: auto` 在基础规则里。periods 平铺 11 项后（`chartConstants.ts` `PERIOD_BAR_ITEMS`，2H/1M/1Y 一并铺开），右侧订单簿面板挤压或窗口收窄会让容器收缩——若把横滑只留在窄屏媒体查询里，宽屏下溢出周期钮会**直接画到「指标」等工具钮上**（`overflow: visible` 溢出，真实覆盖点击区）。最后一个周期钮被截断一半是刻意的滑动提示，别当缺陷修
