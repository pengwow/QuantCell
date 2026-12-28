# QuantCell Desktop (Tauri)

桌面客户端：Rust 壳 + 复用仓库 `frontend/` 的 React 应用 + PyInstaller 打包的 FastAPI sidecar
（`--onedir` 整目录打进 bundle resources，启动不做自解压）。

Web 版与桌面版共用 `frontend/` 同一份代码，仅在 Tauri 壳内激活 `frontend/src/desktop/` 薄适配层
（sidecar 引导、动态端口网络重写、local 免登录、崩溃遮罩、后端模式设置）。

## 环境要求

- Rust 工具链（stable）、Xcode Command Line Tools
- bun
- backend/.venv（在仓库 backend/ 下执行过 `uv sync`）

## 开发

前端复用仓库根目录的 `frontend/` 工程（Vite 固定 5173，strictPort）：

```bash
# 一条命令即可：beforeDevCommand 会自动在 frontend 目录起 Vite dev server
cd desktop && bunx @tauri-apps/cli dev
```

也可分两个终端：`cd frontend && bun run dev`，再 `cd desktop && bunx @tauri-apps/cli dev`。

## CI 打包与发布

`.github/workflows/desktop-build.yml` 构建 **Windows / Linux** 两个平台的安装包。macOS 由用户
在本机构建，官方渠道不提供签名/公证的 macOS 安装包，构建方式见下方「macOS 自构建」。

**触发**（三种入口）：

| 入口 | 用法 |
|------|------|
| 版本递进 + 出包（推荐） | Actions → **release-bump** → Run workflow：选 channel（alpha/beta/rc/release）、bump（auto/patch/minor/major）、platform、dry_run |
| 只出包 | Actions → **desktop-build** → Run workflow：可选 platform（both / linux / windows） |
| 推 tag | `git tag v0.1.0-alpha.1 && git push origin v0.1.0-alpha.1` |

`release-bump` 用 `scripts/next_version.py` 按通道状态机算下一版本（alpha → beta → rc → 正式版），
`sync_version.py --set` 落位 `VERSION`（含 3 处声明 + 两个锁文件），commit + tag + push **当前分支**，
再 `workflow_call` 调 `desktop-build` 出包发 Release。`release-bump` 落位后立即跑
`sync_version.py --check`；`desktop-build` 有 version-gate，tag 与 `VERSION` 不一致直接中止。
`dry_run` 默认开，先看版本与改动预览。

> GITHUB_TOKEN 推的 tag 不会触发新 workflow（GitHub 防递归抑制），所以发版链路必须靠
> `workflow_call` 串联，不能「先推 tag 等 desktop-build 自己跑」。

**产物**：tag 运行会在 Actions 运行页 → Artifacts 留 `quantcell-desktop-*`，含 Windows
`-setup.exe`（nsis）、Linux `.deb` + `.AppImage`；同时把安装包与 updater manifest
（`latest.json` / `latest-mirror.json` / `latest-downloads.json`）发到 GitHub Release。
Windows 不产 `.msi`：WiX/MSI 只接受纯数字的预发布版本标识，`0.1.0-alpha.1` 这类 semver
预发布号会被拒绝，故 Windows 固定只打 NSIS。安装包只发到 GitHub Release，不再 rsync 上传到
自有服务器（`latest-mirror.json` 中的 URL 也指向 GitHub Release）。

**平台筛选**：`platform` 输入为 both（默认）/ linux / windows。Windows / Linux 均为 x86_64；
PyInstaller 不能交叉编译，各平台包只能在对应 runner 上构建。

**未签名说明**（Windows 暂未配置代码签名）：
- Windows：SmartScreen 提示 →「更多信息」→「仍要运行」
- 签名 / 公证为后续待办，需 workflow secrets 配置 Windows 证书

**CI 内构建流程**：checkout → Linux 系统依赖（仅 ubuntu）→ rust/bun/uv 工具链 →
四层缓存（cargo / uv / pyinstaller / sidecar 产物）→ `bash desktop/scripts/build-backend.sh <triple>`
→ `bunx @tauri-apps/cli build`（自动执行 beforeBuildCommand `cd ../frontend && bun install && bun run build`）
→ upload artifact。sidecar 二进制命中缓存（key: backend/uv.lock + pyproject.toml + build 脚本 hash）时跳过 PyInstaller。

## macOS 自构建（不经 CI）

官方渠道不提供 macOS 安装包：macOS 版本由用户在本机构建；如需对外分发，请使用自己的
Apple Developer ID 完成签名与公证。需要 macOS + Xcode Command Line Tools + Rust stable + bun。

```bash
# 1. sidecar（PyInstaller --onedir，首次 3-5 分钟）
cd backend && uv sync --frozen --no-dev && cd ..
bash desktop/scripts/build-backend.sh   # 默认取 rustc host triple（Apple Silicon 即 aarch64-apple-darwin）
bash desktop/scripts/fetch-uv.sh

# 2. 打包。版本由 tauri.conf.json 回退到 Cargo.toml（与 VERSION 同源，见 scripts/sync_version.py）
cd desktop && bunx @tauri-apps/cli build \
  --config '{"bundle":{"createUpdaterArtifacts":false}}'
```

