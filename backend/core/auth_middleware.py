"""全局认证中间件 —— web 严格模式 / 桌面豁免的兜底层。

来由（2026-12-05 认证缺口审计）：此前认证完全依赖路由级 Depends(get_current_user)
逐点挂载，405 条 HTTP 路由中 140 条无任何认证手段、匿名可达（含 GET /api/v1/config/values
敏感配置读取、/exchanges/account-snapshot 账户快照、/api/v1/realtime/* 引擎启停等）。
本中间件以「白名单 + 默认拒绝」兜底：非豁免环境下白名单外一切 HTTP 请求强制
JWT / Agent Token 校验，新增路由默认受保护（fail-closed），路由级依赖保持不变。

部署形态差异不新造开关，完全复用 utils.auth 既有豁免链（is_auth_exempt）：
- 桌面客户端（Tauri sidecar 本机后端）：desktop_entry 注入 QUANTCELL_DESKTOP_LOCAL=1
  → 全放行，与路由级豁免同源，桌面链路零感知；
- 服务端 web 部署：无豁免 → 白名单外一律 401；
- 开发调试：security.auth_enabled=false 或 DEBUG 模式 → 放行（既有语义）；
- APP_ENV=production：豁免一律被 _auth_disabled 失效（fail-closed）。

WS 不拦：/ws/worker 内建鉴权、/ws/research 走 query token，二者各有独立机制，
保留历史行为；未认证的 WS 端点收口属后续工作，不在本次范围。
"""

import re

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from config import is_register_disabled
from utils.auth import authenticate_request, is_auth_exempt
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# 白名单：(method, path) 精确匹配。只收录三类：探针、登录前必须可用的页面、
# 天然无法携带 Authorization 头的资源
_PUBLIC_ROUTES: set[tuple[str, str]] = {
    ("GET", "/"),
    ("GET", "/favicon.ico"),
    ("GET", "/health"),  # 主进程探针
    ("GET", "/api/v1/system/health"),  # 系统态探针别名
    ("GET", "/docs"),
    ("GET", "/redoc"),
    ("GET", "/openapi.json"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/logout"),  # 注销 = 前端清 token，无服务端状态变更
    ("POST", "/api/v1/auth/register"),  # 匿名自助注册；开放/收权由 security.allow_register 控制
    ("GET", "/api/v1/capabilities"),  # 登录页部署形态探测（响应本身无敏感信息）
    ("GET", "/api/v1/vocab"),  # 前端类型/词表引用
    ("GET", "/api/v1/metrics"),  # Prometheus 抓取（服务端另有 observability 开关）
}

# 插件静态资产：<img>/script 等标签无法携带 Authorization 头；内容为本地插件包资源，低敏
_PLUGIN_ASSETS_RE = re.compile(r"^/api/v1/plugins/[^/]+/assets/.+")


class AuthMiddleware:
    """非豁免环境下，白名单之外的所有 HTTP 请求强制认证（默认拒绝）。

    注册位置必须在 main.py 中最先 add_middleware：本项目 venv 实测
    add_middleware 为「后注册者在外层」，因此最先注册的中间件最贴近路由，
    执行链为 Metrics -> RequestID -> CORS -> Auth -> 路由，401 响应同样
    携带 X-Request-ID 与 CORS 头。
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    def _is_public(self, method: str, path: str) -> bool:
        if (method, path) in _PUBLIC_ROUTES:
            return True
        return method == "GET" and _PLUGIN_ASSETS_RE.fullmatch(path) is not None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # websocket 直通（各 WS 端点自带认证机制）
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        method, path = request.method, request.url.path

        if method == "OPTIONS":  # CORS 预检双保险（外层 CORSMiddleware 通常已短路）
            await self.app(scope, receive, send)
            return

        if is_auth_exempt():
            # 桌面 sidecar 本机 / config 开关 / debug：全信任环境，与路由级豁免同语义
            request.state.user = {}
            await self.app(scope, receive, send)
            return

        if self._is_public(method, path):
            if path == "/api/v1/auth/register" and is_register_disabled():
                # web 部署收权场景：config.toml [security] allow_register=false
                client = request.client.host if request.client else "?"
                logger.info(f"注册开关已关闭，拒绝匿名注册: client={client}")
                response = JSONResponse(
                    status_code=403,
                    content={"detail": {"path": path, "reason": "自助注册已关闭，请联系管理员开通账号"}},
                )
                await response(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        try:
            await authenticate_request(request)
        except HTTPException as exc:
            # 复用路由级依赖的 401 契约：detail={"path", "reason"} + WWW-Authenticate
            logger.warning(f"认证中间件拒绝: HTTP {exc.status_code} {method} {path} reason={exc.detail}")
            response = JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
                headers=exc.headers,
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
