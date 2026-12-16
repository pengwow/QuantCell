---
title: Docker 部署（Web）
description: 一键安装 backend + web 双容器、配置项、备份恢复与故障排查
---

# Docker 部署（Web 版）

QuantCell 的 Web 版以两个容器运行：`backend`（FastAPI + 引擎，进程内驱动 worker）与
`web`（nginx，托管前端构建产物并同源反代 `/api`、`/ws`）。对外只暴露 `web` 的一个 HTTP 端口。

```
浏览器 ──▶ web:8080 (nginx, 非 root)
              ├─ /            → 前端 dist（SPA fallback）
              ├─ /api/        → backend:8000（SSE 不缓冲，读超时 3600s）
              └─ /ws/         → backend:8000（WebSocket upgrade）
           backend:8000 (python:3.15-slim, uid 10001)
              ├─ /data                         ← 卷 qc-data
              └─ /app/backend/data/installed_plugins ← 卷 qc-plugins
```

## 前置条件

- Docker Engine 24+ / Docker Desktop，含 `docker compose` v2
- 磁盘 ≥ 15GB（全量镜像含 torch 的 CUDA 传递依赖，成品约 6.4GB、venv 约 6.2GB，构建期还需要额外空间）
- 无需宿主机安装 Python / Node / uv
- 只提供 amd64 镜像：arm64 宿主（Apple Silicon、ARM 服务器）需在 `compose.yaml` 的两个
  service 下加 `platform: linux/amd64` 走仿真——PyPI 没有 `axon-quant` 的 linux-aarch64 wheel
- 宿主若禁用非特权 user namespace（或 seccomp 拦截 `unshare`/`mount`），容器内自定义指标
  会 fail-closed；当前属已知限制，见下文「已知限制 → Docker 内指标沙箱不可用」

## 一键安装

```bash
git clone <repo> && cd QuantCell
./scripts/docker-install.sh init
```

脚本会：

1. 检查 docker / compose / 端口占用 / 磁盘
2. 生成 `.env`（端口、时区、管理员账号 + 随机密码）
3. 生成 `config/config.toml`（随机 64 位 JWT 密钥；**后端只从该文件读密钥**）
4. `docker compose build && up -d`
5. 等 `/api/v1/system/health` 变 healthy
6. 调 `/api/v1/auth/register` 创建管理员，然后关闭自助注册并重启后端
7. 校验管理员登录，打印访问地址

结束后访问 `http://localhost:8080`，管理员密码在 `.env` 的 `QC_ADMIN_PASSWORD`。

> 不要绕过脚本直接 `docker compose up -d`：`./config/config.toml` 是**文件级** bind mount，
> 文件不存在时 Docker 会把它建成目录，容器读不到配置（JWT 会退化成进程内临时密钥）。

## 配置项（`.env`）

| 变量 | 默认 | 说明 |
|---|---|---|
| `QC_HTTP_PORT` | `8080` | 对外唯一端口（映射到 web 的 8080） |
| `QC_BACKEND_PORT` | `8000` | **固定 8000，改这里无效**：`compose.yaml` 显式写死该值，`docker/nginx.conf` 也硬编码反代到 `backend:8000`。仅容器网络内可达 |
| `QC_TIMEZONE` | `Asia/Shanghai` | 容器 TZ 与 `APP_TIMEZONE` |
| `QC_ADMIN_USER` / `QC_ADMIN_PASSWORD` | `admin` / 随机 | 首次 init 时创建的管理员 |
| `QC_IMAGE_TAG` | `local` | 镜像 tag |
| `QC_ENGINE_SOURCE` | `pypi` | 仅作记录；实际是否用本地 wheel 由 `docker/wheels/` 内容决定 |
| `QC_LIVE_TRADING` | `true` | 映射 `QUANTCELL_CAPABILITY_LIVE_TRADING`，公网部署建议 `false` |
| `QC_ALLOW_REGISTRATION` | `false` | init 引导完管理员后是否保留自助注册 |
| `QC_CORS_ORIGINS` | 空 | 同源反代下不需要；单独暴露后端端口时才填 |

`config/config.toml` 里只有 `[app].secret_key` 与 `[security]` 两项，其余配置走代码内默认值。
改完 `config.toml` 需要 `docker compose restart backend`（后端配置是进程内单例，不热更）。

### 端口

- 宿主机只需关心 `QC_HTTP_PORT`（默认 8080 → web 容器的 8080）。
- `backend` 容器内端口固定 8000，不对宿主机暴露；nginx 的反代目标写死在
  `docker/nginx.conf`（`proxy_pass http://backend:8000`）。