产物：`desktop/src-tauri/target/release/bundle/macos/QuantCell.app`（`targets: "all"` 时
另出 `.dmg`）。

**为什么关掉 updater 产物**：`tauri.conf.json` 开了 `bundle.createUpdaterArtifacts: true`，
它会强制要求 `TAURI_SIGNING_PRIVATE_KEY`（CI 里由 secrets 提供）。本机没有这把私钥，不覆盖
该字段会在签名阶段直接失败；而 macOS 产出的 `.app.tar.gz` + `.sig` 本来就没人消费
（Release 的 updater manifest 已不含 darwin 条目）。

**限制**：
- Gatekeeper：首次打开被拦（「无法验证开发者」）→ 右键应用 →「打开」，或
  `xattr -dr com.apple.quarantine /Applications/QuantCell.app` 后双击。
- 不会自动更新：`latest.json` 只有 windows / linux 条目，macOS 更新检查拿不到本平台产物；
  升级请重新自构建并覆盖 `/Applications` 里的旧版本（覆盖前先退出应用）。
- 分发给他人同样受 Gatekeeper 限制，需对方自行放行；对外正式分发必须先解决签名与公证。

## 打包

```bash
bash desktop/scripts/build-backend.sh          # 先打 sidecar（约 3-5 分钟，产出 onedir 目录）
cd desktop && bunx @tauri-apps/cli build       # 自动 bun install + build frontend
```

> macOS 本机没有 `TAURI_SIGNING_PRIVATE_KEY` 时，上面的 build 必须加
> `--config '{"bundle":{"createUpdaterArtifacts":false}}'`，否则签名阶段失败（见上一节）。

sidecar 产物是 **onedir 整目录** `desktop/src-tauri/binaries/backend/`（内含 `quantcell-backend`
与 `_internal/`），由 `tauri.conf.json` 的 `bundle.resources` 映射为
`.app/Contents/Resources/backend/`；`backend.rs` 从 Resource 目录解析绝对路径后启动，
不再走 `bundle.externalBin`（onefile 每次启动自解压 ~250MB，实测 10-15s）。

> 构建异常缓慢（远超 3-5 分钟）先查外置盘 Spotlight：`mdutil -s /Volumes/ExtDisk`，
> 若 Indexing enabled 则 `mdutil -i off /Volumes/ExtDisk` 后重试（实测 176s→拖死 60min+ 的元凶）。

产物：`src-tauri/target/release/bundle/`（dmg / .app）。

## 浏览器验证打包产物（不安装 .app / 先跑通再打包）

一键脚本（起 sidecar + 起 preview + 打印免登录注入片段，Ctrl-C 一并收尾）：

```bash
bash desktop/scripts/preview-packaged.sh            # 数据目录默认保留（AI 提供商配置留存）
bash desktop/scripts/preview-packaged.sh --fresh    # 清空数据目录
```

手动等价流程（排查脚本问题时用）：打包产物 = PyInstaller sidecar + `frontend/dist`（Tauri 壳只负责内嵌渲染与网络重写：
`frontend/src/desktop/network.ts` 把 `/api`、`/ws` 相对路径重写到 sidecar 地址）。
因此浏览器里「dist + 代理到 sidecar」与桌面壳内跑的是同一套前端代码、同一个后端二进制，
页面数据链路等价（仅不覆盖 Tauri 专属能力：更新器、崩溃遮罩、local 免登录在浏览器内不生效，需登录）。

```bash
# 1. 起打包 sidecar（同 .app 内二进制；日志落文件便于排查启动问题；CORS 需放行 preview 端口）
mkdir -p /tmp/qc-desktop-data   # 或直接用真实数据目录
CORS_ORIGINS="tauri://localhost,http://tauri.localhost,http://localhost:4173,http://127.0.0.1:4173" \
  desktop/src-tauri/binaries/backend/quantcell-backend --port 19999 --data-dir /tmp/qc-desktop-data \
  > /tmp/qc-sidecar.log 2>&1 &

# 2. vite preview 服务 dist（QC_PROXY_TARGET 指向 sidecar）
QC_PROXY_TARGET=http://127.0.0.1:19999 bunx vite preview --port 4173   # 在 frontend/ 下执行

# 3. 浏览器打开 http://localhost:4173（注册/登录后测页面数据）
```

## 后端模式

- local（默认）：应用自动在 127.0.0.1 临时端口拉起 sidecar，local 模式免登录，
  数据写入 `~/Library/Application Support/top.quantcell.desktop/`。
- remote：设置（设置页 →「桌面后端」，仅桌面壳内可见）填入远程 API 地址后，
  应用停止本机 sidecar，界面走正常登录鉴权。

已知限制：onefile sidecar 首次冷启动（自解压 + 存量库升级迁移）实测 ~110 秒，前端就绪等待为 180s（frontend/src/desktop/bootstrap.ts HEALTH_TIMEOUTS）；
窗口关闭与正常退出（Cmd+Q）均会同步灭杀 sidecar 进程树；SIGKILL/掉电等无法走退出
流程的场景仍可能留孤儿，后续通过 sidecar 父进程探活兜底。
