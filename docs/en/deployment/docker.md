---
title: Docker deployment (web)
description: One-command backend + web installation, configuration, backup/restore and troubleshooting
---

# Docker deployment (web)

The web edition runs as two containers: `backend` (FastAPI + engine, drives workers in-process)
and `web` (nginx, serves the built frontend and reverse-proxies `/api` and `/ws` on the same
origin). Only one HTTP port of `web` is exposed.

```
browser ──▶ web:8080 (nginx, non-root)
              ├─ /            → frontend dist (SPA fallback)
              ├─ /api/        → backend:8000 (SSE unbuffered, read timeout 3600s)
              └─ /ws/         → backend:8000 (WebSocket upgrade)
           backend:8000 (python:3.15-slim, uid 10001)
              ├─ /data                         ← volume qc-data
              └─ /app/backend/data/installed_plugins ← volume qc-plugins
```

## Prerequisites

- Docker Engine 24+ / Docker Desktop with `docker compose` v2
- ≥ 15GB free disk (the full image pulls torch's CUDA runtime deps: ~6.4GB final, ~6.2GB venv,
  plus extra space during the build)
- No host Python / Node / uv required
- amd64 images only: on arm64 hosts (Apple Silicon, ARM servers) add `platform: linux/amd64`
  to both services in `compose.yaml` and run under emulation — PyPI has no linux-aarch64 wheel
  for `axon-quant`
- If the host disables unprivileged user namespaces (or seccomp blocks `unshare`/`mount`), custom
  indicators inside the container fail closed; this is a known limitation — see "Known limitations
  → the indicator sandbox does not work inside Docker"

## One-command install

```bash
git clone <repo> && cd QuantCell
./scripts/docker-install.sh init
```

The script will:

1. check docker / compose / port availability / disk space
2. generate `.env` (ports, timezone, admin account + random password)
3. generate `config/config.toml` (random 64-hex JWT secret; **the backend reads the secret only from this file**)
4. run `docker compose build && up -d`
5. wait until `/api/v1/system/health` becomes healthy
6. call `/api/v1/auth/register` to create the admin, then disable self-registration and restart the backend
7. verify the admin login and print the access URL

Then open `http://localhost:8080`; the admin password is `QC_ADMIN_PASSWORD` in `.env`.

> Do not bypass the script with `docker compose up -d`: `./config/config.toml` is a **file-level**
> bind mount. When the file is missing, Docker creates a directory, the container cannot read the
> config, and JWT falls back to a per-process temporary key.

## Configuration (`.env`)

