# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Versions follow the release-channel state machine used by `scripts/next_version.py`
(`alpha` → `beta` → `rc` → stable).

## [Unreleased]

## [0.1.0-alpha.1] - 2026-12-27

### Added

- **Unified kernel**: backtest, paper and live trading run the same Rust per-bar main loop
  (`BarLifecycle::on_bar_closed`); modes differ only in the data pump and execution sink, so
  backtest and live semantics stay aligned. The unified kernel is the default backtest path
  (`engine_config['runner']` = `kernel`); the legacy runner and the pure-Python loop remain as
  fallbacks.
- **Multi-asset daily-bar backtests**: equities on XSHG / XSHE / XNYS / XNAS and CFFEX index
  futures (IF) can be backtested on `1d` bars, alongside crypto spot/perp. An explicit market
  capability matrix (`backend/markets/capabilities.py`) disables unsupported
  asset-class/venue/instrument-class combinations and returns a reason code for each.
- **Docker one-command install** (`scripts/docker-install.sh init`): two containers
  (`backend` + `web`), generated `.env` and `config/config.toml` (the only source of the JWT
  secret), admin bootstrap with random password, plus `status` / `logs` / `backup` / `restore` /
  `upgrade` / `uninstall` operations. The full image is ~6.4GB.
- **Single-source versioning**: the repository-root `VERSION` file drives three declarations
  (`backend/pyproject.toml`, `backend/pyproject-minimal.toml`, `desktop/src-tauri/Cargo.toml`)
  and both lockfiles, with `make version` / `make next-version` and a `version-check` CI gate.
- **Manual `release-bump` workflow**: computes the next version by channel and bump, writes it,
  commits + tags + pushes the current branch, then packages the desktop installers through
  `workflow_call` of `desktop-build` (inputs: `channel`, `bump`, `platform`, `dry_run`;
  `dry_run` defaults to on, and `main`/`master` are refused).
- **OKX Demo (testnet) USDT perpetual execution**: worker / paper / live trading can select OKX
  USDT perpetual in Demo mode; OKX mainnet is still rejected (`okx_live_not_ready`). The worker
  exchange selector is driven by the market capability matrix.
- **Futures data workflow**: CFFEX index futures and commodity futures (SHFE / DCE / CZCE / INE /
  GFEX) daily-bar collection, quality checks and archive details, the data-management panes,
  main-continuous contract browsing (`/data/futures/main`) and daily backtests for the five
  commodity exchanges. Futures remain daily bars only.
- **Data management and chart updates**: venue-aware stock / futures quotes and instrument
  filters, multi-exchange chart switching and persisted chart preferences, unified
  `QcTooltip` / `GlobalTitleTip` hover tips, and more complete model-detail fields.
- **Internationalization gate**: `i18n:keys` audits missing keys, placeholder mismatches and
  static `t()` references across zh-CN / en-US and runs in CI and pre-commit; disabled reason
  codes have explicit bilingual key maps.
- **Agent workbench**: per-node tool-call status and result folding, cleaned-up intent entry
  points, and Bearer authentication for agent session/tool/history APIs.

### Changed

- **macOS builds locally**: official channels no longer ship a macOS package, so macOS is
  built by users on their own machine (`bash desktop/scripts/build-backend.sh` +
  `bunx @tauri-apps/cli build`); to distribute it, sign and notarize with your own Apple
  Developer ID. macOS is not covered by the auto-updater; Windows and Linux remain CI-built.
- `axon-quant` minimum raised to `>= 0.30.0`; Docker images, CI pinned refs and `uv.lock` are
  aligned.
- Docker smoke tests run on pull requests; single-platform release manifest aggregation fixed;
  Docker nginx resolves its upstream per request.
- Release workflow no longer stages or rsyncs packages to the self-hosted mirror (its network
  is too slow for multi-hundred-MB installers); manifests now use GitHub Release URLs only.

### Fixed

- CFFEX index-futures expiry-date rule fallback and official-parameter parsing validation.
- Commodity-futures data normalization: CZCE `YYYYMMDD` dates, invalid zero-price rows, DCE
  turnover warnings and expiry-source tracking.
- Extension settings list no longer calls `/api/v1/api/v1/extensions` (404) after the API
  client's `/api/v1` base URL was applied twice.
- Desktop sidecar no longer creates a data directory inside the application bundle; packaged
  runs resolve its default database directory from `QUANTCELL_DATA_DIR`, fixing `.app` startup
  when Tauri omits the empty `_internal/data` directory.
- Windows desktop builds no longer try to compile the unsupported `uvloop` package: its uv
  override now carries the non-Windows platform marker matching ccxt and uvicorn.
- Windows builds pin `cryptography<50.0.2` to avoid the `abi3t` wheel selecting a
  free-threaded `python3t.dll` dependency; other platforms stay on 50.0.2.
- Sidecar self-check waits for the process to exit before removing its temporary directory
  (fixing Windows `Device or resource busy`) and treats the expected win32 no-sandbox preview
  rejection as a platform skip.
- Linux AppImage bundling in CI works without FUSE, skips stripping system libraries with
  `.relr.dyn` sections, and exposes all sidecar directories containing shared libraries to
  linuxdeploy via absolute `LD_LIBRARY_PATH` entries (`libfuse2`, `APPIMAGE_EXTRACT_AND_RUN=1`,
  `NO_STRIP=true`).
- Fetching the bundled uv binary on Windows falls back to the bundled bsdtar
  (`System32\tar.exe`) or Python `zipfile` when `unzip` is unavailable in the runner's Git Bash.
- Windows desktop releases bundle only the NSIS `-setup.exe` (with updater signature): WiX/MSI
  rejects non-numeric prerelease identifiers such as `alpha.1`.
- Desktop CI artifacts exclude the intermediate `.AppDir` and `linuxdeploy` tool AppImages, so
  they no longer leak into GitHub Release assets or `latest-downloads.json`.
- Backtest-detail config fields no longer squeeze the instrument column; the strategy editor
  code area fills the remaining height.

### Documentation

- README (EN / zh) restructured around Docker quick start, local development, versioning and
  releases, supported markets and limitations, authentication/configuration, testing, and
  documentation entry points.
- New Docker deployment page (`docs/{zh,en}/deployment/docker.md`) published in the docs site,
  covering configuration, backup/restore, market limitations, the Docker indicator-sandbox known
  limitation and troubleshooting.
- Clarified that plugins run in-process with host privileges (no sandbox), that the default
  runtime database is SQLite (`DB_TYPE=duckdb` is optional), and that schema advances through
  `create_all` + command-style migrations — `alembic upgrade head` must not be used.
- Market capability facts, macOS build/signing wording, futures data-management validation pages.
- Added this changelog.

### Known limitations

- Stocks and futures support **daily bars only**; no minute-level, tick or order-book matching.
- Worker / paper / live trading support crypto **Binance perpetual and OKX Demo (testnet) USDT
  perpetual**; OKX mainnet execution is rejected (`okx_live_not_ready`), and spot execution is
  disabled.
- Research, factors, ensemble and indicator alerts are crypto-only.
- Coin-margin accounting is approximate (`contract_size` is not yet applied to notional/PnL).
- macOS desktop builds are unsigned and notarization-free; Windows builds are unsigned.

[Unreleased]: https://github.com/pengwow/quantcell/compare/v0.1.0-alpha.1...HEAD
[0.1.0-alpha.1]: https://github.com/pengwow/quantcell/releases/tag/v0.1.0-alpha.1
