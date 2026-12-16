# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Versions follow the release-channel state machine used by `scripts/next_version.py`
(`alpha` → `beta` → `rc` → stable).

## [Unreleased]

## [0.1.0-alpha.1] - 2026-12-15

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

### Changed

- **macOS builds locally**: official channels no longer ship a macOS package, so macOS is
  built by users on their own machine (`bash desktop/scripts/build-backend.sh` +
  `bunx @tauri-apps/cli build`); to distribute it, sign and notarize with your own Apple
  Developer ID. macOS is not covered by the auto-updater; Windows and Linux remain CI-built.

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
- Added this changelog.

### Known limitations

- Stocks and futures support **daily bars only**; no minute-level, tick or order-book matching.
- Worker / paper / live trading support crypto **Binance perpetual only**; OKX is backtest/collection
  only, and spot execution is disabled.
- Research, factors, ensemble and indicator alerts are crypto-only.
- Coin-margin accounting is approximate (`contract_size` is not yet applied to notional/PnL).
- macOS desktop builds are unsigned and notarization-free; Windows builds are unsigned.

[Unreleased]: https://github.com/pengwow/quantcell/compare/v0.1.0-alpha.1...HEAD
[0.1.0-alpha.1]: https://github.com/pengwow/quantcell/releases/tag/v0.1.0-alpha.1