- 因此「换后端端口」不是改 `.env` 能完成的：要同时改 `compose.yaml` 的
  `QC_BACKEND_PORT`、`docker/nginx.conf` 的三处 `proxy_pass` 与镜像内 `HEALTHCHECK`，
  没有必要不要动。
- 端口被占用只改 `QC_HTTP_PORT`，然后 `docker compose up -d`。

## 认证

- compose 固定 `APP_ENV=production`：此时 `security.auth_enabled=false` 不再生效，JWT 强制校验。
- 后端没有任何"默认管理员"，只有 `users` 表；首个账号由安装脚本注册。
- 关闭注册后，`POST /api/v1/auth/register` 被拒；新增用户需要在已登录状态或改回
  `allow_register = true` 后重启。
- 换 `secret_key` 会让所有已签发 token 立即失效（可用来强制全员重新登录）。

## 数据与卷

| 卷 | 容器路径 | 内容 |
|---|---|---|
| `quantcell_qc-data` | `/data` | SQLite 库（`/data/quantcell_sqlite.db`）、行情 parquet（`/data/data/source`）、日志（`/data/logs`）、策略（`/data/strategies`）、LLM 回放、MPL 缓存 |
| `quantcell_qc-plugins` | `/app/backend/data/installed_plugins` | 插件代码 |
| 宿主机 `./config/config.toml` | `/app/backend/config.toml`（只读） | JWT 密钥与安全开关 |

不整挂 `backend/data`：该目录下还有入库的 `binance_um_leverage_brackets.json`（保证金档位快照），
整挂会被空卷遮住。

## 数据库与迁移

- 运行期 schema = `Base.metadata.create_all` + `collector/db/migrations.py` 的命令式迁移。
- 容器入口先跑 `python init_db.py`：它会补 `thinking_chains` / `strategy_history`
  两张 `create_all` 覆盖不到的独立表，然后才 `python main.py`。
- **不要执行 `alembic upgrade head`**：库是先由 `create_all` 建出来的，没有 `alembic_version`
  基线，直接 upgrade 会因表已存在而失败。`alembic/` 目录只是历史 DDL 记录。
- 升级镜像后 schema 由启动期迁移自动推进；迁移是命令式的、未整体事务包裹，**升级前必须先备份**。

## 运维命令

```bash
./scripts/docker-install.sh status       # 容器 + 健康状态
./scripts/docker-install.sh logs [web]   # 跟随日志
./scripts/docker-install.sh backup       # sqlite backup API 导出 DB + 策略 + config
./scripts/docker-install.sh restore backups/quantcell-<ts>.tar.gz
./scripts/docker-install.sh upgrade      # 备份 -> build --pull -> up -d -> 等健康
./scripts/docker-install.sh uninstall    # 停容器，保留卷与配置
./scripts/docker-install.sh uninstall --purge --yes   # 连数据卷与本地配置一起删
```

备份用 SQLite 的在线 backup API（不是 `cp`），归档布局固定为：

```
quantcell_sqlite.db   # 恢复到 /data/quantcell_sqlite.db
strategies/           # 恢复到 /data/strategies
config.toml           # 恢复到 /app/backend/config.toml
```

`restore` 会先停后端，解包后跑 `PRAGMA integrity_check`，再启动并等 healthy。

## 引擎来源

- 默认：`uv pip install --no-deps --index-url https://pypi.org/simple axon-quant==0.30.0`。
  显式 `--index-url` 是必要的——很多私有 PyPI 镜像没有这个包。
- 离线 / 需要装 PyPI 上尚未发布的引擎提交时，把 `axon_quant-0.30.0-*.whl` 放进
  `docker/wheels/`，构建会自动优先用本地 wheel。
- wheel 平台标签是 `manylinux_2_38_x86_64`：要求基座 glibc ≥ 2.38（trixie 满足），
  且 **PyPI 没有 linux aarch64 wheel**——arm64 机器需 `platform: linux/amd64` 仿真。

## 健康检查

- 镜像 `HEALTHCHECK` 打 `/api/v1/system/health`（会真查库，且在认证白名单里）。
- `/health` 恒返回 `{"status":"ok"}`，只代表进程活着，不能当 readiness。
- `web` 用 `wget http://127.0.0.1:8080/` 探活。

## 已知限制

