"""desktop/scripts/aggregate_updater_manifest.py 的自检：platform 选择与缺平台校验

运行（仓库根）：
    uv run --no-project --with typer --with pytest pytest \
        desktop/scripts/test_aggregate_updater_manifest.py -q

守护的缺陷：单平台发版（release-bump 选 linux / windows）时聚合脚本曾固定要求双平台产物，
Linux/Windows 单独出包必 Exit(1)。both 仍必须两平台齐全。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import typer

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aggregate_updater_manifest as agg

LINUX_DIR = agg.DEFAULT_PLATFORMS["linux-x86_64"]
WINDOWS_DIR = agg.DEFAULT_PLATFORMS["windows-x86_64"]


def _touch(path: Path, content: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_linux(root: Path) -> None:
    _touch(root / LINUX_DIR / "QuantCell_0.1.0_amd64.AppImage")
    _touch(root / LINUX_DIR / "QuantCell_0.1.0_amd64.AppImage.sig", "linux-sig")


def _make_windows(root: Path) -> None:
    _touch(root / WINDOWS_DIR / "QuantCell_0.1.0_x64-setup.exe")
    _touch(root / WINDOWS_DIR / "QuantCell_0.1.0_x64-setup.exe.sig", "windows-sig")


def _run(input_dir: Path, output_dir: Path, platform: str) -> None:
    agg.main(
        version="0.1.0",
        tag="v0.1.0",
        input_dir=input_dir,
        output_dir=output_dir,
        notes="",
        mirror_base="",
        platform=platform,
    )


def _manifest_platforms(output_dir: Path) -> set[str]:
    return set(json.loads((output_dir / "latest.json").read_text(encoding="utf-8"))["platforms"])


def test_linux_only_checks_linux(tmp_path):
    raw = tmp_path / "dist"
    _make_linux(raw)

    _run(raw, tmp_path / "manifest", "linux")

    assert _manifest_platforms(tmp_path / "manifest") == {"linux-x86_64"}
    downloads = json.loads((tmp_path / "manifest" / "latest-downloads.json").read_text(encoding="utf-8"))
    assert set(downloads["downloads"]) == {"linux-x86_64"}


def test_windows_only_checks_windows(tmp_path):
    raw = tmp_path / "dist"
    _make_windows(raw)

    _run(raw, tmp_path / "manifest", "windows")

    assert _manifest_platforms(tmp_path / "manifest") == {"windows-x86_64"}


def test_both_still_requires_both_platforms(tmp_path):
    raw = tmp_path / "dist"
    _make_linux(raw)

    with pytest.raises(typer.Exit) as exc:
        _run(raw, tmp_path / "manifest", "both")

    assert exc.value.exit_code == 1


def test_both_aggregates_both_platforms(tmp_path):
    raw = tmp_path / "dist"
    _make_linux(raw)
    _make_windows(raw)

    _run(raw, tmp_path / "manifest", "both")

    assert _manifest_platforms(tmp_path / "manifest") == {"windows-x86_64", "linux-x86_64"}


def test_unknown_platform_rejected(tmp_path):
    with pytest.raises(typer.Exit) as exc:
        _run(tmp_path / "dist", tmp_path / "manifest", "macos")

    assert exc.value.exit_code == 2
