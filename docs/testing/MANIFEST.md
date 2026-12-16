<!-- 页面清单 = check-coverage.mjs 的对账基准。路由列必须与路由表字面量一致（参数路由折叠为无参形式；重定向路由不单列）。
     状态：✅ 已有文档｜⏳ 文档待补（不阻塞闸门，但 L2 覆盖前不得宣称该区域已验证） -->
# 功能区 → 验证文档索引

| 路由 | 功能区 | 文档 | 状态 | 层级 | 种子/前置 |
|---|---|---|---|---|---|
| —（无独立路由，挂任意已登录页） | 全站通用 chrome：toast / notification | `pages/common.md` | ✅ | L1 | 任一已登录页 |
| `/login` | 登录注册 | `pages/login.md` | ✅ | L1+L2 | 无（守卫外；真实登录见文档 A4 条件式） |
| `/home` | 首页看板 | `pages/home.md` | ✅ | L1 | token 注入 |
| `/chart` | 行情图表 | `pages/chart.md` | ✅ | L1+L2 | token 注入；实时行情按需 |
| `/strategy-worker` `/strategy-worker/:workerId` | 策略任务/运行中策略 | `pages/strategy-worker.md` | ✅ | L1+L2 | token 注入；创建 worker 需策略库非空 |
| `/strategy-management` | 策略管理列表 | `pages/strategy-management.md` | ✅ | L1+L2 | token 注入 |
| `/strategy-editor` `/strategy-editor/:strategyName` | 策略编辑器 + AI 生成 | `pages/strategy-editor.md` | ✅ | L1+L2 | token 注入 |
| `/backtest` `/backtest/config` | 回测中心 | `pages/backtest.md` | ✅ | L1+L2 | token 注入；详情/回放需有效 backtestId |
| `/backtest/detail/:backtestId` `/backtest/replay/:backtestId` | 回测详情/回放 | `pages/backtest.md` | ✅ | L2 | 同上 |
| `GET /api/v1/jobs/queue`（后端 API，无独立前端页） | 作业池队列观测 | `pages/backtest.md`（B29-B30） | ✅ | L1 | token 注入；B30 需真实发起一次回测 |
| `/model-hub` | 模型中心 | `pages/model-hub.md` | ✅ | L1+L2 | token 注入；有数据分支需 `$DATA_DIR/models/*.zip` |
| `/factor-analysis` | 因子分析 | `pages/factor-analysis.md` | ✅ | L1+L2 | token 注入 |
| `/research` `/research/:id` | 策略研究 | `pages/research.md` | ✅ | L1+L2 | token 注入 |
| `/notifications` | 消息中心 | `pages/notifications.md` | ✅ | L1+L2 | token 注入；非空态种子靠业务事件/任务终态；任务过滤与跳转见 N12-N15 |
| `/model-management` | 模型管理（演示壳） | `pages/model-management.md` | ✅ | L1+L2 | token 注入；仅 URL 直达（无菜单入口） |
| `/data-management` `/data-management/market-replay` | 数据管理（加密 / 股票 / 期货三类别；期货六所采集 / 质量 / 归档 / 主力连续见 D41-D49；P1 商品期货脏点容忍 / CZCE 到期日兜底 / 商品期货回测见 D50-D52） | `pages/data-management.md` | ✅ | L1+L2 | token 注入；期货页签需先导入 `futures_instruments` 目录；D50-D52 验收需真实网络（akshare） |
| `/setting` `/setting/account` `/setting/general` `/setting/env` `/setting/exchange` `/setting/exchange-account` `/setting/notifications` `/setting/model` `/setting/agentTokens` `/setting/info` `/setting/plugins` `/setting/desktop-backend` | 设置页群（11 子页；exchange-account 为账户总览设计 Demo，mock 数据） | `pages/settings.md` | ✅ | L1+L2 | token 注入；AI 提供商配置是全站 L2 的种子 |
| `/agent` | 智能体工作台（`?tab=` 八视图） | `pages/agent.md` | ✅ | L1+L2 | token 注入；真实 LLM 任务按需 |
| 插件注册的动态路由（`pluginRegistry`） | 插件动态菜单/页面、加载失败与卸载清理 | `pages/settings.md`（P1-P5） | ✅ | L1 + 条件式 L2 | 默认无启用插件；P4-P5 仅用自建测试插件，不启用来源不明的第三方代码 |
| `POST /api/v1/strategies/preview`（后端 API，无独立前端页） | 价格计划预览 | `pages/strategy-worker.md`（W32-W34；另见 chart C14 / backtest B34。编辑器 tab 已于 2026-11-27 移除） | ✅ | L1 | token 注入；需实现 price_plan 协议的策略 |
| `GET /api/v1/marketdata/price`（后端 API，无独立前端页） | 实时参考价：价格计划自动预览取价通道（binance 公共 ticker 回源，30s 只缓存成功结果） | `pages/strategy-worker.md`（W32/W34） | ✅ | L1 | 仅实时数据无降级（502 如实暴露）；未支持交易所/市场类型 400 |
| `GET /api/v1/marketdata/klines`（后端 API，无独立前端页） | 真实K线：价格计划预览回源（binance 公共 REST，spot/margin → api / futures → fapi；interval 白名单，limit 1-500 缺省 120；无缓存） | `pages/strategy-worker.md`（W32/W34/W35/W37） | ✅ | L1 | 回源失败 502 不降级；周期非法 422；未支持交易所/市场类型 400 |
| `GET /api/v1/data/futures/main`（后端 API，无独立前端页，D47/D49） | 商品期货主力连续：`?venue=&product=` 读取（`contract`/`roll_flag`，毫秒时间戳）；省略 product 列出已生成序列；`refresh=true` 按本地逐合约日线重建；前端在归档页「单合约 / 主力连续」切换中浏览 | `pages/data-management.md`（D41-D49） | ✅ | L1 | 仅商品五所；`venue=CFFEX` 400；`rb.SHFE` 是主力 ID 不是可回测合约 |
| `GET /api/v1/workers/{id}/plan`（后端 API，无独立前端页） | Worker 价格计划运行态（`?instrument_id=` 按完整标的取快照；响应含 `instrument_ids` 全标的固化状态） | `pages/strategy-worker.md`（W35-W36） | ✅ | L1 | token 注入；需已启动并被固化 price_plan 的运行中 Worker |
| `GET/PUT /api/v1/workers/{id}/strategy/parameters`（后端 API，无独立前端页） | Worker 策略参数（2026-11-28 起写入 `config.strategy_params`，旧 worker_parameters 表只读 fallback） | `pages/strategy-worker.md`（W14） | ✅ | L1 | token 注入；PUT 为合并写 |
| `GET/PUT /api/v1/workers/{id}/strategy/param-overrides`（后端 API，无独立前端页） | Worker 按标的策略参数覆盖（`config.strategy_params_by_instrument`，键为 `BTCUSDT.BINANCE` 等完整 ID；PUT 整体替换） | `pages/strategy-worker.md`（W14/W34a） | ✅ | L1 | token 注入；`None/''` 覆盖值由读取端 resolver 过滤 |
| `GET/POST /api/v1/workers/rust-log-level`（后端 API，前端日志页签级别多选联动） | Rust 引擎日志门限（前端多选集合 POST，后端聚合取最详细档；进程级全局，后端重启回退 warn；POST 需 `worker:write` 权限） | `pages/strategy-worker.md`（W15a） | ✅ | L2 | token 注入；运行中 Worker 排障用 |