- **Docker 内指标沙箱不可用**（KNOWN LIMITATION）：自定义指标的 Linux 沙箱走
  `bwrap --unshare-all`，需要**建 user namespace + mount** 两项能力。容器里默认拿不到：
  - AppArmor 的 `docker-default` profile 没有 `userns` 权限，Ubuntu 24.04+ 开着
    `kernel.apparmor_restrict_unprivileged_userns=1`，`clone(CLONE_NEWUSER)` 直接 EPERM；
  - 即使过了这一层，默认 seccomp 只对带 `CAP_SYS_ADMIN` 的进程放行
    `mount`/`umount2`/`unshare`/`open_tree`/`move_mount`，bwrap 的 bind mount 仍会被拒。

  实测证据（`docker inspect` 显示 profile 已挂载仍失败）：见 CI `Docker Build Smoke` 的
  `Smoke test bwrap (KNOWN LIMITATION)` step。表现是**指标分析/预览 fail-closed**
  （直接报错，不降级为弱隔离），其余功能、回测、paper 交易不受影响；**桌面端（Tauri）
  与裸机 Linux 不受影响**，那边 bwrap 正常工作。

  `Smoke test bwrap` 在 CI 里用 `continue-on-error: true` 标注为已知限制，不阻断构建。
  后续方案：改用 Landlock（默认 seccomp 已放行 `landlock_*`）在容器内重建文件系统边界，
  从而不需要 userns / mount 特权。当前不要用 `seccomp=unconfined` 或
  `CAP_SYS_ADMIN` 绕过——那会把容器权限面整体放开，属于安全降级。

- 全量镜像约 6.4GB（CUDA 版 torch 由 `stable-baselines3` 拉入）。瘦身需改依赖声明
  （把 torch 钉到 CPU 源或拆成可选 extra），不在本次范围。
- SQLite 单写者：只支持单 backend 副本，不要 `--scale`，也不要把 `/data` 放 NFS/SMB。
- 公网部署请在前面再加一层 TLS 终止（或给 web 挂证书），并考虑 `QC_LIVE_TRADING=false`。
- 插件目录里的代码会在后端进程内加载，等同任意代码执行，仅安装可信插件。
- **市场能力边界**（能力矩阵见 `backend/markets/capabilities.py`）：
  - Worker / paper / live 仅支持加密永续：Binance USDT-M 与 OKX；OKX 仅 Demo（testnet）可启动，
    主网由 `ensure_worker_trading_mode` 以 `okx_live_not_ready` 拒绝；现货、股票、期货均不可启动。
  - 回测支持加密现货/永续，以及股票（XSHG/XSHE/XNYS/XNAS）与中金所股指期货的**日线**回测；
    股票/期货没有分钟级、tick 与盘口撮合。
  - 研究、因子、Ensemble、指标提醒目前仅支持加密标的。
  - 数据采集支持加密、股票与期货（CFFEX / SHFE / DCE / CZCE / INE / GFEX，**仅日线**；DCE 走新浪兜底）。

## 故障排查

| 现象 | 原因 / 处理 |
|---|---|
| 启动即退出，日志提示 `config.toml` 不可读 | 用安装脚本生成配置；确认 `./config/config.toml` 是文件且 0644 |
| `/health` 200 但页面接口全 401 | 正常：`APP_ENV=production` 强制 JWT，先登录 |
| 重建容器后所有登录失效 | `config.toml` 没挂载或密钥为空，检查挂载与文件内容 |
| `web` 502 | backend 未 healthy；`docker compose logs backend` 看 `init_db.py` 是否失败 |
| `no matching distribution found for axon-quant` | 私有镜像源缺包或 glibc < 2.38；改用 `docker/wheels/` 本地 wheel |
| 端口被占 | 改 `.env` 的 `QC_HTTP_PORT` 后 `docker compose up -d` |
| 指标分析/预览 400，日志含 `bubblewrap` / `bwrap` | **Docker 内已知限制**：容器拿不到 userns + mount 能力，fail-closed。改用桌面端或裸机 Linux；不要用 `seccomp=unconfined` / `CAP_SYS_ADMIN` 绕过 |
| 指标分析报 `setting up uid map: Permission denied` | 同上（AppArmor `userns` 限制 + seccomp 拦 `mount`）；当前无容器内解法，等 Landlock 方案 |
| `exec format error` / 镜像拉不起来 | 在 arm64 宿主上跑了 amd64 镜像；给两个 service 加 `platform: linux/amd64` |
| 首次 `build` 很久或超时 | 全量依赖 + torch CUDA 体积大；预留下载与构建时间，失败后重跑会命中层缓存 |
| 升级后接口 500，日志提示表/字段不存在 | 启动期迁移未跑完或被中断；先备份，再 `docker compose restart backend` 重跑迁移 |
