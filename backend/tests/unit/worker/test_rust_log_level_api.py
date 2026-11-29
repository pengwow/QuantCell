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


def test_set_level_ok(client, monkeypatch):
    called = {}

    def fake_set(level: str) -> str:
        called["level"] = level
        return level  # 与真实契约一致：返回归一化后的级别，端点据此回显 data

    monkeypatch.setattr(sm, "set_rust_log_level", fake_set)
    resp = client.post("/api/v1/workers/rust-log-level", json={"level": "info"})
    assert resp.status_code == 200
    assert resp.json()["data"]["level"] == "info"
    assert called["level"] == "info"


def test_set_rejects_unknown_enum(client):
    resp = client.post("/api/v1/workers/rust-log-level", json={"level": "verbose"})
    assert resp.status_code == 422
