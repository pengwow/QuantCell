# QuantCell — AI 原生量化交易系统

[English](README.md) | 简体中文

[Demo 地址](https://demo.quantcell.top/chart) | [在线文档](https://pengwow.github.io/QuantCell/zh/) | [项目主页](https://quantcell.top)

当前版本：**0.1.0-alpha.1**（见 [CHANGELOG.md](CHANGELOG.md)）

## 1. 项目简介

QuantCell 是一款 AI 原生的量化交易系统，以 Rust 核心为交易引擎，以 FastAPI 为服务框架、React + TypeScript 为前端，提供从策略开发、回测验证到实盘部署的全流程能力。

核心设计理念：**让量化交易变得简单、高效、智能**——自然语言即可描述策略，AI 自动生成代码并完成回测验证。

系统采用**统一内核架构**：回测、模拟盘（paper）与实盘（live）共用同一条由 Rust 内核驱动的 per-bar 主回路，模式差异只在数据泵与执行层装配，保证回测与实盘行为一致。

### 核心特性

- **AI 策略生成**：自然语言需求 → 可执行策略代码，含思维链推理、代码安全自检、具备记忆与工具调用的 Agent。
- **LLM 决策回放**：LLM 策略回测只回放录制记录，回测模式不真实请求 LLM。
- **Rust 引擎**：统一内核、Walk-Forward 验证、基于 Optuna 的 HPO、Gymnasium 交易环境 + Stable-Baselines3（PPO / SAC / DQN）。
- **多资产回测**：加密现货/永续，以及股票与中金所股指期货的**日线**回测（见[第 4 节](#4-支持市场与已知限制)）。
- **数据生态**：Binance / OKX 适配器、WebSocket 行情、Parquet 存储、数据质量检测与归档修复。
- **插件系统**：通过 `quantcell plugin` 安装、打包、管理插件。插件**加载进后端进程、与宿主同权限，不存在沙箱**；`manifest.json` 的 `permissions` 仅在安装时校验枚举、运行期不强制，只安装可信插件。
- **风控与合规**：交易所凭证加密入库（`quantcell account`）、风险引擎（止损与持仓风控）、中英文 i18n。
- **现代化前端**：React 19 + TypeScript + Vite 8、Ant Design 6、KLineCharts / ECharts、Zustand、Monaco 编辑器、Tauri 2 桌面壳。

### 系统架构

```
┌──────────────────────────────────────────────────────────┐
│                    前端 (React + TypeScript)               │
│      Ant Design 6 · KLineCharts · Zustand · i18n · Tauri  │
└──────────────────────────┬───────────────────────────────┘
                           │ HTTP / WebSocket
┌──────────────────────────▼───────────────────────────────┐
│                 API Layer (FastAPI, /api/v1)              │
│   CORS · 认证 · 异常处理 · 能力开关 · Prometheus 可观测      │
└──────┬───────────────┬────────────────┬───────────────────┘
       │               │                │
       ▼               ▼                ▼
┌─────────────┐  ┌─────────────┐  ┌─────────────┐
│ 策略与回测    │  │ 实时交易     │  │ 数据采集     │
│ strategy/   │  │ realtime/   │  │ collector/  │
│ backtest/   │  │ worker/     │  │ quality/    │
│ factor/rl   │  │ credentials │  │ marketdata/ │
└──────┬──────┘  └──────┬──────┘  └──────┬──────┘
       │                │                │
       ▼                ▼                ▼
┌──────────────────────────────────────────────────────────┐
│        Rust 内核 · Binance / OKX · SQLite / Parquet       │
│        回测 / paper / live 共用统一 per-bar 主回路          │
└──────────────────────────────────────────────────────────┘
       ▲                ▲                ▲
┌──────┴──────┐  ┌──────┴──────┐  ┌──────┴──────┐
│   Agent     │  │   CLI       │  │   插件      │
│  agent/     │  │  quantcell  │  │  plugins/   │
│  research/  │  │  16 组命令   │  │  事件总线    │
└─────────────┘  └─────────────┘  └─────────────┘
```

### 技术栈

| 类别 | 技术 |
|------|------|
| 后端语言 | Python 3.15 |
| Web 框架 | FastAPI 0.165（uvicorn） |
| 交易引擎 | Rust 核心（PyO3，path 依赖） |
| 数据库 | SQLite（默认；`DB_TYPE=duckdb` 可切 DuckDB）+ Parquet + SQLAlchemy 2 |
| 迁移 | `Base.metadata.create_all` + `collector/db/migrations.py` 命令式迁移；`alembic/` 只是历史 DDL，**不要执行 `alembic upgrade head`** |
| 数据处理 | Pandas 3.1 / PyArrow 26 |
| 强化学习 | Gymnasium 1.3 + Stable-Baselines3 2.9 |
| 命令行 | Typer 0.27 |
| 前端框架 | React 19 + TypeScript 5.9 + Vite 8 |
| UI 组件 | Ant Design 6 + TailwindCSS 4 |
| 图表 | KLineCharts 10 + ECharts 5.5 |
| 状态管理 | Zustand 5 |
| 桌面端 | Tauri 2 + PyInstaller（`--onedir` sidecar） |
| 包管理 | uv（后端）/ bun（前端） |
| 代码规范 | ruff（lint + format） |
| 测试 | pytest 9 + coverage（覆盖率门槛 57%） |

## 2. 快速开始

### 2.1 Docker（Web 版推荐）

两个容器：`backend`（FastAPI + Rust 引擎，进程内驱动 worker）与 `web`（nginx 托管前端构建产物，同源反代 `/api`、`/ws`）。对外只暴露一个 HTTP 端口。

```bash
git clone https://github.com/pengwow/quantcell.git
cd quantcell
./scripts/docker-install.sh init        # 生成 .env + config/config.toml，构建启动，并创建管理员
```

结束后访问 `http://localhost:8080`，用 `admin` 登录，密码在 `.env` 的 `QC_ADMIN_PASSWORD`。

前置条件与运行事实：

- Docker Engine 24+ / Docker Desktop，含 `docker compose` v2；**磁盘 ≥ 15GB**（全量镜像约 6.4GB，构建还需余量）；宿主机无需 Python / Node / uv。
- 后端在容器内监听 **固定端口 8000**（`compose.yaml` 与 `docker/nginx.conf` 均硬编码）。唯一可换的是对外端口 `QC_HTTP_PORT`（默认 8080）。
- 不要绕过脚本直接 `docker compose up -d`：`./config/config.toml` 是**文件级** bind mount，文件不存在时 Docker 会建成目录，容器读不到配置，JWT 退化成进程内临时密钥。
- 当前只构建全量镜像（约 6.4GB，`stable-baselines3` 拉入 CUDA 版 torch）。arm64 机器需给两个服务加 `platform: linux/amd64`——`axon-quant` 在 PyPI 没有 linux-aarch64 wheel。
- 固定 `APP_ENV=production`：JWT 强制校验、没有默认管理员、安装脚本创建首个账号后关闭自助注册。公网部署建议 `QC_LIVE_TRADING=false`（paper 不受影响）。
- 日常运维：`./scripts/docker-install.sh {status,logs,backup,restore,upgrade,uninstall}`。SQLite 是单写者：不要 `--scale`，也不要把 `/data` 放 NFS/SMB。

完整说明（环境变量、卷布局、备份恢复、引擎 wheel 来源、健康检查、故障排查）：[docs/zh/deployment/docker.md](docs/zh/deployment/docker.md)。

### 2.2 本地开发（从源码）

| 组件 | 版本 |
|------|------|
| Python | 3.15（`>=3.15,<3.16`） |
| uv | latest |
| bun | latest（Node ≥ 22） |
| Rust | stable（仅桌面端开发需要） |

```bash
git clone https://github.com/pengwow/quantcell.git
cd quantcell
bash scripts/install.sh --minimal   # 安装 uv/bun 工具链与依赖后启动服务
```

`scripts/install.sh` 支持 `--minimal`（最小依赖）/ `--full`（完整依赖）/ `--extra <pkg>`（可选依赖组）。注意 `--minimal` 会用 `backend/pyproject-minimal.toml` 覆盖 `backend/pyproject.toml`（原文件备份为 `pyproject-full.toml.bak`），工作区会变脏。

dev 服务通过 Makefile 管理：

```bash
make dev-start      # 后台启动后端（uvicorn，8000）与前端（vite，5173）
make dev-status     # 查看运行状态
make dev-stop       # 停止服务
```

端口：后端 `8000`、前端 `5173`。后端端口由 `core/port_manager.py` 的 `fastapi` 区间分配，**只能使用 8000–8009**；超出该范围或端口被占用会启动失败。

### 2.3 手动安装

**后端**

```bash
cd backend
uv sync                        # 安装依赖并生成 quantcell CLI 入口
uv run python init_db.py       # 初始化数据库（建表 + 命令式迁移）
```

**前端**

```bash
cd frontend
bun install
```

**启动**

```bash
cd backend && uv run python main.py --host 0.0.0.0 --port 8000   # 接口文档 http://localhost:8000/docs
cd frontend && bun run dev                                       # http://localhost:5173，自动代理到 8000
```

`python main.py` 会先跑 `init_db()`；直接 `uvicorn main:app` 不会执行这一步。

### 2.4 桌面客户端

桌面版在 Tauri 2 壳内复用同一套 `frontend/` 代码，本地后端（FastAPI + Rust 内核）由 PyInstaller 以 `--onedir` 打成 sidecar。`local` 模式免登录直连 sidecar，`remote` 模式连接远端服务。

| 平台 | 安装包 | 来源 |
|------|--------|------|
| Windows x86_64 | `QuantCell_<ver>_x64-setup.exe`（NSIS） | CI（`desktop-build`），随 GitHub Release 发布 |
| Linux x86_64 | `QuantCell_<ver>_amd64.deb` / `.AppImage` | CI（`desktop-build`），随 GitHub Release 发布 |
| macOS arm64 / x86_64 | `.app` / `.dmg` | **仅本机自构建**，无 CI 安装包 |

- macOS 版本由用户在本机构建：官方渠道不提供签名/公证的 macOS 安装包；如需对外分发，请使用自己的 Apple Developer ID 完成签名与公证。构建：`bash desktop/scripts/build-backend.sh` + `bunx @tauri-apps/cli build --config '{"bundle":{"createUpdaterArtifacts":false}}'`；macOS 不在自动更新范围内（`latest.json` 只含 Windows/Linux）。
- CI 打包：`.github/workflows/desktop-build.yml`，入口为 `workflow_dispatch`、`v*` tag 或 `release-bump` 的 `workflow_call`。
- Gatekeeper / SmartScreen：macOS 首次打开右键 →「打开」（或 `xattr -dr com.apple.quarantine`）；Windows 提示未知发布者时点「更多信息 → 仍要运行」。

细节见 [desktop/README.md](desktop/README.md)。

### 2.5 命令行速查

`uv sync` 生成 `quantcell` 命令（16 组）：`account`、`agent`、`backtest`、`data`、`factor`、`jobs`、`market`、`migrate`、`news`、`plugin`、`research`、`rl`、`strategy`、`tests`、`web`、`worker`。

| 任务 | 命令 |
|------|------|
| 列出策略 | `quantcell strategy list` |
| AI 生成策略 | `quantcell strategy generate --requirement "双均线金叉买入" --name my_strategy` |
| 运行回测 | `quantcell backtest run -s dual_ma --instrument-ids BTCUSDT.BINANCE --timeframes 1h --initial-capital 100000` |
| 回测股票（仅日线） | `quantcell backtest run -s dual_ma --instrument-ids 600000.XSHG --timeframes 1d` |
| 回测中金所股指期货（仅日线） | `quantcell backtest run -s dual_ma --instrument-ids <IF/IH/IC/IM + 四位合约>.CFFEX --timeframes 1d` |
| 下载 Binance 归档数据 | `quantcell data archive download -k aggTrades -m spot -s BTCUSDT --start 2024-01-01 --end 2024-01-02` |
| 数据质量检查 | `quantcell data quality check -s BTCUSDT -i 1d --start 20240101 --end 20241231` |
| 从 CSV 导入数据 | `quantcell data import csv <文件路径> -i 1m` |
| 查看市场行情 | `quantcell market fetch --symbol BTCUSDT --interval 1h` |
| 训练 RL 模型（仅加密） | `quantcell rl train -s BTCUSDT -a ppo -t 100000 -r sharpe` |
| RL 全生命周期 | `quantcell rl lifecycle -s BTCUSDT` |
| 启动 Worker | `quantcell worker start <worker_id>` |
| 查看 Worker | `quantcell worker list-workers` |
| 查看账户 | `quantcell account list` |
| 迁移数据库 | `quantcell migrate -y` |
| 跑单元测试 | `quantcell tests main --unit` |
| 安装插件 | `quantcell plugin install --zip x.zip` |

注意：

- `quantcell data download` **已废弃**，只报错退出；请改用 `quantcell data archive download` 或前端「数据管理」页。
- 回测标的是**完整统一 ID**（`BTCUSDT.BINANCE`、`BTCUSDT-PERP.BINANCE`、`600000.XSHG`、`IF<合约>.CFFEX`）。`--trading-mode` / `--market` / `--base-currency` 已移除：资产类别、交易所、合约类别由 ID 推导。

Python 等价用法：

```python
from backtest.engine_service import EventDrivenBacktestService
from backtest.data_provider import BacktestDataProvider

service = EventDrivenBacktestService(BacktestDataProvider())
result = service.run_backtest(
    strategy_name="dual_ma",
    strategy_params={"fast": 10, "slow": 30},
    instrument_ids=["BTCUSDT.BINANCE"],
    timeframes=["1h"],
    engine_config={"initial_capital": 100_000},
    data_type="kline",
)
print(result)  # dict：收益率 / 最大回撤 / 成交记录 / 权益曲线等
```

回测默认走 Rust 统一内核，三条执行路径（统一内核 / legacy 引擎 / Python 回退）由 `engine_config['runner']` 选择，输出统一 `BacktestResult` 契约。

## 3. 版本与发版

- **唯一事实源**：仓库根目录的 `VERSION`。跟随它落位的有 3 处声明——`backend/pyproject.toml`、`backend/pyproject-minimal.toml`、`desktop/src-tauri/Cargo.toml`，以及 `backend/uv.lock`、`desktop/src-tauri/Cargo.lock` 里的包条目。
- 两处只体检、不落位：`frontend/package.json` 固定占位 `0.0.0`（真实版本在构建期从 `VERSION` 注入）；`desktop/src-tauri/tauri.conf.json` 不得声明版本（Tauri 回退 `Cargo.toml`）。
- 本地命令：

  ```bash
  make version                        # 体检：VERSION 与各处声明漂移则失败
  make version v=0.1.0-alpha.2        # 落位：VERSION + 3 处声明 + 刷新两个锁文件
  make next-version c=rc b=minor      # 算下一版本（只输出，不落盘）
  ```

- CI 闸门：`version-check` 在 PR/push 到 `main`/`develop` 时跑 `sync_version.py --check`；`desktop-build` 的 tag 闸门在 tag 与 `VERSION` 不一致时直接中止。
- **发版入口**：Actions → **release-bump** → Run workflow，四个输入——`channel`（`alpha`/`beta`/`rc`/`release`）、`bump`（`auto`/`patch`/`minor`/`major`）、`platform`（`both`/`linux`/`windows`）、`dry_run`（默认 **true**）。它用 `scripts/next_version.py` 算版本、`sync_version.py --set` 落位、commit + tag + push **当前分支**，再通过 `workflow_call` 调 `desktop-build` 出包并发 Release。
- `release-bump` 只在分支上运行，拒绝 `main`/`master`；release 提交经 PR 进 `main`（或维护者本地 `make version v=...`）。手工推 `v*` tag 也能触发出包，但 `GITHUB_TOKEN` 推的 tag 不会触发 workflow，所以版本递进与出包必须用 `workflow_call` 串联。
- 发布产物：Windows `-setup.exe`（NSIS）、Linux `.deb` / `.AppImage`，以及更新清单 `latest.json`、`latest-mirror.json`、`latest-downloads.json`，只发布到 GitHub Release，不再上传自有镜像服务器。macOS 按设计不产出（仅本机自构建）。

## 4. 支持市场与已知限制

能力矩阵的事实源是 `backend/markets/capabilities.py`：未显式标为 `ready` 的组合一律 disabled，接口会返回原因码（如 `worker_asset_class_not_supported`）。

| 功能 | 可用 | 禁用 / 说明 |
|------|------|-------------|
| 回测 | 加密 `BINANCE` / `OKX` × 现货 / 永续，周期 `1m` / `5m` / `15m` / `30m` / `1h` / `4h` / `1d` | 其余交易所与合约类别 disabled |
| 回测 | 股票 `XSHG` / `XSHE` / `XNYS` / `XNAS`（equity），**仅日线** | 其他交易所：`stock_backtest_not_ready` |
| 回测 | 期货 `CFFEX` / `SHFE` / `DCE` / `CZCE` / `INE` / `GFEX`（股指 + 商品期货），**仅日线** | 其余组合：`futures_backtest_not_ready` |
| Worker / paper / live | 加密 `BINANCE` / `OKX` **仅永续** | 现货/杠杆：`worker_spot_execution_not_ready`；股票/期货：`worker_asset_class_not_supported`；OKX 主网：`okx_live_not_ready`（仅 Demo/testnet） |
| 研究 / 因子 / Ensemble / 指标提醒 | 仅加密 | `research_asset_class_not_ready`、`ensemble_asset_class_not_ready`、`alert_asset_class_not_supported` |
| 数据采集 | 加密 + 股票 + 期货（`CFFEX` / `SHFE` / `DCE` / `CZCE` / `INE` / `GFEX`，**仅日线**） | 其余交易所与合约类别 disabled |

需要明确的硬限制：

- **股票与期货只有日线回测**：分钟级、tick 与逐档盘口撮合不在支持范围。
- **paper / live 只支持加密永续**：Binance 与 OKX；OKX 仅 Demo（`trading_mode=testnet`），主网由 `ensure_worker_trading_mode` 以 `okx_live_not_ready` 拒绝。paper 行情泵按 venue 取 Binance `fapi` / OKX v5 永续。
- **SQLite 单写者**：单 backend 副本，不要 `--scale`，`/data` 不要放网络文件系统。
- **币本位账务是近似**：合约乘数尚未计入名义价值/盈亏（见 `backtest/engine_service.py` 的 `ponytail:` 注释）。
- **插件无沙箱**：插件与 API 进程同权限，安装前请审阅代码。
- **自定义指标依赖 bubblewrap**（Linux），且 **Docker 内不可用**（容器拿不到 user namespace 与 mount 能力，指标分析 fail-closed 直接失败；属已知限制，改用桌面端或裸机 Linux）。
- LLM 策略回测必须有录制回放数据，未命中会抛 `ReplayMissError`，不会真实请求 LLM。

## 5. 认证与配置

- `config.toml` 需要 `[app].secret_key` 与 `[security]`（`auth_enabled`、`allow_register`）；还会读取 `[capabilities]`、`[logging]`、`[jobs]` 等可选分组（见下文）。后端**只从该文件读取 JWT 密钥**，没有环境变量覆盖；配置是进程内单例，改完需重启后端。
- `APP_ENV=production`（Docker 默认）时 JWT 强制校验，`security.auth_enabled=false` 只表达意图。系统没有内置默认管理员：首个账号由 `./scripts/docker-install.sh init` 通过 `/api/v1/auth/register` 创建，之后关闭自助注册（`QC_ALLOW_REGISTRATION`）。
- 更换 `secret_key` 会让所有已签发 token 立即失效，可用来强制全员重新登录。
- 健康检查：`/health` 是存活探针，返回 `status`、`service` 与内存中的 `engine` 概览（不查库）；就绪判定用 `/api/v1/system/health`（会真查库）。
- 能力开关（`live_trading`、`agent_gateway`、`mcp_server`）优先级：环境变量 `QUANTCELL_CAPABILITY_<NAME>` > `config.toml [capabilities]` > 内置默认值。`live` / `testnet` 需要 `live_trading` 开启，`paper` 恒放行。
- 交易所凭证加密入库，用 `quantcell account add|list|remove` 管理；密钥不落明文、不写日志，交易所侧建议只授予交易权限（关闭提币）。
- Docker 部署相关配置（`QC_HTTP_PORT`、时区、管理员引导、`QC_LIVE_TRADING`、`QC_CORS_ORIGINS`）见 [docs/zh/deployment/docker.md](docs/zh/deployment/docker.md)。

## 6. 测试

```bash
make backend-ci-test        # pytest：tests/unit/backtest + tests/conformance + tests/integration
                            # （CI 另跑 tests/unit/db，见 .github/workflows/backend-tests.yml）
make backend-test           # pytest：全量 tests/
make frontend-test          # vitest（bun run test）
make lint                   # ruff check + eslint
node docs/testing/check-coverage.mjs   # 路由 ↔ 验证文档对账，必须全绿
python scripts/sync_version.py --check # 版本漂移闸门
```

- 后端覆盖率门槛：`fail_under = 57`（`backend/pyproject.toml`）。
- 引擎契约回归会先在 `tests/conformance/` 报警；改过 Rust 引擎后先 `uv sync --reinstall-package <引擎包名>` 再排查。
- 页面级验证协议（打包产物、L1 冒烟 / L2 功能、证据格式）：[docs/testing/README.md](docs/testing/README.md)。

## 7. 文档与贡献

| 文档 | 内容 |
|------|------|
| [在线文档](https://pengwow.github.io/QuantCell/zh/) | 安装、架构、回测、模拟盘/实盘、RL、数据、桌面端 |
| [docs/zh/deployment/docker.md](docs/zh/deployment/docker.md) | Docker 部署、配置、备份恢复、故障排查 |
| [desktop/README.md](desktop/README.md) | 桌面端开发、CI 打包、macOS 自构建、浏览器验证 |
| [docs/testing/README.md](docs/testing/README.md) + [docs/testing/MANIFEST.md](docs/testing/MANIFEST.md) | 页面级验证文档与路由覆盖率闸门 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更记录 |
| [AGENTS.md](AGENTS.md) | 仓库架构说明与贡献规范（含 agent 约定） |

仓库结构：

```
backend/    FastAPI 服务与业务域（strategy、backtest、worker、rl、agent、factor、collector、jobs）
frontend/   React 19 + TypeScript + Vite（bun）
desktop/    Tauri 2 壳 + PyInstaller sidecar 构建脚本
docker/     Dockerfile（backend + web 两个 target）、nginx 配置、引擎 wheel 放置目录
docs/       文档站源码（zh / en）、部署文档、测试协议
scripts/    install.sh、docker-install.sh、版本工具
i18n/       后端国际化文案
```

新增或修改页面/功能时，同一变更内更新 `docs/testing/pages/<功能区>.md` 的验证项，并在 `docs/testing/MANIFEST.md` 登记新路由；`node docs/testing/check-coverage.mjs` 必须保持全绿。

本项目采用 [Apache License 2.0](LICENSE)。