| Variable | Default | Description |
|---|---|---|
| `QC_HTTP_PORT` | `8080` | the only exposed port (mapped to web's 8080) |
| `QC_BACKEND_PORT` | `8000` | **fixed at 8000, changing it has no effect**: `compose.yaml` hard-codes the value and `docker/nginx.conf` proxies to `backend:8000`. Reachable inside the container network only |
| `QC_TIMEZONE` | `Asia/Shanghai` | container `TZ` and `APP_TIMEZONE` |
| `QC_ADMIN_USER` / `QC_ADMIN_PASSWORD` | `admin` / random | admin created during the first `init` |
| `QC_IMAGE_TAG` | `local` | image tag |
| `QC_ENGINE_SOURCE` | `pypi` | informational only; whether a local wheel is used depends on the contents of `docker/wheels/` |
| `QC_LIVE_TRADING` | `true` | maps to `QUANTCELL_CAPABILITY_LIVE_TRADING`; set `false` for public deployments |
| `QC_ALLOW_REGISTRATION` | `false` | keep self-registration after the admin bootstrap |
| `QC_CORS_ORIGINS` | empty | not needed behind the same-origin proxy; only when the backend port is exposed separately |

`config/config.toml` only contains `[app].secret_key` and `[security]`; everything else uses
in-code defaults. After editing `config.toml` run `docker compose restart backend` (configuration
is a process-level singleton, it is not hot-reloaded).

### Ports

- The host only cares about `QC_HTTP_PORT` (default 8080 → web container's 8080).
- The `backend` container listens on a fixed port 8000 and is not published to the host; nginx
  hard-codes the upstream (`proxy_pass http://backend:8000` in `docker/nginx.conf`).
- Changing the backend port is therefore not an `.env` change: you would have to update
  `QC_BACKEND_PORT` in `compose.yaml`, the three `proxy_pass` entries in `docker/nginx.conf`
  and the image `HEALTHCHECK` together. Don't unless you must.
- If the port is taken, change `QC_HTTP_PORT` and re-run `docker compose up -d`.

## Authentication

- compose pins `APP_ENV=production`: `security.auth_enabled=false` no longer applies and JWT
  validation is enforced.
- There is no "default admin", only the `users` table; the first account is created by the
  install script.
- Once registration is closed, `POST /api/v1/auth/register` is rejected; add users while logged
  in, or set `allow_register = true` and restart.
- Rotating `secret_key` invalidates every issued token (use it to force a re-login for everyone).

## Data and volumes

| Volume | Container path | Contents |
|---|---|---|
| `quantcell_qc-data` | `/data` | SQLite DB (`/data/quantcell_sqlite.db`), market parquet (`/data/data/source`), logs (`/data/logs`), strategies (`/data/strategies`), LLM replay, MPL cache |
| `quantcell_qc-plugins` | `/app/backend/data/installed_plugins` | plugin code |
| host `./config/config.toml` | `/app/backend/config.toml` (read-only) | JWT secret and security switches |

Do not mount all of `backend/data`: it also contains the committed
`binance_um_leverage_brackets.json` (margin-bracket snapshot), which an empty volume would hide.

## Database and migrations

- Runtime schema = `Base.metadata.create_all` + the command-style migrations in
  `collector/db/migrations.py`.
- The container entrypoint runs `python init_db.py` first, which adds the two standalone tables
  (`thinking_chains`, `strategy_history`) that `create_all` misses, and only then starts
  `python main.py`.
- **Never run `alembic upgrade head`**: the database was created by `create_all` and has no
  `alembic_version` baseline, so `upgrade` fails on existing tables. `alembic/` is historical DDL
  only.
- After an image upgrade the schema advances through startup migrations; migrations are
  command-style and not wrapped in a single transaction — **back up before upgrading**.

## Operations

```bash
./scripts/docker-install.sh status       # containers + health
./scripts/docker-install.sh logs [web]   # follow logs
./scripts/docker-install.sh backup       # export DB + strategies + config via the SQLite backup API
./scripts/docker-install.sh restore backups/quantcell-<ts>.tar.gz
./scripts/docker-install.sh upgrade      # backup -> build --pull -> up -d -> wait for health
./scripts/docker-install.sh uninstall    # stop containers, keep volumes and config
./scripts/docker-install.sh uninstall --purge --yes   # also delete data volumes and local config
```

Backups use SQLite's online backup API (not `cp`); the archive layout is fixed:

```
quantcell_sqlite.db   # restored to /data/quantcell_sqlite.db
strategies/           # restored to /data/strategies
config.toml           # restored to /app/backend/config.toml
```

`restore` stops the backend first, unpacks, runs `PRAGMA integrity_check`, then starts and waits
for health.

## Engine source

- Default: `uv pip install --no-deps --index-url https://pypi.org/simple axon-quant==0.30.0`.
  The explicit `--index-url` matters: many private PyPI mirrors do not carry this package.
- For offline builds or engine commits not yet published to PyPI, drop
  `axon_quant-0.30.0-*.whl` into `docker/wheels/`; the build prefers the local wheel.
- The wheel platform tag is `manylinux_2_38_x86_64`: the base image needs glibc ≥ 2.38 (trixie
  satisfies this), and **there is no linux-aarch64 wheel on PyPI** — arm64 machines must use
  `platform: linux/amd64` emulation.

## Health checks

- The image `HEALTHCHECK` calls `/api/v1/system/health` (queries the database and is on the auth
  whitelist).
- `/health` always returns `{"status":"ok"}` — liveness only, never readiness.
- `web` is probed with `wget http://127.0.0.1:8080/`.

## Known limitations

- **The indicator sandbox does not work inside Docker** (KNOWN LIMITATION): the Linux sandbox
  for custom indicators runs `bwrap --unshare-all`, which needs two capabilities — creating a
  **user namespace** and performing **mounts**. Neither is available in a container by default:
  - the AppArmor `docker-default` profile has no `userns` permission, and Ubuntu 24.04+ enables
    `kernel.apparmor_restrict_unprivileged_userns=1`, so `clone(CLONE_NEWUSER)` returns EPERM;
  - even past that, the default seccomp profile only allows
    `mount`/`umount2`/`unshare`/`open_tree`/`move_mount` for processes holding `CAP_SYS_ADMIN`,
    so bwrap's bind mounts are still rejected.

  Evidence (`docker inspect` shows the profile mounted and it still fails): see the
  `Smoke test bwrap (KNOWN LIMITATION)` step of CI `Docker Build Smoke`. The symptom is that
  **indicator analysis/preview fails closed** (hard error, no degraded isolation); everything
  else, including backtests and paper trading, is unaffected, and **the desktop app (Tauri) and
  bare-metal Linux are unaffected** — bwrap works there.

  The `Smoke test bwrap` step is marked `continue-on-error: true` in CI as a known limitation and
  does not block the build. Planned fix: use Landlock (already permitted by the default seccomp
  profile via `landlock_*`) to rebuild a filesystem boundary inside the container without userns
  or mount privileges. Do **not** work around it with `seccomp=unconfined` or `CAP_SYS_ADMIN` —
  that opens up the container's whole privilege surface and is a security downgrade.

- The full image is ~6.4GB (CUDA build of torch pulled in by `stable-baselines3`). Slimming requires
  changing the dependency declaration (pin torch to a CPU index or split it into an optional
  extra); out of scope here.
- SQLite is single-writer: one backend replica only, never `--scale`, and never put `/data` on
  NFS/SMB.
- Public deployments should add a TLS terminator in front (or give `web` a certificate) and
  consider `QC_LIVE_TRADING=false`.
- Code in the plugin directory is loaded inside the backend process — equivalent to arbitrary code
  execution. Only install plugins you trust.
- **Market capability boundaries** (matrix in `backend/markets/capabilities.py`):
  - Worker / paper / live support crypto perpetuals only: Binance USDT-M and OKX. OKX starts in
    Demo (`testnet`) mode only — mainnet is rejected by `ensure_worker_trading_mode` with
    `okx_live_not_ready`; spot, stocks and futures cannot be started.
  - Backtests cover crypto spot/perp plus **daily** bars for stocks (XSHG/XSHE/XNYS/XNAS) and
    CFFEX index futures; minute-level, tick and order-book matching are not available for these.
  - Research, factors, ensemble and indicator alerts currently support crypto only.
  - Data collection supports crypto, stocks and futures (CFFEX / SHFE / DCE / CZCE / INE / GFEX;
    daily bars only, DCE falls back to Sina).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Container exits immediately, log says `config.toml` is unreadable | generate the config with the install script; make sure `./config/config.toml` is a file with mode 0644 |
| `/health` returns 200 but every page API returns 401 | expected: `APP_ENV=production` enforces JWT — log in first |
| All sessions are lost after recreating the container | `config.toml` is not mounted or the secret is empty; check the mount and file contents |
| `web` returns 502 | backend is not healthy; check `docker compose logs backend` for `init_db.py` failures |
| `no matching distribution found for axon-quant` | private mirror lacks the package or glibc < 2.38; use a local wheel from `docker/wheels/` |
| Port already in use | change `QC_HTTP_PORT` in `.env` and run `docker compose up -d` |
| Indicator analysis/preview returns 400, log mentions `bubblewrap` / `bwrap` | **Known limitation inside Docker**: the container lacks userns + mount capabilities, so it fails closed. Use the desktop app or bare-metal Linux; do not bypass with `seccomp=unconfined` / `CAP_SYS_ADMIN` |
| Indicator analysis fails with `setting up uid map: Permission denied` | Same cause (AppArmor `userns` restriction + seccomp blocking `mount`); no in-container fix today — the Landlock approach is planned |
| `exec format error` / image refuses to start | amd64 image on an arm64 host; add `platform: linux/amd64` to both services |
| First `build` takes very long or times out | large dependency set + torch CUDA; allow download/build time — a retry reuses layer cache |
| After an upgrade the API returns 500 and logs mention missing tables/columns | startup migration did not finish or was interrupted; back up first, then `docker compose restart backend` to re-run migrations |
