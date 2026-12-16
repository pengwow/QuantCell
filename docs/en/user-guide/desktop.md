---
title: Desktop Client
description: Tauri 2 + PyInstaller sidecar desktop app — installers, modes, and packaging
---

# Desktop Client

## Architecture

The desktop app has two layers:

- **Tauri 2 shell**: reuses the same `frontend/` React code from this repo,
  with cross-platform windows and system tray
- **backend sidecar**: the local `backend` (FastAPI + Rust kernel) packaged by
  PyInstaller into a single-file binary, started and stopped automatically
  with the desktop app

```
QuantCell.app
├── Tauri shell (React frontend)
└── quantcell-backend (sidecar binary, PyInstaller onefile)
        └── bundled FastAPI + Rust kernel + DuckDB
```

## Run modes

| Mode | Description |
|------|-------------|
| `local` | uses the bundled sidecar backend, no login, all data local |
| `remote` | connects to a remote QuantCell server (team / cloud deployments) |

## Installers

| Platform | Architecture | Package |
|----------|--------------|---------|
| Windows | x86_64 | `QuantCell_<ver>_x64.msi` / `.exe` |
| Linux | x86_64 | `quantcell_<ver>_amd64.deb` / `.AppImage` |

**Download location**: GitHub Actions artifacts (`quantcell-desktop-*`),
generated automatically on `v*` tags. Version bump + packaging can be done in one run
(Actions → release-bump → Run workflow, dry-run by default).

**Unsigned binary prompts**: Windows: click "Run anyway" when prompted about an
unknown publisher.

macOS has **no CI installer**: macOS builds are produced locally by users, and official
channels do not ship signed/notarized macOS installers; to distribute builds, sign and
notarize them with your own Apple Developer ID (see below for the local build).

## macOS self-build

Requires macOS + Xcode Command Line Tools + Rust stable + bun:

```bash
cd backend && uv sync --frozen --no-dev && cd ..
bash desktop/scripts/build-backend.sh   # PyInstaller sidecar (3-5 min on first run)
bash desktop/scripts/fetch-uv.sh

cd desktop && bunx @tauri-apps/cli build \
  --config '{"bundle":{"createUpdaterArtifacts":false}}'
```

The output lands in `desktop/src-tauri/target/release/bundle/macos/`. Limitations:

- Gatekeeper: first launch via right-click → Open, or
  `xattr -dr com.apple.quarantine` to clear the quarantine flag
- No auto-update: the release `latest.json` only carries windows / linux entries, so
  upgrades require rebuilding and overwriting the app
- `createUpdaterArtifacts` is disabled because the local machine has no
  `TAURI_SIGNING_PRIVATE_KEY` (CI injects it); leaving it on fails at the signing step,
  and macOS updater artifacts are not published anyway

## Local development

```bash
make desktop-build   # Tauri release build (builds the frontend first)
make desktop-run     # open the .app
make desktop         # clean → build → run (most common)
make desktop-kill    # stop leftover desktop processes
make desktop-clean   # kill + clear Rust target + frontend cache
```

Desktop development requires the Rust toolchain (Tauri 2). Full details in
[desktop/README.md](https://github.com/pengwow/quantcell/blob/main/desktop/README.md).

Build internals (sidecar packaging, externalBin wiring) are driven by:

- `desktop/scripts/build-backend.sh` — PyInstaller packaging of the backend
- `desktop/src-tauri/tauri.conf.json` — sidecar declaration and bundle config
- `.github/workflows/desktop-build.yml` — CI packaging (workflow_dispatch / v* tags / release-bump call)
- `.github/workflows/release-bump.yml` — manual release: channel-based version bump, tag, then package
