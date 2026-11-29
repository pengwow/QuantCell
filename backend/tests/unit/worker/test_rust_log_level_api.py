"""Rust 日志级别端点测试（/api/v1/workers/rust-log-level）

用轻量 app（只挂 worker.router）而非 conftest 的完整 client：这两个端点
不触 DB/JWT，enforcement off 时权限依赖直接放行，轻量构造足以覆盖契约。
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from worker import routes as worker_routes
from worker import strategy_manager as sm


@pytest.fixture
def client(monkeypatch):
    # 本机 config.toml 开启了 RBAC，轻量 app 无 JWT 上下文会 401；测试只验证
    # 端点契约，权限旁路统一 patch 成 enforcement off（默认配置即 off）
    monkeypatch.setattr("utils.config_manager.get_value", lambda key, default=None: default)
    app = FastAPI()
    app.include_router(worker_routes.router)
    with TestClient(app) as c:
        yield c


def test_get_default_level(client):
    resp = client.get("/api/v1/workers/rust-log-level")
    assert resp.status_code == 200
    assert resp.json()["data"]["level"] in ("error", "warn", "info", "debug")


def test_set_levels_ok(client, monkeypatch):
    called = {}

    def fake_set_levels(levels: list[str]) -> str:
        called["levels"] = levels
        return max(levels, key=lambda lv: {"error": 0, "warn": 1, "info": 2, "debug": 3}[lv])

    monkeypatch.setattr(sm, "set_rust_log_levels", fake_set_levels)
    resp = client.post("/api/v1/workers/rust-log-level", json={"levels": ["info", "error"]})
    assert resp.status_code == 200
    assert resp.json()["data"]["level"] == "info"
    assert called["levels"] == ["info", "error"]


def test_set_levels_rejects_unknown_enum(client):
    resp = client.post("/api/v1/workers/rust-log-level", json={"levels": ["verbose"]})
    assert resp.status_code == 422


def test_set_levels_rejects_empty_selection(client):
    """空选集 422：min_length=1 拒绝，门限永远有定义（禁止清空的前端守卫兜底）"""
    resp = client.post("/api/v1/workers/rust-log-level", json={"levels": []})
    assert resp.status_code == 422


def test_set_levels_rejects_missing_levels(client):
    resp = client.post("/api/v1/workers/rust-log-level", json={"level": "info"})
    assert resp.status_code == 422


def test_set_level_preinstalls_bridge(monkeypatch):
    """set_rust_log_level 幂等预装日志桥：生产不跑 initialize()，
    空闲后端桥未装时 axon set 会报"桥未安装"，set 前补一次 install
    确保 paper/live 启动前也能随时切级别并顺带上电 WARN+ 转发"""
    calls = []

    class FakeAxonWorker:
        # 桥未装（install 返回 True 也走同一逻辑，这里模拟"首次安装"）
        def install_rust_logging(self) -> bool:
            calls.append("install")
            return True

        def set_rust_log_level(self, level: str) -> None:
            calls.append(("set", level))

    monkeypatch.setattr(sm, "axon_worker", FakeAxonWorker())
    assert sm.set_rust_log_level("info") == "info"
    assert calls[0] == "install"  # set 前必须先预装桥
    assert calls[1] == ("set", "info")
    assert sm.get_rust_log_level() == "info"

    # 非法级别在 install 之前即被拒绝，不触碰 axon
    calls.clear()
    with pytest.raises(ValueError, match="不支持的日志级别"):
        sm.set_rust_log_level("verbose")
    assert calls == []


def test_set_levels_aggregates_to_most_verbose(monkeypatch):
    """多选聚合契约：门限 = 选中最详细档（verbosity 最大），未选级别允许产出（显示语义）。

    显示精确性由前端白名单保证；后端只需保证每个选中级别都可达产出。
    """
    calls = []

    class FakeAxonWorker:
        def install_rust_logging(self) -> bool:
            return False

        def set_rust_log_level(self, level: str) -> None:
            calls.append(level)

    monkeypatch.setattr(sm, "axon_worker", FakeAxonWorker())
    # {info, error}：门限须容纳 info → info
    assert sm.set_rust_log_levels(["info", "error"]) == "info"
    assert calls == ["info"]
    # 单元素恒等
    assert sm.set_rust_log_levels(["debug"]) == "debug"
    assert calls == ["info", "debug"]
    # 三元素 → 最详细档 debug
    assert sm.set_rust_log_levels(["error", "warn", "debug"]) == "debug"
    assert calls == ["info", "debug", "debug"]
