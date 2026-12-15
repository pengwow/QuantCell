"""插件静态资产路径边界：绝对路径 / ../ / 符号链接都不得越出插件 dist 目录。"""

from pathlib import Path

import pytest
from fastapi import HTTPException

import plugins.routes as routes


@pytest.fixture()
def plugin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path / "installed"
    dist = base / "demo" / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "app.js").write_text("ok", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("top-secret", encoding="utf-8")
    monkeypatch.setattr(routes, "_PLUGIN_ASSETS_BASE", base)
    return dist


def test_resolve_normal_asset(plugin_root: Path):
    resolved = routes._resolve_plugin_asset("demo", "app.js")
    assert resolved == plugin_root / "app.js"


def test_reject_absolute_path(plugin_root: Path, tmp_path: Path):
    with pytest.raises(HTTPException) as exc:
        routes._resolve_plugin_asset("demo", str(tmp_path / "secret.txt"))
    assert exc.value.status_code == 400


def test_reject_parent_traversal(plugin_root: Path):
    # 越界后按"文件不存在"处理，不能解析到 dist 之外的目标
    assert routes._resolve_plugin_asset("demo", "../../../../etc/passwd") is None


def test_parent_traversal_returns_none_when_target_exists_outside(plugin_root: Path):
    # dist 上四级到 tmp_path，目标文件真实存在但位于 dist 之外
    assert routes._resolve_plugin_asset("demo", "../../../../secret.txt") is None


def test_reject_symlink_escape(plugin_root: Path, tmp_path: Path):
    (plugin_root / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert routes._resolve_plugin_asset("demo", "link.txt") is None


def test_reject_bad_plugin_name(plugin_root: Path):
    with pytest.raises(HTTPException) as exc:
        routes._resolve_plugin_asset("../demo", "app.js")
    assert exc.value.status_code == 400
