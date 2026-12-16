---
title: 桌面客户端
description: Tauri 2 + PyInstaller sidecar 桌面端 — 安装包、运行模式与打包
---

# 桌面客户端

## 架构

桌面端由两层组成：

- **Tauri 2 壳**：复用仓库同一套 `frontend/` React 代码，跨平台窗口与系统托盘
- **backend sidecar**：本地 `backend`（FastAPI + Rust 内核）通过 PyInstaller 打包为
  单文件二进制，随桌面端自动拉起与关闭

```
QuantCell.app
├── Tauri 壳（React 前端）
└── quantcell-backend（sidecar 二进制，PyInstaller onefile）
        └── 内嵌 FastAPI + Rust 内核 + DuckDB
```

## 运行模式

| 模式 | 说明 |
|------|------|
| `local` | 使用内嵌 sidecar 后端，免登录，数据全在本地 |
| `remote` | 连接远端 QuantCell 服务，适合部署在云服务器的团队场景 |

## 安装包

| 平台 | 架构 | 安装包 |
|------|------|--------|
| Windows | x86_64 | `QuantCell_<ver>_x64.msi` / `.exe` |
| Linux | x86_64 | `quantcell_<ver>_amd64.deb` / `.AppImage` |

**下载位置**：GitHub Actions artifacts（`quantcell-desktop-*`），tag `v*` 触发时自动生成；
版本递进与出包可一次完成（Actions → release-bump → Run workflow，默认 dry-run）。

**未签名提示**：Windows 提示未知发布者时点击「仍要运行」。

macOS **不提供 CI 安装包**：macOS 版本由用户在本机构建，官方渠道不提供签名/公证的 macOS
安装包；如需对外分发，请使用自己的 Apple Developer ID 完成签名与公证（本机构建见下节）。

## macOS 自构建

需要 macOS + Xcode Command Line Tools + Rust stable + bun：

```bash
cd backend && uv sync --frozen --no-dev && cd ..
bash desktop/scripts/build-backend.sh   # PyInstaller sidecar（首次 3-5 分钟）
bash desktop/scripts/fetch-uv.sh

cd desktop && bunx @tauri-apps/cli build \
  --config '{"bundle":{"createUpdaterArtifacts":false}}'
```

产物在 `desktop/src-tauri/target/release/bundle/macos/`。限制：

- Gatekeeper：首次打开用右键 →「打开」，或 `xattr -dr com.apple.quarantine` 解除隔离
- 不参与自动更新：Release 的 `latest.json` 只含 windows / linux，升级需重新自构建覆盖安装
- 关闭 `createUpdaterArtifacts` 是因为本机没有 CI 的 `TAURI_SIGNING_PRIVATE_KEY`，
  开着会在签名阶段直接失败；macOS 的更新包本身也不发布

## 本地开发

```bash
make desktop-build   # Tauri release build（自动先构建前端）
make desktop-run     # 打开 .app
make desktop         # clean → build → run（最常用）
make desktop-kill    # 停止桌面端残留进程
make desktop-clean   # kill + 清 Rust target + 前端缓存
```

桌面端开发需要 Rust 工具链（Tauri 2）。详细说明见仓库
[desktop/README.md](https://github.com/pengwow/quantcell/blob/main/desktop/README.md)。

构建细节（sidecar 打包、externalBin 配置）由以下文件驱动：

- `desktop/scripts/build-backend.sh` —— PyInstaller 打包 backend
- `desktop/src-tauri/tauri.conf.json` —— sidecar 声明与打包配置
- `.github/workflows/desktop-build.yml` —— CI 打包（workflow_dispatch / v* tag / release-bump 调用）
- `.github/workflows/release-bump.yml` —— 手动发版：按通道算版本、落位、打 tag 后出包
