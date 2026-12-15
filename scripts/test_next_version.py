"""scripts/next_version.py 的自检：14 个设计用例 + 递增性质

运行（仓库根）：
    uv run --no-project --with typer --with pytest pytest scripts/test_next_version.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest

import next_version as nv
import sync_version as sv

# 设计文档里的 14 个例子：(当前, channel, bump) → 期望
EXAMPLES = [
    ("0.1.0-alpha.1", "alpha", "auto", "0.1.0-alpha.2"),      # 1  R1
    ("0.1.0-alpha.9", "alpha", "auto", "0.1.0-alpha.10"),     # 2  R1 序号进位（十进制）
    ("0.1.0-alpha.3", "beta", "auto", "0.1.0-beta.1"),        # 3  R2
    ("0.1.0-beta.1", "beta", "auto", "0.1.0-beta.2"),         # 4  R1
    ("0.1.0-beta.4", "rc", "auto", "0.1.0-rc.1"),             # 5  R2
    ("0.1.0-rc.2", "release", "auto", "0.1.0"),               # 6  R3
    ("0.1.0", "alpha", "auto", "0.1.1-alpha.1"),              # 7  R4
    ("0.1.0", "release", "auto", "0.1.1"),                    # 8  R5
    ("0.1.0-rc.1", "alpha", "minor", "0.2.0-alpha.1"),        # 10 R6
    ("0.1.0-alpha.1", "release", "patch", "0.1.1"),           # 11 R6
    ("0.1.0-alpha.1", "release", "auto", "0.1.0"),            # 12 R3
    ("0.2.3", "beta", "major", "1.0.0-beta.1"),               # 13 R6
    ("0.1.0-alpha.4", "rc", "auto", "0.1.0-rc.1"),            # 14 R2 跨级
]


@pytest.mark.parametrize(("current", "channel", "bump", "expected"), EXAMPLES)
def test_design_examples(current, channel, bump, expected):
    assert nv.next_version(current, channel, bump) == expected


def test_r7_channel_downgrade_is_rejected():
    """例 9：rc → alpha 且 core 不变时，auto 必须拒绝而不是猜一个新版本"""
    with pytest.raises(ValueError, match="R7"):
        nv.next_version("0.1.0-rc.1", "alpha", "auto")


@pytest.mark.parametrize(("current", "channel", "bump", "expected"), EXAMPLES)
def test_result_is_strictly_greater(current, channel, bump, expected):
    """R8：任何可推进的组合都必须严格大于当前（SemVer 优先级，非字符串比较）"""
    assert nv.semver_key(expected) > nv.semver_key(current)


@pytest.mark.parametrize(
    ("current", "channel", "bump"),
    [
        ("0.1.0-alpha.1", "alpha", "auto"),
        ("0.1.0-beta.2", "beta", "auto"),
        ("0.1.0-beta.2", "rc", "auto"),
        ("0.1.0-beta.2", "release", "auto"),
        ("0.1.0-rc.3", "release", "auto"),
        ("0.1.0", "alpha", "auto"),
        ("0.1.0", "beta", "auto"),
        ("0.1.0", "rc", "auto"),
        ("0.1.0", "release", "auto"),
        ("0.1.0-rc.1", "alpha", "patch"),
        ("0.1.0-rc.1", "beta", "minor"),
        ("0.1.0-rc.1", "rc", "major"),
        ("0.1.0", "release", "patch"),
        ("0.1.0", "release", "minor"),
        ("0.1.0", "release", "major"),
    ],
)
def test_next_is_always_greater(current, channel, bump):
    """递增性质：状态机全组合下结果都严格大于当前"""
    assert nv.semver_key(nv.next_version(current, channel, bump)) > nv.semver_key(current)


def test_repeated_same_channel_increments_sequence():
    """连续同通道 auto 递增只是序号 +1，不碰 core，也不回退"""
    version = "0.1.0-alpha.1"
    seen = []
    for _ in range(10):
        version = nv.next_version(version, "alpha", "auto")
        seen.append(version)
    assert seen[0] == "0.1.0-alpha.2"
    assert seen[-1] == "0.1.0-alpha.11"
    assert all(nv.semver_key(a) < nv.semver_key(b) for a, b in zip(seen, seen[1:]))


def test_auto_from_current_version_file():
    """仓库 VERSION 必须能被状态机直接推进（release-bump workflow 的默认输入）"""
    assert nv.next_version(sv.read_current_version(), "alpha", "auto").startswith("0.1.0-alpha.")


# ---------- 拒绝路径 ----------

@pytest.mark.parametrize(
    ("current", "channel", "bump"),
    [
        ("0.1.0", "dev", "auto"),                 # 未知通道
        ("0.1.0", "alpha", "foo"),                # 未知递增类型
        ("0.1.0-alpha.01", "alpha", "auto"),      # R8：序号前导零
        ("0.1.0-preview.1", "alpha", "auto"),     # 非本仓预发布标签
        ("0.1.0-alpha.beta.1", "beta", "auto"),   # 非本仓预发布形态
        ("v0.1.0", "alpha", "auto"),              # 带 v 前缀的 tag 形态不是 VERSION 值
        ("0.1.0-alpha.1+build", "alpha", "auto"), # build 元数据不入版本号
        ("0.1.0-rc.1", "beta", "auto"),           # R7 降通道
        ("0.1.0-rc.1", "alpha", "auto"),          # R7 降通道
    ],
)
def test_rejects_invalid_input(current, channel, bump):
    with pytest.raises(ValueError):
        nv.next_version(current, channel, bump)


def test_parse_version_shapes():
    assert nv.parse_version("0.1.0") == ((0, 1, 0), None, 0)
    assert nv.parse_version("0.1.0-alpha.3") == ((0, 1, 0), "alpha", 3)
    # 无序号视作 0，下一位从 1 开始，优先级仍严格递增
    assert nv.parse_version("0.1.0-rc") == ((0, 1, 0), "rc", 0)
    assert nv.next_version("0.1.0-rc", "rc", "auto") == "0.1.0-rc.1"
