"""全局认证中间件专项测试

覆盖 core/auth_middleware.py 的四个关键契约：
1. 白名单精确匹配（探针 / 登录前页面 / 插件资产），错误 method 不在白名单内
2. 默认拒绝：白名单外一切请求 401，未知路由也不放过（fail-closed）
3. 豁免链复用 utils.auth：桌面 QUANTCELL_DESKTOP_LOCAL=1 放行，
   APP_ENV=production 时一律失效（桌面开关也救不回）
4. security.allow_register 开关控制匿名自助注册（默认开放）

注意：根 conftest 的 _auth_middleware_exempt_by_default 把中间件豁免 patch 为
True（保既有 140 条匿名端点测试）；本文件通过 fixture 依赖强制在它之后执行，
默认翻回「强制认证」，各用例再按需精确控制豁免与开关。
"""

import pytest
from fastapi.testclient import TestClient

# 中间件层 401 的响应契约（与路由级依赖 GET 同一 _authenticate 产出，
# detail 内含 path + reason，并携带 WWW-Authenticate: Bearer）
_MW_401_REASON = "未提供认证令牌"

# 既有受保护路由样例（test_auth.py 同款，避免引入新路由）
_PROTECTED_ROUTE = ("DELETE", "/api/v1/strategy/sma_cross")


@pytest.fixture(autouse=True)
def _enforce_auth(monkeypatch, _auth_middleware_exempt_by_default):
    """本文件默认真实执行中间件判定（覆盖根 conftest 的中间件豁免）。

    显式依赖 _auth_middleware_exempt_by_default 保证 patch 顺序：
    后写入者生效，本文件默认 False（强制认证）。
    """
    monkeypatch.setattr("core.auth_middleware.is_auth_exempt", lambda: False)


class TestWhitelist:
    """白名单命中与 method 精确匹配"""

    def test_health_whitelisted(self, client: TestClient):
        """探针 /health 匿名可达"""
        response = client.get("/health")
        assert response.status_code == 200

    def test_capabilities_whitelisted_anonymous(self, client: TestClient):
        """capabilities 登录页依赖，匿名可达"""
        response = client.get("/api/v1/capabilities")
        assert response.status_code == 200

    def test_login_bad_creds_reach_handler(self, client: TestClient):
        """白名单放行后到达业务层：错凭据是业务 401（HTTP 200 + code!=0），非中间件 HTTP 401"""
        response = client.post(
            "/api/v1/auth/login",
            json={"username": "middleware_ghost", "password": "wrong-password"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["code"] == 401  # 业务码，区别于中间件的 HTTP 401

    def test_wrong_method_not_whitelisted(self, client: TestClient):
        """白名单按 (method, path) 精确匹配：POST capabilities 不放行"""
        response = client.post("/api/v1/capabilities")
        assert response.status_code == 401
        assert _MW_401_REASON in str(response.json()["detail"])

    def test_plugin_asset_whitelisted_prefix(self, client: TestClient):
        """插件资产路径免认证放行（路由层返回 404 表示已穿透中间件）"""
        response = client.get("/api/v1/plugins/__ghost_plugin__/assets/app.js")
        assert response.status_code != 401, f"插件资产被中间件拦截: {response.status_code}"


class TestDefaultDeny:
    """白名单外一律 401（fail-closed）"""

    def test_unknown_path_401(self, client: TestClient):
        response = client.get("/api/v1/__no_such_route__")
        assert response.status_code == 401
        detail = response.json()["detail"]
        assert _MW_401_REASON in str(detail)
        assert "WWW-Authenticate" in response.headers

    def test_protected_route_401_without_token(self, client: TestClient):
        method, path = _PROTECTED_ROUTE
        response = client.request(method, path)
        assert response.status_code == 401

    def test_protected_route_passes_with_valid_token(self, client: TestClient, valid_auth_headers: dict):
        method, path = _PROTECTED_ROUTE
        response = client.request(method, path, headers=valid_auth_headers)
        assert response.status_code != 401, response.text  # 非认证失败即可


class TestAuthExemption:
    """豁免链：桌面放行 / 生产 fail-closed"""

    def test_desktop_sidecar_exempt_passes(self, client: TestClient, monkeypatch):
        """桌面豁免环境（QUANTCELL_DESKTOP_LOCAL=1）下中间件与路由级依赖同时放行

        与生产 fail-closed 用例同构：换回真实豁免实现，由环境变量驱动两层
        （中间件 + 路由 Depends）的同一信任判断，而非各自孤立 patch。
        """
        import utils.auth

        monkeypatch.setenv("QUANTCELL_DESKTOP_LOCAL", "1")
        monkeypatch.setattr("core.auth_middleware.is_auth_exempt", utils.auth.is_auth_exempt)
        method, path = _PROTECTED_ROUTE
        response = client.request(method, path)  # 不带任何凭据
        assert response.status_code == 200, response.text

    def test_production_desktop_exempt_fail_closed(self, client: TestClient, monkeypatch):
        """APP_ENV=production 时豁免一律失效：桌面开关也要求认证（fail-closed）"""
        import utils.auth

        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setenv("QUANTCELL_DESKTOP_LOCAL", "1")
        # 换回真实豁免实现（读取实时环境变量）
        monkeypatch.setattr("core.auth_middleware.is_auth_exempt", utils.auth.is_auth_exempt)
        method, path = _PROTECTED_ROUTE
        response = client.request(method, path)
        assert response.status_code == 401


class TestRegisterSwitch:
    """security.allow_register 开关"""

    def test_register_open_reaches_handler(self, client: TestClient, monkeypatch):
        """默认开放：非法用户名能到达业务层（业务码 400），而非中间件 401/403"""
        monkeypatch.setattr("core.auth_middleware.is_register_disabled", lambda: False)
        response = client.post("/api/v1/auth/register", json={"username": "a", "password": "123456"})
        assert response.status_code == 200, response.text
        assert response.json()["code"] == 400  # 业务校验拒绝，注册链路通畅

    def test_register_closed_403(self, client: TestClient, monkeypatch):
        """allow_register=false：中间件直接 403，请求不落库"""
        monkeypatch.setattr("core.auth_middleware.is_register_disabled", lambda: True)
        response = client.post(
            "/api/v1/auth/register",
            json={"username": "new_user_x", "password": "123456"},
        )
        assert response.status_code == 403
        assert "已关闭" in str(response.json()["detail"])


class TestWebsocketPassthrough:
    """WS 不走 HTTP 认证路径（scope["type"]=websocket 直通）"""

    def test_websocket_scope_bypasses_auth(self, monkeypatch):
        """强制拦截豁免外的最小 ASGI 应用：WS 无凭据也可建连"""
        from fastapi import FastAPI, WebSocket

        from core.auth_middleware import AuthMiddleware

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.websocket("/ws/echo")
        async def ws_echo(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_text("ok")
            await websocket.close()

        with TestClient(app, root_path="") as ws_client, ws_client.websocket_connect("/ws/echo") as ws:
            assert ws.receive_text() == "ok"
