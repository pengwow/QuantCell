# 实盘交易运行手册(live_trading)

> 本文 2026-12-04 收口重写,与当前代码事实对齐;**取代全部历史版本**——旧文档描述的
> ZMQ 多进程编排、`worker_process.py`、`strategy/trading_adapter.py` 等组件已于
> 2026-11-26 前后全部删除,进程内 Uniform Kernel 驱动是唯一实盘路径。
> 上线准入口径以文末 [§9 上线 Checklist](#9-上线-checklist) 为准。

---

## 0. 快速事实卡

| 维度 | 当前实现 | 备注 |
|------|----------|------|
| 架构形态 | 桌面端单进程,后端 uvicorn 进程内直调 | 无编排进程,`Tauri` 携带 PyInstaller sidecar |
| 执行引擎 | Rust 统一内核 `Kernel`(九步 per-bar 编排) | 回测 / paper / live 同一主回路,差异仅在数据泵与 Sink |
| 成交数据 | Rust 签名 REST 直连(`axon_quant` `SignedBinanceAdapter`) | secret 不出 Rust 层;口径详见 `backend/worker/live_trade_sync.py` |
| 对账 | 三层:resume 守卫(Rust 落盘)— 运行期周期对账(影子账 vs 交易所三资)— 资金费/平仓专项 | 默认开,默认周期 30s |
| 故障恢复 | resume 自动恢复(撤单→归档→gainst fresh start)| 单 worker 24h 内 3 次熔断,人工解锁 |
| 风控 | 交易前置三层(fail-closed)、kill-switch、data 目标上限、Daily PnL | 密钥另存 credentials.db 列,权限单据化 |
| 驱动监督 | 轮内快速重试 → 监督层退避重跑 → 熔断 error 终态 | 进程崩溃靠启动水合收口(running→interrupted) |
| 默认适配 | Binance USDT-M 永续(`cm` 视币本位另行评估) | OKX/Bybit 数据面 TODO 未实现,见 §8 |

---

## 1. 架构:统一主回路的实盘形态

```
┌─────────────────────────── FastAPI(uvicorn 单进程)────────────────────────────┐
│  routes: /workers CRUD + start/stop/restart(异步编排,API 先返回)              │
│  core/lifespan: 启动恢复收口 running→interrupted + 进程级优雅退出(watchdog)   │
│                                                                                │
│  worker/strategy_manager.py(单例 StrategyManager)                            │
│   ├── 每 Worker 一条驱动线程:lifecycle = 监督循环(per-轮退避重跑)            │
│   │     └── 单轮 _driver_live_thread_once:connect → resume/start → setup → tick│
│   └── tick 内节拍序(P0-03 执行锁 → 成交同步 → 孤立成交 → 游标回补           │
│              → 周期对账 → 风控 PnL 回灌 → 风控决策、驱动内核)                │
│                                                                                │
│  ExecutionSink = LiveSink ── 装配 ──► axon-kernel Kernel(bar 驱动,九步编排)  │
│        ▲                                        │                              │
│        └── 手动/对账事件回调 ◄── 拆单/挂单回报 —┘                             │
└────────────────────────────────────────────────────────────────────────────────┘
```

要点:

1. **回测 / paper / live 一致性**:差异仅两处——数据泵(历史 build_frames vs 实时
   `KernelPump`)与 `ExecutionSink`(`BacktestSink/PaperSink/LiveSink`)。主回路无
   mode 分支,因此「回测通过的语义 = live 语义」,这是 RC 可信度的根基之一。
2. **状态收口**:DB 是事实源(`worker/worker_state.py`,状态机转换表 + 30s 陈旧
   自愈),不信任内存态。
3. 历史上的 ZMQ orchestrator 多进程层、事件驱动链(`strategy/event_loop.py`)均已
   冻结或删除,它们相关的一切文档不再描述。

---

## 2. 启停与生命周期(状态机纪律)

### 2.1 启动全流程(`worker/core_service.py::start_worker`)

1. 启动编辑锁(canary,防重复启动同一 worker);
2. 恢复收口:上次会话遗留的 `running` 经状态机收口 `interrupted`(合法转换,见下);
3. 行情恢复(参数上一次收盘价或 `ref_price` 显式传入);
4. **风控装配(fail-closed)**:DB 抖动宁可启动失败也不允许裸跑无风控;
5. `LiveSink`/`PaperSink` + 数据泵组装;
6. journal segment 收口(上轮未关 segment 或 recover adopt);
7. resume 自动恢复判定(见 §7,锁了则走 resume adopt / 拒绝则自动恢复三阶段);
8. 拉起驱动线程,状态 `running`。

启动/停止本质是**异步操作**:API 立即返回,`_spawn_background_task` 执行真实启停
(强引用防 GC,否则卡 `starting/stopping`)。

### 2.2 状态机与恢复收口

合法转换由 `worker/worker_state.py` 的转换表强制;重启收口
(`running → interrupted`,pid 清空)仅允许进程启动时进行。

- **interrupted 语义** = 进程崩溃停摆(非交易员主动停止):驱动线程随进程消亡、
  DB 中残留 `running` 是假象。进程启动时扫描并如实改记 `interrupted`
  (reason=`process_restart`,该转换边唯一合法调用方在 `core/lifespan.py`,
  经状态机 transition 写入,不走旁路 SQL)。
- **恢复链**:人工 `start` 的 worker 与桌面重启后 restorer 自动拉起的
  interrupted worker,都以 **resume(`KernelPump` + journal 接续)**
  为起点;resume 被 Rust 守卫拒绝时进入 §7 的自动恢复三阶段;拒绝原因属
  交易不一致类(持仓/现金/幽灵单差异)则终止于告警,等人工。
- DB 是事实源,内存缓存 30s 内允许陈旧读,过期自动重建。

### 2.3 停止与重启

- `stop_worker`:停驱动线程 → 收口 driver → 状态机置 `stopped`。
  API/CLI 同链(进程内直调 `worker_system.stop_strategy`)。
- `restart_worker` = 停止 + start(走完整恢复收口链)。
- `delete_worker`:**红线**——先人工校验持仓/引擎余额至 0,再删;删除会一并清理
  worker_log、订单、`worker_sync_cursor` 等归属数据,不可逆。

进程级退出:`core/lifespan.py` 的优雅停机三阶段(排空 → 停服务 → 清理),
每阶段预算受 `ShutdownConfig` 控制(`worker.shutdown.use_config_timeouts` 开关,
默认开);watchdog 超时则强杀配置项由 `uvicorn_graceful_timeout` 收口,退出审计
见 `shutdown_report`。

---

## 3. 驱动线程:监督循环 + 单轮 tick

实盘驱动线程(每 Worker 一条)结构:

1. **监督层**:单轮失败先经轮内快速重试(connect 幂等),轮级退避重跑;
   累计连续失败触及熔断(长退避)则终态 `error`,交人工。
2. **单轮**:`connect → resume/start → setup → tick 循环(1s)`。
3. **tick 节拍序**(节拍 1s,coin-modify 前置换):

```
执行锁(可选,P0-03) ──► trade_sync(10s) ──► 孤立成交观测 ──► 同步游标回补
      ──(30s)──► 周期对账(默认开启) ──► 风控 PnL 回灌 ──► 风控决策 ──► 驱动内核
```

关键语义:

- **执行锁(`worker/execution_lock.py`,P0-03,当前默认关)**:同一
  `(symbol, account)` 一次只允许一个驱动线程进入交易路径;`order_lease` 表行
  `symbol:account_id` 唯一键 + TTL 30s/心跳 5s;`kill -9` 后靠 TTL 自愈换主。
  失锁窗口内完全静默(不 tick、不回灌、不落成交)。**默认关闭意味着绝无二主
  也绝无双进程同 symbol 并发的问题,但也放开了「同一进程内同 symbol 两 worker
  并发下事单」的可能——启用前需逐 worker 检查 symbol 划分**,见 §9-C。
- **风控三层**:配置源三态(DB 表行显式 `enabled=True` 赢过 `params.risk`;
  `False` 强制停用;无行直通默认参数)。`max_position_value` 独立可配。
  **转型核心**:日切、Daily PnL 由 `worker/risk_config.py` 的 `RiskPnlFeeder`
  从成交和 equity 反推(daily reset 在 Python 侧跨日推进),回灌进风控上下文,
  保证 kill-switch / 限额计算不走「DB 重放」存益路径。
- **风控拒单去重**:同一原因的拒单日志窗口内只记一次,避免告警风暴。

---

## 4. 成交同步:`live_trade_sync`(资金一致性地基)

`backend/worker/live_trade_sync.py` 是实盘与交易所之间的**对账口径唯一来源**:

- **取数通道**:签名 REST 直连(非 WS)。secret 由 Rust 层持有,明文不出
  `SignedBinanceAdapter`。生产数据一致性:同取同签名时的精确订单/成交记录。
- **fill 溯源**:取回成交按交易所原生「成交明细轮询」补齐
  (fill_id 归一为 `{market}:{SYMBOL}:{tid}`,币安 USDT-M 前缀 `binfut`,
  testnet `bitfut`),与本地下单/触发严格执行幂等(LRU 窗口去重)。
- **归属**:账户级拉取成交 → 锚定 `LocalSnapshot.fill_ids` / per-worker 影子账,
  **数据隔离由 API key 决定**(单 worker 一对 API key 或按账户隔离),不依赖
  全局轮扫盲拉。
- **同步游标**:持久化于 `worker_sync_cursor` 表,`(worker_id, account_id)` 行。
  同步中断时:6h 以内告警日志提醒,超过 24h 的缺口直接**截断**(丢弃跨窗口
  拉取,断言回不出一致性,宁缺勿错;env 可调)。
- **证据链**:除 DB 外同步落 `fill evidence` 双写(worker_log 侧),供审计回溯。
- **时钟与代理**:交易所时间偏移由 BinanceExchange `adjustForTimeDifference`
  兜底;签名请求遇 `-1021`(时钟跳变)自动重校准重试一次;`recvWindow` 60s;
  请求代理支持环境级透传(`resolve_exchange_proxy_url`,键位与 K 线取数同口径)。
  **-1021 的根因治理在宿主机 NTP,不见 §9-A。**

成交归属/争议排查:入口见 `worker/routes` 下 fill/snapshot 相关调试接口
(查询 `LocalSnapshot`/`fill evidence` 双写一致性),不在本文展开。

---

## 5. 对账:三层防线

`worker/reconciliation.py` 与 Rust 侧 `axon-worker/src/reconcile.rs`:

| 层 | 时机 | 内容 | 失败语义 |
|----|------|------|----------|
| resume 守卫 | worker 启动/恢复时 | Rust 侧 resume 对账落盘 `worker_{id}.reconcile.json`(影子账 vs 交易所)**持仓差异 / 现金差异 / 幽灵单** 三类 | 拒绝恢复,禁止自动续跑 |
| 周期对账 | 运行期,默认 30s(`worker.reconciliation.periodic_seconds`,可设 0 关闭) | 影子账 vs 交易所**三资源**(余额/持仓/挂单)六类 break:position / missing_fills / extra_fills / ghost_orders / orphan_local / cash | 记录 + 事件化上报,不对账失败即杀(避免抖动放大事故),恢复期产出报表 |
| 资金费/平仓专项 | 附着于周期对账 | 资金费记账与逐笔平仓盈亏明细级对账 | break 落日志,供专项修复 |

约定:

- 首个周期对账窗(约 20s)允许,连续多窗 break 不收敛时升级告警(日志
  `WARNING` 起步)。
- resume 被守卫拒绝时的**人工介入**是唯一合法路径(自动恢复只能处理
  reconnect 类残留,不掩盖对账不一致,见 §7)。
- `import_reconcile_reports` 会把 Rust 对账报告写入 `worker_logs`,前端决策
  详情/worker 展开面板可读。

> 引擎口径雷区(与对账精度直接相关):
> ① 币本位(`cm`)**合约乘数尚未计入名义价值/盈亏**,账务为近似;
> ② `bookDepth`/`bookTicker` 聚合出的是 mid-price 合成价,不可撮合;
> ③ `fundingRate` 作为 data_type 是特征列,**不是**资金费结算通道,混用双重计费。
> 币本位正式实盘前需先消这三条(见 engine_service.py 顶部注释)。

---

## 6. 风控独立面板(部署/值班须知)

- 风控配置来源三态(规则详见 §3),而非环境变量堆砌。面板读写
  `params.risk` + DB 行级覆盖,平台、策略两层全兜住。
- 默认生效动作(principal):
  - `max_position_value`:单标的名义上限(必配,不配 = 无限仓名义);
  - kill-switch:Daily 盈亏阈值(Python 侧维护,跨日自动清零);
  - 拒单去重窗口:同因告警去重。
- 全部参数 schema 与默认值见 `backend/settings/schema.py`(env 后备)与
  风控面板 API。

---

## 7. 故障恢复:自动三阶段 + 熔断

`resume_auto_recovery.py`(设计文档:
`docs/design/2026-11-28-worker-resume-auto-recovery-design.md`,P1~P8 计划):

1. **触发**:驱动线程 resume 被守卫拒绝(Rust 对账不一致),或上次会话残留。
   注意:*守卫拒绝 ≠ 直接送恢复*——交易不一致类差异(持仓/现金/幽灵单)mail
   人工;**只有安全的 reconnect 残留**(如引擎重启前无需强制的状态)透明进入
   自动恢复。
2. **三阶段**:撤单(尽力清理残留挂单)→ 停机归档(写 journal 终态)→
   fresh start adopt(新 segment 起新带,历史归属保留)。
3. **熔断**:单 worker 24h 窗口内最多 **3 次**;超限置熔断锁并告警,必须人工
   「复位恢复锁」(面板/接口 reset-recovery-lock)后才能再次自动恢复。
   间隔静默期(上次恢复 → 下次)同样强制。

值班原则:**机制运作了 ≠ 可以不看**。每次自动恢复都要在事后核对对账 break
列表与人工校验成交是否已全部入库(fill evidence 对齐)。

---

## 8. 已知边界(上线前必读)

1. **时间精度链**:内部金额路径 Decimal→Float 的精度重整,长跑对账漂移评估
   在 1e-10 量级(评估文档 `docs/.temp/QuantCell_精度链技术债评估_20261117.md`),
   本 RC 批次明确不改造。对账阈值设置时应显式考虑该量级兜底。
2. **引擎口径三条**(币本位乘数 / bookDepth 合成价 / fundingRate 特征列混用),
   见 §5 末尾;建议首版只跑 USDT-M 线性永续。币本位乘数近似(2026-12-04
   放行)的入口现状:前端界面无 market 选择器即**无 cm 回测入口**;后端对
   `market=cm` + 杠杆规格直接拒绝(`engine_service.py`),空杠杆规格可达但
   仅 API/CLI 层暴露——真正修复需面值表 + 引擎乘数入账,独立立项。
3. **resume/对账不自动 heal 非致命差异**(2026-12-04 放行):resume 守卫仅拒
   致命三类(持仓/现金/幽灵单),拒绝即走自动恢复(撤单→归档→adopt,\S7);
   missing_fills / extra_fills / orphan_local 守卫放行,周期对账只记录 +
   事件上报**不自愈**,处置靠对账报表人工决策。在引擎侧做资金账自愈属
   高风险改动,当前防线(守卫+熔断+报表)已兜住资金安全。
4. OKX/Bybit 数据适配为 TODO(`collector/services/market_data_factory.py`
   TODO 标记 4 处),首版适配仅 **Binance**(现货为辅)。
5. **限速与退避**:下单内置风控层有突发速率窗治理
   (`axon-worker risk_check`);对交易所 `RateLimited` 响应**未做 wait_ms
   精确退避**(sink 按 retryable 退避预算重试,见 live_sink.rs ponytail 注释)。
   密集多 worker 并发打满买单/卖单预算时,预算规划需人工排布(单 worker
   典型形态无问题)。
6. 声音/推送告警未内建,监控告警依赖日志(WARNING/ERROR 扫描)与
   Prometheus 端点,哨兵需自行配置(见 §9-E)。

---

## 9. 上线 Checklist

> 用法:由部署负责人逐项打勾存档;B/C/D 各节全部勾完才允许进入下一节。
> 配合 `docs/testing/pages/strategy-worker.md`(L2 验证项)与
> `docs/testing/README.md`(L1 打包协议)一起使用。

### A. 环境与数据(一次性,部署机)

- [ ] Python 3.15 GIL 版(`freethreaded` 不可用;uv 锁定环境,uv.lock 勿手改)
- [ ] DB:`sqlite`(默认)数据目录落盘在带加密/备份策略的卷;`.env` 中
      `QUANTCELL_DATA_DIR` 一次定义,后续不迁移
- [ ] 宿主机 NTP 已校准且持续同步(`timedatectl` / chrony;-1021 根因治理)
- [ ] 交易所 API 出网可达(直连或代理;代理键位与 K 线取数一致)
- [ ] 桌面端打包产物 L1 验证 16/16 通过(含 `desktop/scripts/verify-sidecar.sh`)
- [ ] **Binance API key 权限单据化**:只开「读取 + 合约交易」,**禁提币**;
      IP 白名单(如架构允许);testnet 与主网密钥分表
- [ ] `credentials.db`(Fernet 加密)已备份并离线存放,恢复流程演练过一次

### B. 配置核对(每环境)

- [ ] 运行环境 `mode=testnet` 起步,主网切换是显式动作(别靠配置继承)
- [ ] `worker.reconciliation.periodic_enabled = true`,
      `periodic_seconds = 30`(默认即可)
- [ ] 执行锁 `order_lease`(P0-03)决策记录:默认关;若开,核对各 worker
      symbol/账户唯一映射,无同 symbol 并发
- [ ] 风控面板:每个实盘 worker 有一个 DB 行覆盖,`enabled=true` 且
      `max_position_value` 按币种显式配置;无表行直通默认参数的情况不许出现
- [ ] 同步游标阈值采用默认(6h 告警 / 24h 截断),修改需值班两人复核
- [ ] 所有实盘 worker `paper`→`live` 二次确认(操作人 + 复核人两栏留痕)

### C. 冒烟(testnet 必须全绿)

- [ ] L2:`docs/testing/pages/strategy-worker.md` 实盘相关验证项全部通过
      (含展开面板「累计盈亏 30d」图卡、对账事件展示)
- [ ] paper worker 启跑 ≥ 30 分钟:tick 正常、journal 起包、断线重连演练
      (杀网络/杀进程,重启确认 interrupted 收口 + 恢复路径)
- [ ] live(testnet)小仓位启动:resume 守卫、周期对账 30s×5 窗 break=0,
      截图存档
- [ ] fill 链路:人工撮合一单 → `fill evidence` 双写一致、
      `worker_sync_cursor` 推进、资金费记账正确
- [ ] kill -9 演练:重启后 authorized 走自动恢复(或熔断提示),对账不破坏
- [ ] **resume 守卫拒绝路径演练**:手工制造持仓差异后重启,确认拒绝续跑且
      告警可见(这条必须演练,不能假设)
- [ ] 资金费专项对账:跨一个资金费时点(UTC 0/8/16 任一)后 break=0

### D. 主网准入(从 testnet 摘牌)

- [ ] 主网最低仓位跑 ≥ 48h(覆盖至少 2 个资金费时点),期间周期对账 break=0
- [ ] 主网密钥权限按 §A 单据核对(禁提币 + 白名单)
- [ ] 风控演练:临时下调 `max_position_value` 触发拒单,恢复;kill-switch
      触发路演一次(纸面记录)
- [ ] 日志扫描:连续 24h 无未解释 ERROR(Prometheus/日志端点)
- [ ] 值班表与应急联系人就位(见 §E)

### E. 应急与值班

- [ ] 监控:Prometheus 端点接入(核心看板:对账 break 计数、
      trade_sync 滞后、驱动重试 streak、风控拒单计数)
- [ ] 日志告警:WARNING/ERROR 扫描(或接入告警通道),值班须知见 §7 原则
- [ ] **对账 break > 0 的处置路径**:立即 `stop` 涉事 worker(勿 restart)
      → 按对账报告人工核对 → 处置完成后再人工拉起;全过程不使用自动恢复
- [ ] 熔断/恢复锁复位流程(§7)有双人复核
- [ ] 每日复盘节奏:窗口期(开/收盘、资金费时点)人工看一眼对账面板

---

## 10. 相关阅读

| 文档 | 内容 |
|------|------|
| `backend/worker/README.md` | worker 模块自述:启动九步、状态机与驱动线程拓扑 |
| `docs/design/2026-11-28-worker-resume-auto-recovery-design.md` | 恢复机制设计(P0-P8 分层) |
| `docs/design/2026-11-28-worker-resume-auto-recovery-plan.md` | 恢复机制落地计划(勾选状态) |
| `docs/testing/pages/strategy-worker.md` | 策略智能体页面 L2 验证项 + 实盘历史雷区 |
| `docs/testing/README.md` | L1 打包验证协议 |
| `docs/zh/troubleshooting.md` | 运维通病(含 -1021 等)排查手册 |
| axon_quant `docs` | 内核九步编排、订单生命周期、reconcile 纯函数约定 |
