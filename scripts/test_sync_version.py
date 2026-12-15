"""scripts/sync_version.py 的最小自检（pytest 直跑，无 fixture 依赖）

运行（仓库根）：
    uv run --no-project --with typer --with pytest pytest scripts/test_sync_version.py -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# 让 import 直接命中同目录的 sync_version 模块（脚本目录不在默认搜索路径上）
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest

import sync_version as sv

# 含行内表 version 与 version.workspace 的 toml 样例：包声明必须被替换、其余两处不能被波及
SAMPLE_TOML = """\
[package]
name = "quantcell-desktop"
version = "0.1.0"
description = "QuantCell desktop shell"

[dependencies]
tauri = { version = "2", features = [] }

[dev-dependencies]
serde = { version = "1", features = ["derive"] }

[lib]
version.workspace = true
"""


# ---------- semver 校验 / 版本解析 ----------

@pytest.mark.parametrize("raw", ["0.0.1.1", "abc", "", "v0.0.1", "0.0", "0.1.0-", "0.1.0-alpha.1+build"])
def test_resolve_rejects_invalid(raw):
    with pytest.raises(ValueError):
        sv.resolve_target_version("0.0.1", raw)


def test_resolve_semver_passthrough():
    assert sv.resolve_target_version("0.0.9", "0.1.0") == "0.1.0"


@pytest.mark.parametrize("raw", ["0.1.0-alpha.1", "0.1.0-rc1", "1.0.0-alpha.beta.1"])
def test_resolve_accepts_prerelease(raw):
    # 预发布版是 0.1.0-alpha.1 这类 tag 的唯一合法落位形态，脚本必须放行
    assert sv.resolve_target_version("0.0.1", raw) == raw


def test_bump_rejects_prerelease_current():
    # 预发布版递增语义不明确，必须要求显式版本，而不是猜出 0.1.1 / 0.2.0
    with pytest.raises(ValueError):
        sv.bump_version("0.1.0-alpha.1", "patch")


def test_resolve_increment_requires_current():
    with pytest.raises(ValueError):
        sv.resolve_target_version(None, "patch")


def test_resolve_rejects_increment_on_invalid_current():
    with pytest.raises(ValueError):
        sv.resolve_target_version("0.1", "patch")


@pytest.mark.parametrize(
    ("current", "part", "expected"),
    [
        ("0.0.9", "patch", "0.0.10"),  # 末位 +1，无进制进位概念
        ("0.0.9", "minor", "0.1.0"),   # 中位 +1，末位归零
        ("0.2.9", "major", "1.0.0"),   # 首位 +1，余位归零
        ("1.2.3", "patch", "1.2.4"),
    ],
)
def test_bump_version(current, part, expected):
    assert sv.bump_version(current, part) == expected


# ---------- toml 替换 ----------

def test_replace_toml_version_only_package_decl():
    out = sv.replace_toml_version(SAMPLE_TOML, "0.0.1")
    # 行内表的 version（tauri = { version = "2" } 等）不在行首，绝不能被改
    assert 'tauri = { version = "2", features = [] }' in out
    assert 'serde = { version = "1", features = ["derive"] }' in out
    # version.workspace = true 同样不能被波及
    assert "version.workspace = true" in out
    # 只有包声明一处被替换
    assert out.count('version = "0.0.1"') == 1
    assert 'version = "0.1.0"' not in out


def test_replace_toml_version_raises_without_decl():
    with pytest.raises(ValueError):
        sv.replace_toml_version('[project]\nname = "x"\n', "0.0.1")


# ---------- PEP 440 归一化（uv.lock 用规范形） ----------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.1.0", "0.1.0"),                    # 无预发布后缀：原样
        ("0.1.0-alpha.1", "0.1.0a1"),          # uv 写的就是这个形
        ("0.1.0-alpha", "0.1.0a0"),            # 无序号补 0（packaging 的语义）
        ("0.1.0-beta.2", "0.1.0b2"),
        ("0.1.0-rc.3", "0.1.0rc3"),
        ("0.1.0-preview.1", "0.1.0rc1"),
    ],
)
def test_normalize_pep440(raw, expected):
    assert sv.normalize_pep440(raw) == expected


# ---------- 锁文件包条目 ----------

SAMPLE_CARGO_LOCK = """\
version = 4

[[package]]
name = "serde"
version = "1.0.0"

[[package]]
name = "quantcell-desktop"
version = "0.1.0-alpha.1"
"""

SAMPLE_UV_LOCK = """\
version = 1
revision = 5

[[package]]
name = "axon-quant"
version = "0.29.0"

[[package]]
name = "backend"
version = "0.1.0a1"
"""


def test_read_lock_package_version(tmp_path):
    cargo = tmp_path / "Cargo.lock"
    cargo.write_text(SAMPLE_CARGO_LOCK, encoding="utf-8")
    assert sv.read_lock_package_version(cargo, "quantcell-desktop") == "0.1.0-alpha.1"

    uv = tmp_path / "uv.lock"
    uv.write_text(SAMPLE_UV_LOCK, encoding="utf-8")
    assert sv.read_lock_package_version(uv, "backend") == "0.1.0a1"


def test_read_lock_package_version_missing(tmp_path):
    lock = tmp_path / "Cargo.lock"
    lock.write_text(SAMPLE_CARGO_LOCK, encoding="utf-8")
    assert sv.read_lock_package_version(lock, "no-such-package") is None
    # 文件不存在 → None（体检报 ✗，而不是抛异常把门禁打成崩溃）
    assert sv.read_lock_package_version(tmp_path / "absent.lock", "x") is None


# ---------- P1 契约：占位与回退 ----------

def test_frontend_package_json_is_placeholder():
    """前端版本由 vite 构建期从 VERSION 注入，package.json 只留占位值防重复声明"""
    assert sv.read_json_version(sv.FRONTEND_PACKAGE_JSON) == sv.FRONTEND_PLACEHOLDER_VERSION


def test_tauri_conf_has_no_version():
    """tauri.conf.json 一旦声明 version 就会盖掉 Cargo.toml 的回退（CI 用 --config 覆盖）"""
    data = json.loads(sv.DESKTOP_TAURI_CONF.read_text(encoding="utf-8"))
    assert "version" not in data


def test_pyproject_minimal_in_sync():
    """install.sh 会把 pyproject-minimal.toml 复制成 pyproject.toml，版本必须跟着 VERSION"""
    assert sv.read_toml_version(sv.PYPROJECT_MINIMAL) == sv.read_current_version()


# ---------- settings.py 特殊项的正则探测 ----------

def test_settings_default_regex_probe_dev():
    """守卫：settings.py 的 app_version default 必须能被体检正则探到且仍为 dev；
    若有人改注释密度/字段结构导致正则失配，体检会误报，这里第一时间暴露"""
    text = sv.SETTINGS_FILE.read_text(encoding="utf-8")
    m = sv.SETTINGS_DEFAULT_RE.search(text)
    assert m is not None, "SETTINGS_DEFAULT_RE 探不到 app_version 的 default"
    assert m.group(1) == "dev"
