"""版本号单源化工具

根目录 VERSION 是全仓应用版本的唯一事实源。跟着它走的静态声明只有 3 处
（历史版本里 package.json / tauri.conf.json 也各存一份，已分别改为占位与回退）：

    backend/pyproject.toml              [project] version
    backend/pyproject-minimal.toml      [project] version（install.sh 的最小依赖变体）
    desktop/src-tauri/Cargo.toml        [package] version

不参与落位、但体检盯住的两处：

    frontend/package.json               必须固定占位 0.0.0——前端版本由 vite 构建期从
                                        VERSION 注入 __APP_VERSION__，此字段无消费者
    desktop/src-tauri/tauri.conf.json   不得再声明 version——Tauri 会回退 Cargo.toml 版本；
                                        CI 打包时由 --config '{"version":"<tag>"}' 覆盖

两个锁文件里的包条目也必须与 VERSION 同步（分别由 uv lock / cargo update -p 刷新）。
backend/config/settings.py 的 app_version default="dev" 是运行时兜底（桌面端经
QUANTCELL_VERSION 环境变量注入真实版本），不随版本升级改写，只在体检时确认仍是 dev。

用法（通常经 make version 调用，避免直接记忆这段命令）：
    python scripts/sync_version.py                      # 体检：任一漂移则 exit 1
    python scripts/sync_version.py --set 0.1.0-alpha.1  # 落位：VERSION + 3 处声明 + 两个锁
    python scripts/sync_version.py --set patch          # 递增：patch / minor / major
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

import typer

# 仓库根目录（scripts/ 的上一级），与运行时 cwd 无关
ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "VERSION"

# 3 处跟随 VERSION 的静态声明
PYPROJECT = ROOT / "backend" / "pyproject.toml"
PYPROJECT_MINIMAL = ROOT / "backend" / "pyproject-minimal.toml"
DESKTOP_CARGO_TOML = ROOT / "desktop" / "src-tauri" / "Cargo.toml"
# 两个锁文件：包条目必须跟着 VERSION 走
BACKEND_UV_LOCK = ROOT / "backend" / "uv.lock"
DESKTOP_CARGO_LOCK = ROOT / "desktop" / "src-tauri" / "Cargo.lock"
# 只体检、不落位的两处
DESKTOP_TAURI_CONF = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
FRONTEND_PACKAGE_JSON = ROOT / "frontend" / "package.json"
# settings.py 特殊项：体检确认 default 仍是 dev，不参与落位
SETTINGS_FILE = ROOT / "backend" / "config" / "settings.py"
# backend/pyproject.toml 的 [project] name，也是 uv.lock 里那条包记录的名字
BACKEND_PACKAGE_NAME = "backend"

# 前端 package.json 的固定占位值（vite 构建期从 VERSION 注入真实版本，见上）
FRONTEND_PLACEHOLDER_VERSION = "0.0.0"

# 只匹配「行首的 version = "..."」：Cargo.toml 的行内表（tauri = { version = "2" }）与
# version.workspace = true 都不是行首引号等号形态，天然不受影响。
# ponytail: re.sub(count=1) 的天花板——依赖「每个 toml 文件首个行首 version 即包版本」
# 这一已盘点事实（3 个 toml 均满足）；未来出现多变 toml 结构时升级为 tomlkit 按表精确写入。
REPLACE_VERSION_RE = re.compile(r'^version\s*=\s*"(?P<v>[^"]*)"', re.M)

# settings.py 的 default 藏在多行 Field(...) 里，需跨行松匹配（200 字符窗口覆盖当前注释密度）
SETTINGS_DEFAULT_RE = re.compile(r'app_version[\s\S]{0,200}?default="([^"]*)"')

# Cargo.toml 的包名（cargo update -p 需要精确包名）
CRATE_NAME_RE = re.compile(r'^name\s*=\s*"([^"]+)"', re.M)

# 三段数字 semver，允许 prerelease 后缀（0.1.0-alpha.1）；不带 build 元数据（+xxx 不进版本号）
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?$")


# ---------------- 读取 ----------------

def read_toml_version(path: Path) -> str | None:
    m = REPLACE_VERSION_RE.search(path.read_text(encoding="utf-8"))
    return m.group("v") if m else None


def read_json_version(path: Path) -> str | None:
    return json.loads(path.read_text(encoding="utf-8")).get("version")


def read_current_version() -> str | None:
    """读 VERSION 当前值；文件缺失返回 None"""
    if not VERSION_FILE.exists():
        return None
    value = VERSION_FILE.read_text(encoding="utf-8").strip()
    return value or None


def read_crate_name(path: Path) -> str:
    m = CRATE_NAME_RE.search(path.read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"{path.name} 缺少 [package] name")
    return m.group(1)


def read_lock_package_version(lock_path: Path, package: str) -> str | None:
    """从 Cargo.lock / uv.lock 里取某个包的 version；文件或包条目缺失返回 None"""
    try:
        data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    for entry in data.get("package", []):
        if entry.get("name") == package:
            return entry.get("version")
    return None


# PEP 440 pre-release 标签 → uv.lock 里的规范单字母形式
PEP440_PRE_LABELS = {"alpha": "a", "beta": "b", "rc": "rc", "pre": "rc", "preview": "rc"}
PEP440_PRE_RE = re.compile(
    r"^(?P<base>\d+\.\d+\.\d+)-(?P<label>alpha|beta|rc|pre|preview)(?:[.-]?(?P<num>\d+))?$",
    re.IGNORECASE,
)


def normalize_pep440(version: str) -> str:
    """semver 预发布后缀折成 PEP 440 规范形（uv.lock 记录的就是这个）：0.1.0-alpha.1 → 0.1.0a1

    ponytail: 只覆盖本仓会用到的 alpha/beta/rc —— 出现其它标签时原样返回，
    体检会以「锁文件条目与 VERSION 不一致」报错，而不是静默放过。
    """
    m = PEP440_PRE_RE.match(version)
    if not m:
        return version
    return f"{m['base']}{PEP440_PRE_LABELS[m['label'].lower()]}{m['num'] or '0'}"


# ---------------- 写入 ----------------

def replace_toml_version(text: str, version: str) -> str:
    """替换首个行首 version = "..." 声明；行内表 / version.workspace 均不受影响（见正则处注释）"""
    new_text, n = REPLACE_VERSION_RE.subn(f'version = "{version}"', text, count=1)
    if n != 1:
        raise ValueError('未找到行首 version = "..." 声明，toml 结构可能已变化')
    return new_text


def bump_version(current: str, part: str) -> str:
    """递增语义：patch 末位+1（0.0.9→0.0.10）；minor 中位+1 末位归零；major 首位+1 余位归零"""
    # 预发布版递增语义有歧义（0.1.0-alpha.1 的 patch 是 0.1.0-alpha.2 还是 0.1.1？），
    # 不做猜测，要求显式指定目标版本
    if "-" in current:
        raise ValueError(
            f"当前 VERSION {current!r} 是预发布版，patch/minor/major 递增语义不明确，"
            f"请显式指定目标版本（如 --set 0.1.0-alpha.2）"
        )
    major, minor, patch = (int(x) for x in current.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def resolve_target_version(current: str | None, raw: str) -> str:
    """解析落位目标：合法 semver 直接用；patch/minor/major 基于当前 VERSION 递增；其余拒绝"""
    value = raw.strip()
    if SEMVER_RE.fullmatch(value):
        return value
    if value in ("patch", "minor", "major"):
        if current is None:
            raise ValueError("递增模式（patch/minor/major）需要先有 VERSION 文件提供当前版本")
        if not SEMVER_RE.fullmatch(current):
            raise ValueError(f"当前 VERSION ({current!r}) 不是合法 semver，无法递增")
        return bump_version(current, value)
    raise ValueError(f"无法识别的版本 {raw!r}，需为 x.y.z 或 patch/minor/major")


def _run_checked(cmd: list[str], cwd: Path) -> None:
    """跑外部命令；失败时把完整输出打到 stderr 并 exit 1，保证 CI / 人肉都能看见原因"""
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        typer.echo(f"✗ 命令失败：{' '.join(cmd)}（cwd={cwd}）", err=True)
        if proc.stdout:
            typer.echo(proc.stdout, err=True)
        if proc.stderr:
            typer.echo(proc.stderr, err=True)
        raise typer.Exit(code=1)


def write_all(target: str) -> None:
    """写 VERSION + 3 处静态声明，并刷新两把锁文件

    frontend/package.json（固定占位）与 tauri.conf.json（不得声明 version）刻意不写：
    它们已退出发布版本维护，写它们等于把重复声明又养回来。
    """
    VERSION_FILE.write_text(target + "\n", encoding="utf-8")

    for toml_path in (PYPROJECT, PYPROJECT_MINIMAL, DESKTOP_CARGO_TOML):
        toml_path.write_text(
            replace_toml_version(toml_path.read_text(encoding="utf-8"), target),
            encoding="utf-8",
        )

    # 锁文件必须跟着包版本走，否则后端 --frozen 装不上、桌面端 cargo 提示 lock 漂移
    _run_checked(["uv", "lock"], cwd=PYPROJECT.parent)
    _run_checked(["cargo", "update", "-p", read_crate_name(DESKTOP_CARGO_TOML)], cwd=DESKTOP_CARGO_TOML.parent)


# ---------------- 体检 ----------------

def run_check() -> tuple[list[str], bool]:
    """逐条输出 "✓/✗ 相对路径 (当前值 vs 期望)"，返回（输出行, 是否全部通过）"""
    lines: list[str] = []
    ok_all = True

    def record(ok: bool, line: str) -> None:
        nonlocal ok_all
        ok_all = ok_all and ok
        lines.append(line)

    current = read_current_version()
    if current is None:
        ok_all = False
        expected_disp = "<VERSION 缺失>"
        lines.append("✗ VERSION (文件缺失)")
    elif not SEMVER_RE.fullmatch(current):
        ok_all = False
        expected_disp = "<VERSION 非法>"
        lines.append(f"✗ VERSION (非法 semver: {current})")
    else:
        expected_disp = current
        lines.append(f"✓ VERSION ({current})")

    # VERSION 合法才进一步比对 3 处静态声明
    version_valid = current is not None and SEMVER_RE.fullmatch(current) is not None

    declared: list[tuple[str, str | None]] = [
        ("backend/pyproject.toml", read_toml_version(PYPROJECT)),
        ("backend/pyproject-minimal.toml", read_toml_version(PYPROJECT_MINIMAL)),
        ("desktop/src-tauri/Cargo.toml", read_toml_version(DESKTOP_CARGO_TOML)),
    ]
    for rel, actual in declared:
        ok = version_valid and actual == current
        record(ok, f"{'✓' if ok else '✗'} {rel} ({actual or '未找到'} vs {expected_disp})")

    # frontend/package.json：只允许占位值，前端真实版本由 vite 从 VERSION 注入
    pkg_version = read_json_version(FRONTEND_PACKAGE_JSON)
    ok = pkg_version == FRONTEND_PLACEHOLDER_VERSION
    record(
        ok,
        f"{'✓' if ok else '✗'} frontend/package.json ({pkg_version or '未找到'} vs "
        f"{FRONTEND_PLACEHOLDER_VERSION} 占位；前端版本由 vite 构建期从 VERSION 注入)",
    )

    # tauri.conf.json：声明了 version 就会盖掉 Cargo.toml 的回退，必须保持不声明
    tauri_version = read_json_version(DESKTOP_TAURI_CONF)
    if tauri_version is None:
        record(True, "✓ desktop/src-tauri/tauri.conf.json (未声明 version，运行时回退 Cargo.toml)")
    else:
        record(
            False,
            f"✗ desktop/src-tauri/tauri.conf.json (仍有 version={tauri_version}，"
            f"请删除让 Tauri 回退 Cargo.toml；CI 打包用 --config 覆盖)",
        )

    # 锁文件条目：uv 记录 PEP 440 规范形（0.1.0a1），Cargo 记录 semver 原样，两者都接受
    accepted = {current, normalize_pep440(current)} if version_valid else set()
    for rel, lock_path, package in (
        ("backend/uv.lock", BACKEND_UV_LOCK, BACKEND_PACKAGE_NAME),
        ("desktop/src-tauri/Cargo.lock", DESKTOP_CARGO_LOCK, read_crate_name(DESKTOP_CARGO_TOML)),
    ):
        actual = read_lock_package_version(lock_path, package)
        ok = bool(accepted) and actual in accepted
        record(
            ok,
            f"{'✓' if ok else '✗'} {rel} ({package} {actual or '未找到'} vs {expected_disp}；"
            f"跑 uv lock / cargo update -p 刷新)",
        )

    # settings.py 特殊项：default="dev" 是运行时兜底，不随 VERSION 比较，仍是 dev 即 ✓
    m = SETTINGS_DEFAULT_RE.search(SETTINGS_FILE.read_text(encoding="utf-8"))
    default_val = m.group(1) if m else None
    note = "" if default_val == "dev" else "；兜底值只允许 dev，请勿改成具体版本号"
    record(
        default_val == "dev",
        f"{'✓' if default_val == 'dev' else '✗'} backend/config/settings.py "
        f"({default_val if default_val else '未找到'} vs dev，运行时兜底不随 VERSION 比较){note}",
    )

    return lines, ok_all


# ---------------- CLI ----------------

def main(
    new_version: str | None = typer.Option(
        None,
        "--set",
        metavar="X.Y.Z[-pre]|patch|minor|major",
        help="落位到指定版本（或基于当前 VERSION 递增）；缺省只做体检",
    ),
    check: bool = typer.Option(
        False, "--check", help="只体检（与 --set 互斥；CI 用这个写法表明意图）"
    ),
) -> None:
    """版本号单源化：无参/--check 为体检模式，--set 落位 VERSION + 3 处声明 + 两个锁文件"""
    if check and new_version is not None:
        typer.echo("✗ --check 与 --set 互斥，二选一", err=True)
        raise typer.Exit(code=2)
    if new_version is None:
        lines, ok_all = run_check()
        for line in lines:
            typer.echo(line)
        typer.echo("✓ 版本一致" if ok_all else "✗ 版本不一致，请运行 make version v=<X.Y.Z> 落位或手动修正")
        if not ok_all:
            raise typer.Exit(code=1)
        return

    try:
        target = resolve_target_version(read_current_version(), new_version)
    except ValueError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(code=1) from None
    write_all(target)
    typer.echo(f"✓ 已落位 {target}：VERSION + 3 处声明已写入，uv.lock / Cargo.lock 已刷新")


if __name__ == "__main__":
    typer.run(main)
