# QuantCell — AI-Native Quantitative Trading System

English | [简体中文](README_CN.md)

[Live Demo](https://demo.quantcell.top/chart) | [Documentation](https://pengwow.github.io/QuantCell/zh/) | [Homepage](https://quantcell.top)

Current version: **0.1.0-alpha.1** (see [CHANGELOG.md](CHANGELOG.md))

## 1. Overview

QuantCell is an AI-native quantitative trading system built on a Rust core trading engine, with FastAPI as the service framework and React + TypeScript on the frontend. It covers the full workflow from strategy development and backtest validation to live deployment.

Core philosophy: **make quantitative trading simple, efficient, and intelligent** — describe a strategy in natural language, and AI generates the code and validates it with backtests.

The system follows a **unified kernel architecture**: backtest, paper trading, and live trading share the same per-bar main loop driven by the Rust kernel. Modes differ only in the data pump and execution sink wiring, which guarantees behavioral consistency between backtests and live trading.

### Key features

- **AI strategy generation**: natural-language requirement → executable strategy code, plus chain-of-thought reasoning, code safety self-check, and an agent with memory/tool calling.
- **LLM decision replay**: LLM strategies replay recorded decisions during backtests; there is no real LLM call in backtest mode.
- **Rust core**: unified kernel, walk-forward validation, Optuna-based HPO, Gymnasium trading environment with Stable-Baselines3 (PPO / SAC / DQN).
- **Multi-asset backtest**: crypto spot/perp, plus daily-bar backtest for equities and CFFEX index futures (see [section 4](#4-supported-markets--known-limitations)).
- **Data ecosystem**: Binance / OKX adapters, WebSocket market data, Parquet storage, data quality checks and archive repair.
- **Plugin system**: install, pack, and manage plugins via `quantcell plugin`. Plugins run **in-process with the host's privileges — there is no sandbox**. The `permissions` list in `manifest.json` is only checked for spelling at install time and never enforced at runtime, so only install plugins you trust.
- **Risk & compliance**: encrypted exchange credentials (`quantcell account`), risk engine with stop-loss and position controls, i18n (zh / en).
- **Modern frontend**: React 19 + TypeScript + Vite 8, Ant Design 6, KLineCharts / ECharts, Zustand, Monaco editor, Tauri 2 desktop shell.

### Architecture

```
┌──────────────────────────────────────────────────────────┐
│                  Frontend (React + TypeScript)            │
│     Ant Design 6 · KLineCharts · Zustand · i18n · Tauri   │
└──────────────────────────┬───────────────────────────────┘
                           │ HTTP / WebSocket
┌──────────────────────────▼───────────────────────────────┐
│                API Layer (FastAPI, /api/v1)               │
│   CORS · Auth · Error handling · Capabilities · Metrics   │
└──────┬───────────────┬────────────────┬───────────────────┘
       │               │                │
       ▼               ▼                ▼
┌─────────────┐  ┌─────────────┐  ┌─────────────┐
│ Strategy &  │  │ Live/Real-  │  │ Data        │
│ Backtest    │  │ time        │  │ Collection  │
│ strategy/   │  │ realtime/   │  │ collector/  │
│ backtest/   │  │ worker/     │  │ quality/    │
│ factor/rl   │  │ credentials │  │ marketdata/ │
└──────┬──────┘  └──────┬──────┘  └──────┬──────┘
       │                │                │
       ▼                ▼                ▼
┌──────────────────────────────────────────────────────────┐
│      Rust kernel · Binance / OKX · SQLite / Parquet       │
│     Backtest / paper / live share one per-bar main loop   │
└──────────────────────────────────────────────────────────┘
       ▲                ▲                ▲
┌──────┴──────┐  ┌──────┴──────┐  ┌──────┴──────┐
│   Agent     │  │    CLI      │  │   Plugins   │
│  agent/     │  │  quantcell  │  │  plugins/   │
│  research/  │  │ 16 groups   │  │  Event bus  │
└─────────────┘  └─────────────┘  └─────────────┘
```

### Tech stack

| Category | Technology |
|----------|------------|
| Backend language | Python 3.15 |
| Web framework | FastAPI 0.165 (uvicorn) |
| Trading engine | Rust core (PyO3, path dependency) |
| Database | SQLite (default; DuckDB via `DB_TYPE=duckdb`) + Parquet + SQLAlchemy 2 |
| Migrations | `Base.metadata.create_all` + command-style migrations in `collector/db/migrations.py`; `alembic/` is historical DDL only — do **not** run `alembic upgrade head` |
| Data processing | Pandas 3.1 / PyArrow 26 |
| Reinforcement learning | Gymnasium 1.3 + Stable-Baselines3 2.9 |
| CLI | Typer 0.27 |
| Frontend | React 19 + TypeScript 5.9 + Vite 8 |
| UI components | Ant Design 6 + TailwindCSS 4 |
| Charts | KLineCharts 10 + ECharts 5.5 |
| State management | Zustand 5 |
| Desktop | Tauri 2 + PyInstaller (`--onedir` sidecar) |
| Package management | uv (backend) / bun (frontend) |
| Code style | ruff (lint + format) |
| Testing | pytest 9 + coverage (fail-under 57%) |

## 2. Quick Start

### 2.1 Docker (recommended for the web app)

Two containers: `backend` (FastAPI + Rust engine, drives workers in-process) and `web` (nginx serving the built frontend and reverse-proxying `/api`, `/ws` on the same origin). Only one HTTP port is exposed.

```bash
git clone https://github.com/pengwow/quantcell.git
cd quantcell
./scripts/docker-install.sh init        # generates .env + config/config.toml, builds, starts, creates the admin user
```

Then open `http://localhost:8080` and log in as `admin` with the password stored in `.env` (`QC_ADMIN_PASSWORD`).

Prerequisites and operational facts:

- Docker Engine 24+ / Docker Desktop with `docker compose` v2; **≥ 15GB free disk** (the full image is ~6.4GB, and the build also needs headroom); no host Python / Node / uv required.
- The backend listens on **port 8000 inside the container — this is fixed** (hard-coded in `compose.yaml` and `docker/nginx.conf`). The only user-facing knob is `QC_HTTP_PORT` (default 8080).
- Do not bypass the script with `docker compose up -d`: `./config/config.toml` is a **file-level** bind mount. If the file is missing, Docker creates a directory, the container cannot read the config, and JWT falls back to a per-process temporary key.
- Only the full image is built today (~6.4GB, CUDA build of torch pulled in by `stable-baselines3`). On arm64 hosts add `platform: linux/amd64` to both services — PyPI has no linux-aarch64 wheel for `axon-quant`.
- `APP_ENV=production` is fixed: JWT validation is always enforced, there is no default admin account, and self-registration is closed after the install script creates the first user. Public deployments should also set `QC_LIVE_TRADING=false` (paper stays available).
- Day-2 commands: `./scripts/docker-install.sh {status,logs,backup,restore,upgrade,uninstall}`. SQLite is a single-writer database: never `--scale` the backend and never put `/data` on NFS/SMB.

Full reference (env vars, volumes, backup layout, engine wheel source, health checks, troubleshooting): [docs/zh/deployment/docker.md](docs/zh/deployment/docker.md) ([English](docs/en/deployment/docker.md)).

### 2.2 Local development (from source)

| Component | Version |
|-----------|---------|
| Python | 3.15 (`>=3.15,<3.16`) |
| uv | latest |
| bun | latest (Node ≥ 22) |
| Rust | stable (desktop development only) |

```bash
git clone https://github.com/pengwow/quantcell.git
cd quantcell
bash scripts/install.sh --minimal   # installs uv/bun toolchains + deps, then starts both services
```

`scripts/install.sh` modes: `--minimal` (minimal deps) / `--full` (full deps) / `--extra <pkg>` (optional groups). Note that `--minimal` replaces `backend/pyproject.toml` with `backend/pyproject-minimal.toml` (the original is kept as `pyproject-full.toml.bak`), so the working tree becomes dirty.

Dev services are managed through the Makefile:

```bash
make dev-start      # backend (uvicorn, 8000) + frontend (vite, 5173) in the background
make dev-status     # check running status
make dev-stop       # stop services
```

Ports: backend `8000`, frontend `5173`. The backend port is allocated from the `fastapi` range in `core/port_manager.py`, i.e. **only 8000–8009 are usable**; anything outside that range or already occupied fails to start.

### 2.3 Manual installation

**Backend**

```bash
cd backend
uv sync                        # install deps and generate the quantcell CLI entry
uv run python init_db.py       # initialize the database (schema + command-style migrations)
```

**Frontend**

```bash
cd frontend
bun install
```

**Start**

```bash
cd backend && uv run python main.py --host 0.0.0.0 --port 8000   # API docs: http://localhost:8000/docs
cd frontend && bun run dev                                       # http://localhost:5173, proxies to 8000
```

`python main.py` runs `init_db()` before serving; plain `uvicorn main:app` skips that step.

### 2.4 Desktop client

Desktop builds reuse the same `frontend/` code in a Tauri 2 shell, with the local backend (FastAPI + Rust kernel) packaged by PyInstaller as a sidecar (`--onedir`). `local` mode needs no login and talks to the sidecar directly; `remote` mode connects to a remote server.

| Platform | Package | Where it comes from |
|----------|---------|---------------------|
| Windows x86_64 | `QuantCell_<ver>_x64-setup.exe` (NSIS) | CI (`desktop-build`), attached to the GitHub Release |
| Linux x86_64 | `QuantCell_<ver>_amd64.deb` / `.AppImage` | CI (`desktop-build`), attached to the GitHub Release |
| macOS arm64 / x86_64 | `.app` / `.dmg` | **local self-build only** — no CI package |

- macOS builds are produced locally by users: official channels do not ship signed/notarized macOS installers; to distribute builds, sign and notarize them with your own Apple Developer ID. Build with `bash desktop/scripts/build-backend.sh` + `bunx @tauri-apps/cli build --config '{"bundle":{"createUpdaterArtifacts":false}}'`; macOS is not covered by the auto-updater (`latest.json` only contains Windows/Linux entries).
- CI packaging: `.github/workflows/desktop-build.yml`, triggered by `workflow_dispatch`, `v*` tags, or `release-bump` via `workflow_call`.
- Gatekeeper / SmartScreen: macOS first launch via right-click → Open (or `xattr -dr com.apple.quarantine`); Windows: "More info" → "Run anyway".

Details: [desktop/README.md](desktop/README.md).

### 2.5 CLI at a glance

`uv sync` generates the `quantcell` command (16 groups): `account`, `agent`, `backtest`, `data`, `factor`, `jobs`, `market`, `migrate`, `news`, `plugin`, `research`, `rl`, `strategy`, `tests`, `web`, `worker`.

| Task | Command |
|------|---------|
| List strategies | `quantcell strategy list` |
| Generate a strategy with AI | `quantcell strategy generate --requirement "buy on dual MA golden cross" --name my_strategy` |
| Run a backtest | `quantcell backtest run -s dual_ma --instrument-ids BTCUSDT.BINANCE --timeframes 1h --initial-capital 100000` |
| Backtest a stock (daily only) | `quantcell backtest run -s dual_ma --instrument-ids 600000.XSHG --timeframes 1d` |
| Backtest CFFEX index futures (daily only) | `quantcell backtest run -s dual_ma --instrument-ids <IF/IH/IC/IM + 4-digit contract>.CFFEX --timeframes 1d` |
| Download Binance archive data | `quantcell data archive download -k aggTrades -m spot -s BTCUSDT --start 2024-01-01 --end 2024-01-02` |
| Check data quality | `quantcell data quality check -s BTCUSDT -i 1d --start 20240101 --end 20241231` |
| Import from CSV | `quantcell data import csv <file> -i 1m` |
| Fetch market data | `quantcell market fetch --symbol BTCUSDT --interval 1h` |
| Train an RL model (crypto only) | `quantcell rl train -s BTCUSDT -a ppo -t 100000 -r sharpe` |
| Full RL lifecycle | `quantcell rl lifecycle -s BTCUSDT` |
| Start a worker | `quantcell worker start <worker_id>` |
| List workers | `quantcell worker list-workers` |
| List accounts | `quantcell account list` |
| Migrate database | `quantcell migrate -y` |
| Run unit tests | `quantcell tests main --unit` |
| Install a plugin | `quantcell plugin install --zip x.zip` |

Notes:

- `quantcell data download` is deprecated and exits with an error; use `quantcell data archive download` or the data-management page in the UI.
- Backtest symbols are **full instrument IDs** (`BTCUSDT.BINANCE`, `BTCUSDT-PERP.BINANCE`, `600000.XSHG`, `IF<contract>.CFFEX`). `--trading-mode` / `--market` / `--base-currency` no longer exist: asset class, venue and instrument class are derived from the ID.

Python API equivalent:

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
print(result)  # dict: return, max drawdown, fills, equity curve ...
```

Backtests run on the unified Rust kernel by default; three execution paths (unified kernel / legacy engine / Python fallback) are selected via `engine_config['runner']` and all produce the same `BacktestResult` contract.

## 3. Versioning & Releases

- **Single source of truth**: the repository-root `VERSION` file. Three declarations follow it — `backend/pyproject.toml`, `backend/pyproject-minimal.toml`, `desktop/src-tauri/Cargo.toml` — plus the package entries in `backend/uv.lock` and `desktop/src-tauri/Cargo.lock`.
- Two places are checked but never rewritten: `frontend/package.json` stays at the placeholder `0.0.0` (the real version is injected at build time from `VERSION`), and `desktop/src-tauri/tauri.conf.json` must not declare a version (Tauri falls back to `Cargo.toml`).
- Local commands:

  ```bash
  make version                        # check: fails if VERSION and the declarations drift
  make version v=0.1.0-alpha.2        # write VERSION + 3 declarations + refresh both lockfiles
  make next-version c=rc b=minor      # compute the next version (prints only, writes nothing)
  ```

- CI gates: `version-check` runs `sync_version.py --check` on every PR/push to `main`/`develop`; `desktop-build` has a tag gate that aborts when the tag does not match `VERSION`.
- **Release entry point**: Actions → **release-bump** → Run workflow, with four inputs — `channel` (`alpha` / `beta` / `rc` / `release`), `bump` (`auto` / `patch` / `minor` / `major`), `platform` (`both` / `linux` / `windows`), `dry_run` (default **true**). It computes the next version with `scripts/next_version.py`, writes it with `sync_version.py --set`, commits + tags + pushes the **current branch**, then calls `desktop-build` via `workflow_call` and publishes the installers.
- `release-bump` only runs on branches and refuses `main`/`master`; release commits reach `main` through a PR (or a maintainer running `make version v=...` locally). Pushing a `v*` tag manually still triggers `desktop-build`, but tags pushed by `GITHUB_TOKEN` do not trigger workflows — that is why the chain uses `workflow_call`.
- Release assets: Windows `-setup.exe` (NSIS), Linux `.deb` / `.AppImage`, plus updater manifests `latest.json`, `latest-mirror.json`, `latest-downloads.json`, published only to GitHub Release (no self-hosted mirror upload). macOS is absent by design (local self-build only).

## 4. Supported Markets & Known Limitations

The capability matrix lives in `backend/markets/capabilities.py`; anything not explicitly `ready` is disabled, and the API returns the reason code (e.g. `worker_asset_class_not_supported`).

| Feature | Ready | Disabled / notes |
|---------|-------|------------------|
| Backtest | crypto `BINANCE` / `OKX` × spot / swap, `1m` / `5m` / `15m` / `30m` / `1h` / `4h` / `1d` | other venues/instrument classes are disabled |
| Backtest | stocks `XSHG` / `XSHE` / `XNYS` / `XNAS` equity — **daily bars only** | other exchanges: `stock_backtest_not_ready` |
| Backtest | futures `CFFEX` / `SHFE` / `DCE` / `CZCE` / `INE` / `GFEX` (index + commodity futures) — **daily bars only** | other combinations: `futures_backtest_not_ready` |
| Worker / paper / live | crypto `BINANCE` / `OKX` **perpetual only** | spot/leverage: `worker_spot_execution_not_ready`; stocks/futures: `worker_asset_class_not_supported`; OKX mainnet: `okx_live_not_ready` (Demo/testnet only) |
| Research / factor / ensemble / alerts | crypto only | `research_asset_class_not_ready`, `ensemble_asset_class_not_ready`, `alert_asset_class_not_supported` |
| Data collection | crypto + stocks + futures (`CFFEX` / `SHFE` / `DCE` / `CZCE` / `INE` / `GFEX`, **daily bars only**) | other venues/instrument classes are disabled |

Hard limitations to keep in mind:

- **Daily bars only for stocks and futures.** Minute-level bars, tick data and level-2 book matching are not in scope for these asset classes.
- **Paper/live is crypto-perpetual only**, on Binance and on OKX Demo (`trading_mode=testnet`); OKX mainnet is rejected by `ensure_worker_trading_mode` with `okx_live_not_ready`. Paper streams the venue's USDT-M perpetual feed (Binance `fapi` / OKX v5 swap).
- **SQLite is single-writer**: one backend replica, no `--scale`, no network filesystems for `/data`.
- **Coin-margin accounting is approximate**: `contract_size` is not yet applied to notional/PnL (see the `ponytail:` note in `backtest/engine_service.py`).
- **No plugin sandbox**: plugins are imported into the API process with full privileges.
- **Custom indicators need bubblewrap** on Linux and are **unavailable inside Docker** (the container lacks user-namespace and mount capabilities, so indicator analysis fails closed — known limitation; use the desktop app or bare-metal Linux).
- LLM strategies in backtest require recorded replay data (`ReplayMissError` otherwise); no real LLM call is made.

## 5. Authentication & Configuration

- `config.toml` requires `[app].secret_key` and the `[security]` block (`auth_enabled`, `allow_register`); optional sections such as `[capabilities]`, `[logging]`, and `[jobs]` are also read where documented. The backend reads the JWT secret **only** from this file — there is no environment-variable override. It is loaded once per process, so restart the backend after editing it.
- `APP_ENV=production` (the Docker default) makes JWT validation mandatory; `security.auth_enabled=false` expresses intent only. There is no built-in default admin: the first user is created by `./scripts/docker-install.sh init` via `/api/v1/auth/register`, after which self-registration is disabled (`QC_ALLOW_REGISTRATION`).
- Rotating `secret_key` invalidates every issued token, which forces all users to log in again.
- Health endpoints: `/health` is the liveness probe — it returns `status`, `service`, and an in-memory `engine` snapshot (no database query); readiness is `/api/v1/system/health`, which actually queries the database.
- Capability flags (`live_trading`, `agent_gateway`, `mcp_server`) resolve in the order env (`QUANTCELL_CAPABILITY_<NAME>`) > `config.toml [capabilities]` > built-in default. `live` and `testnet` modes require `live_trading`; `paper` is always allowed.
- Exchange credentials are stored encrypted and managed with `quantcell account add|list|remove`. Keys are never written in plaintext or logged; grant trade-only permissions (no withdrawals) on the exchange side.
- Docker deployment configuration (`QC_HTTP_PORT`, timezone, admin bootstrap, `QC_LIVE_TRADING`, `QC_CORS_ORIGINS`) is documented in [docs/zh/deployment/docker.md](docs/zh/deployment/docker.md).

## 6. Testing

```bash
make backend-ci-test        # pytest: tests/unit/backtest + tests/conformance + tests/integration
                            # (CI also runs tests/unit/db — see .github/workflows/backend-tests.yml)
make backend-test           # pytest: full tests/
make frontend-test          # vitest (bun run test)
make lint                   # ruff check + eslint
node docs/testing/check-coverage.mjs   # route ↔ verification-doc gate, must be green
python scripts/sync_version.py --check # version drift gate
```

- Backend coverage gate: `fail_under = 57` (`backend/pyproject.toml`).
- Engine contract regressions surface first in `tests/conformance/`; after changing the Rust engine, reinstall it (`uv sync --reinstall-package <engine package>`) before debugging.
- Page-level verification protocol (packaged build, L1 smoke / L2 functional, evidence format): [docs/testing/README.md](docs/testing/README.md).

## 7. Documentation & Contributing

| Document | Contents |
|----------|----------|
| [Documentation site](https://pengwow.github.io/QuantCell/zh/) | installation, architecture, backtesting, paper/live, RL, data, desktop |
| [docs/zh/deployment/docker.md](docs/zh/deployment/docker.md) / [docs/en/deployment/docker.md](docs/en/deployment/docker.md) | Docker deployment, configuration, backup/restore, troubleshooting |
| [desktop/README.md](desktop/README.md) | desktop development, CI packaging, macOS self-build, browser verification |
| [docs/testing/README.md](docs/testing/README.md) + [docs/testing/MANIFEST.md](docs/testing/MANIFEST.md) | page-level verification docs and the route coverage gate |
| [CHANGELOG.md](CHANGELOG.md) | release notes |
| [AGENTS.md](AGENTS.md) | repository architecture notes and contribution rules (including agent conventions) |

Repository layout:

```
backend/    FastAPI service + business domains (strategy, backtest, worker, rl, agent, factor, collector, jobs)
frontend/   React 19 + TypeScript + Vite (bun)
desktop/    Tauri 2 shell + PyInstaller sidecar build scripts
docker/     Dockerfile (backend + web targets), nginx config, engine wheels drop-in
docs/       documentation site sources (zh / en), deployment, testing protocol
scripts/    install.sh, docker-install.sh, version tooling
i18n/       backend translations
```

When you add or change a page/feature, update the matching `docs/testing/pages/<area>.md` verification steps in the same change and register new routes in `docs/testing/MANIFEST.md`; `node docs/testing/check-coverage.mjs` must stay green.

Licensed under the [Apache License 2.0](LICENSE).
