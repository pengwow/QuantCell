"""按「通道 + 递增类型」计算下一个应用版本（只算不写，落位仍走 sync_version.py --set）

用法（仓库根，stdout 只输出一行版本号，方便 $(...) 取用）：
    python scripts/next_version.py --channel alpha                # 读 VERSION，算 alpha 的下一个
    python scripts/next_version.py --channel release --bump minor
    python scripts/next_version.py --current 0.1.0-rc.1 --channel release
    make next-version c=alpha b=auto

状态机（core = X.Y.Z，通道序 alpha < beta < rc < release）：

    R1 同通道递增：      0.1.0-alpha.1 + alpha   → 0.1.0-alpha.2
    R2 升通道（同 core）：0.1.0-alpha.3 + beta    → 0.1.0-beta.1（允许跨级 alpha→rc）
    R3 转正式：          0.1.0-rc.2 + release     → 0.1.0
    R4 正式版起新一轮：  0.1.0 + alpha（auto）    → 0.1.1-alpha.1（先抬 patch）
    R5 正式版再发正式：  0.1.0 + release（auto）  → 0.1.1
    R6 显式 patch/minor/major：先抬 core 再套通道
                         0.2.3 + beta + major    → 1.0.0-beta.1
                         0.1.0-rc.1 + alpha + minor → 0.2.0-alpha.1
    R7 降通道（同 core 且 auto）：0.1.0-rc.1 + alpha → 拒绝（显式 minor/major 抬 core 才行）
    R8 结果必须严格大于当前（SemVer 2.0.0 优先级）；预发布序号禁止前导零

只算不改：CI 的 release-bump workflow 拿到这里的一行输出后，再交给
`sync_version.py --set <版本>` 落位 VERSION + 声明 + 锁文件。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import typer

# 同目录的 sync_version 提供 SEMVER_RE 与 VERSION 读取；脚本直跑时 sys.path[0] 就是 scripts/
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sync_version import SEMVER_RE, read_current_version  # noqa: E402

# 通道序：只有升序（或同通道）能用 auto 推进；降序需显式 minor/major 抬 core
CHANNELS = ("alpha", "beta", "rc", "release")
CHANNEL_RANK = {name: rank for rank, name in enumerate(CHANNELS)}
PRERELEASE_CHANNELS = ("alpha", "beta", "rc")
BUMP_PARTS = ("patch", "minor", "major")

# 只接受本仓的预发布形态 <core>-<channel>[.<N>]；alpha.beta.1 这类非本仓形态直接拒绝，
# 避免把通道状态机扩展成任意 semver 预发布解释器
CORE_PRE_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<label>[0-9A-Za-z]+)(?:\.(?P<num>[0-9A-Za-z]+))?)?$"
)


# ---------------- 解析 / 格式化 ----------------

def parse_version(version: str) -> tuple[tuple[int, int, int], str | None, int]:
    """拆成（core, channel 或 None 表示正式版, 预发布序号 N）；非法或不支持的形态抛 ValueError"""
    if not SEMVER_RE.fullmatch(version):
        raise ValueError(f"{version!r} 不是合法 semver（x.y.z[-pre]）")
    m = CORE_PRE_RE.fullmatch(version)
    if m is None:
        raise ValueError(
            f"{version!r} 的预发布形态不支持：只接受 <core>[-<alpha|beta|rc>[.<N>]]"
        )
    parts = (m["major"], m["minor"], m["patch"])
    if any(len(p) > 1 and p.startswith("0") for p in parts):
        raise ValueError(f"{version!r} 的 core 段有前导零，不符合 SemVer 2.0.0")
    core = (int(parts[0]), int(parts[1]), int(parts[2]))

    label = m["label"]
    if label is None:
        return core, None, 0
    if label not in PRERELEASE_CHANNELS:
        raise ValueError(
            f"{version!r} 的预发布标签 {label!r} 不在通道集合 {PRERELEASE_CHANNELS}"
        )
    num = m["num"]
    if num is None:
        return core, label, 0
    if not num.isdigit():
        raise ValueError(f"{version!r} 的预发布序号 {num!r} 不是数字")
    if len(num) > 1 and num.startswith("0"):
        raise ValueError(f"{version!r} 的预发布序号有前导零，不符合 SemVer 2.0.0")
    return core, label, int(num)


def format_version(core: tuple[int, int, int], channel: str | None, num: int = 1) -> str:
    """正式版（channel=None/release）不带后缀，其余拼 -<channel>.<N>"""
    base = ".".join(str(x) for x in core)
    if channel is None or channel == "release":
        return base
    return f"{base}-{channel}.{num}"


def bump_core(core: tuple[int, int, int], part: str) -> tuple[int, int, int]:
    """抬 core：patch 末位+1；minor 中位+1 末位归零；major 首位+1 余位归零"""
    major, minor, patch = core
    if part == "major":
        return major + 1, 0, 0
    if part == "minor":
        return major, minor + 1, 0
    return major, minor, patch + 1


def semver_key(version: str) -> tuple[int, ...]:
    """可比较的优先级键：正式版高于同 core 的预发布，预发布内按通道序、再按序号"""
    core, channel, num = parse_version(version)
    return (*core, 1, 0, 0) if channel is None else (*core, 0, CHANNEL_RANK[channel], num)


# ---------------- 状态机 ----------------

def next_version(current: str, channel: str, bump: str = "auto") -> str:
    """按 R1-R8 算下一版本；不可推进时抛 ValueError（CLI 转成 exit 1）"""
    if channel not in CHANNELS:
        raise ValueError(f"channel {channel!r} 不在 {CHANNELS}")
    if bump != "auto" and bump not in BUMP_PARTS:
        raise ValueError(f"bump {bump!r} 不在 ('auto',) + {BUMP_PARTS}")

    core, cur_channel, cur_num = parse_version(current)

    if bump != "auto":                                   # R6：显式抬 core 再套通道
        target = format_version(bump_core(core, bump), channel)
    elif cur_channel is None:                            # R4 / R5：正式版先抬 patch 起新一轮
        target = format_version(bump_core(core, "patch"), channel)
    elif channel == "release":                           # R3：预发布转正，core 不变
        target = format_version(core, None)
    elif CHANNEL_RANK[channel] == CHANNEL_RANK[cur_channel]:  # R1：同通道序号 +1
        target = format_version(core, channel, cur_num + 1)
    elif CHANNEL_RANK[channel] > CHANNEL_RANK[cur_channel]:   # R2：升通道（可跨级）
        target = format_version(core, channel, 1)
    else:                                                # R7：降通道不猜，要求显式抬 core
        raise ValueError(
            f"通道回退 {cur_channel} → {channel} 不会自动降级（R7）；"
            f"如需新一轮请用 --bump minor/major"
        )

    if semver_key(target) <= semver_key(current):        # R8：兜底，绝不产出倒退版本
        raise ValueError(f"计算结果 {target} 不大于当前 {current}，拒绝")
    return target


# ---------------- CLI ----------------

def main(
    channel: str = typer.Option(..., "--channel", "-c", help="alpha / beta / rc / release"),
    bump: str = typer.Option("auto", "--bump", "-b", help="auto / patch / minor / major"),
    current: str | None = typer.Option(None, "--current", help="当前版本；缺省读仓库 VERSION"),
) -> None:
    """stdout 只打一行结果版本号；失败打 stderr 并 exit 1"""
    base = current.strip() if current is not None else read_current_version()
    if base is None:
        typer.echo("✗ 找不到当前版本：VERSION 缺失，且未传 --current", err=True)
        raise typer.Exit(code=1)
    try:
        typer.echo(next_version(base, channel, bump))
    except ValueError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(code=1) from None


if __name__ == "__main__":
    typer.run(main)
