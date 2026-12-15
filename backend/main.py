"""
QuantCell 主入口文件

仅保留应用初始化和入口级功能，所有业务逻辑已迁移至：
- services/: 业务逻辑模块
- core/: 核心功能模块（生命周期、调度器）
- api/: API路由模块
- utils/: 工具模块
"""

import asyncio
import sys

# 首先导入策略模型和回测模型以确保正确的表结构被使用
# 这必须在导入 collector.db.models 之前完成
import typer  # CLI 入口参数解析（项目规范：带参数脚本统一用 typer）
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import agent.models
import backtest.models
import strategy.models
from collector.db import init_db

# 导入核心模块
from config.settings import get_settings
from core import lifespan
from core.port_manager import PortAllocationError, port_manager
from utils.config_manager import get_flag
from utils.logger import LogType, get_logger
from worker.graceful_shutdown import uvicorn_graceful_timeout

# P1-01：worker.shutdown.use_config_timeouts 关闭时回退的旧 uvicorn 优雅窗口（S）
_LEGACY_UVICORN_GRACE = 6

# 获取主模块日志器
logger = get_logger(__name__, LogType.SYSTEM)

# 导入业务模块路由（标准化模块化架构）
from agent.api.routes import router as agent_router
from agent.tokens import router as agent_token_router
from ai.config import router as ai_model_router
from ai.polish import router as ai_polish_router
from ai.strategy import router as ai_model_strategy_router
from api.ensemble_routes import router as ensemble_router
from api.model_routes import router as models_router
from api.rl_routes import router as rl_router
from api.system_ports import router as system_ports_router
from api.vocab_routes import router as vocab_router  # 命名契约词汇表（P2-5）
from backtest import router as backtest_router
from collector.routes import router as collector_router
from common.notifications.routes import router as notification_router
from extensions.api import router as extensions_router
from factor import router as factor_router
from indicators.alerts_routes import router as indicator_alerts_router
from indicators.routes import router as indicators_router
from jobs.routes import router as jobs_router  # 作业池队列观测（M3）
from market.cffex_if.routes import router as cffex_if_market_router  # CFFEX IF 官方日线
from market.cn_a.routes import router as cn_a_market_router  # A 股市场数据（日线下载）
from market.crypto.routes import router as marketdata_router
from market.us.routes import router as us_market_router  # 美股日线下载（新浪 qfq）
from markets.routes import router as markets_router
from plugins.routes import router as plugins_router
from realtime.routes import realtime_router
from research.routes import research_ws_endpoint
from research.routes import router as research_router
from settings.routes import router as settings_router
from share import (
    models as share_models,  # 触发 share 模型注册到 Base.metadata
)
from share import router as share_router  # 分享系统路由
from strategy import router as strategy_router
from strategy.routes import preview_router
from utils.log_routes import router as log_router
from websocket.routes import router as websocket_router
from worker import router as worker_router
from worker.routes import websocket_endpoint

# 创建FastAPI应用实例（version 走 settings 单源，OpenAPI 与桌面端展示一致）
app = FastAPI(
    title="QuantCell API",
    description="量化交易系统API",
    version=get_settings().app_version,
    lifespan=lifespan,
)

# ========== 全局认证中间件（2026-12-05 认证缺口审计产出的兜底层） ==========
# 本项目 venv 实测 add_middleware 为「后注册者在外层」，因此必须最先 add
# （置于 CORS 之前），执行链为 Metrics -> RequestID -> CORS -> Auth -> 路由：
# 401 响应同样携带 X-Request-ID，CORS 预检不会被认证拦截。
# 豁免判定复用 utils.auth.is_auth_exempt（桌面 QUANTCELL_DESKTOP_LOCAL=1 全放行，
# 生产环境 fail-closed），白名单外一律 401。
from core.auth_middleware import AuthMiddleware

app.add_middleware(AuthMiddleware)

# ========== CORS 配置（统一走 config.settings，不再散落 os.environ） ==========
from config.settings import get_cors_origin_list

_cors_origins = get_cors_origin_list()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ========== request_id 链路追踪中间件（注册在 CORS 之后，位于最外层先执行） ==========
# 为每个请求注入 trace_id 日志上下文，并在响应头回传 X-Request-ID
from core.middleware import RequestIDMiddleware

app.add_middleware(RequestIDMiddleware)

# ========== Prometheus 指标埋点中间件（P2-01，开关 observability.metrics_enabled 默认关） ==========
# 注册在 RequestID 之后 → 内层：开关关闭时直通零开销，不改变现有追踪行为
from observability.http import MetricsMiddleware

app.add_middleware(MetricsMiddleware)

# 注册业务路由（保持向后兼容）
app.include_router(ai_model_router)
app.include_router(ai_model_strategy_router)
app.include_router(ai_polish_router)
app.include_router(collector_router)
app.include_router(settings_router)
app.include_router(factor_router)
# alerts 路由必须先于 indicators_router 挂载：indicators 的 GET /{indicator_id}
# 会把 /api/v1/indicators/alerts 当作 indicator_id 吞掉，int("alerts") 转换失败返回 422
app.include_router(indicator_alerts_router)  # 指标信号提醒规则 CRUD/测试发送（P2-07）
app.include_router(indicators_router)
app.include_router(marketdata_router)  # /chart 订单簿快照/OI/资金费率历史补充接口
app.include_router(cn_a_market_router)  # A 股市场数据（AKShare 日线下载）
app.include_router(cffex_if_market_router)  # CFFEX IF 官方日线/结算价
app.include_router(us_market_router)  # 美股日线（新浪 qfq）
app.include_router(strategy_router)
app.include_router(preview_router, prefix="/api/v1")  # /api/v1/strategies/preview 价格计划预览（spec §3.3）
app.include_router(backtest_router)
app.include_router(markets_router)  # 共享市场目录 + 四功能能力矩阵
app.include_router(jobs_router)  # GET /api/v1/jobs/queue 进程池队列观测
app.include_router(realtime_router)
app.include_router(websocket_router)
app.include_router(worker_router)
app.include_router(share_router)  # 分享系统
app.include_router(log_router)
app.include_router(notification_router)
app.include_router(agent_router)
app.include_router(agent_token_router)  # P2-06 Agent Token 签发/撤销
app.include_router(system_ports_router)
app.include_router(plugins_router)
app.include_router(extensions_router)  # 桌面端可选扩展（非桌面环境下安装接口 503）
# Prometheus 指标端点（P2-01，开关关时 404）
from observability.routes import router as observability_router

app.include_router(observability_router)

# 能力开关只读端点（P2-02：按部署形态裁剪功能域，前端据此过滤菜单/降级）
from api.capabilities_routes import router as capabilities_router

app.include_router(capabilities_router)
# 命名契约词汇表（P2-5：GET /api/v1/vocab，前端类型生成与词汇表 UI 消费）
app.include_router(vocab_router)

# 模型/集成/RL 服务路由
app.include_router(models_router)
app.include_router(ensemble_router)
app.include_router(rl_router)
# 研究模块（AI 研究闭环；router 自带 /research 前缀，这里统一补 /api/v1）
app.include_router(research_router)

# 注册 Worker WebSocket 端点
app.websocket("/ws/worker")(websocket_endpoint)

# 注册研究事件 WebSocket 端点（认证走 query token，见 research/routes.py）
app.websocket("/ws/research")(research_ws_endpoint)

# 插件路由注册会在应用启动时通过lifespan函数完成
# 这里不需要提前注册，插件会在应用启动时动态加载和注册


# 全局 422 验证错误处理器
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """处理请求验证错误，返回友好的错误信息

    Args:
        request: 请求对象
        exc: 验证错误异常

    Returns:
        JSONResponse: 包含友好错误信息的 JSON 响应
    """
    errors = exc.errors()
    error_messages = []
    serializable_errors = []

    for error in errors:
        loc = error.get("loc", [])
        msg = error.get("msg", "")
        error_type = error.get("type", "")
        input_value = error.get("input", "")

        # 构建字段路径
        field_path = ".".join(str(x) for x in loc if x != "body")

        # 根据错误类型提供友好的错误信息
        if "missing" in error_type:
            friendly_msg = f"缺少必填字段: {field_path}"
        elif "type_error" in error_type or "value_error" in error_type:
            friendly_msg = f"字段 '{field_path}' 的值无效: {msg}"
        elif "min_length" in error_type:
            friendly_msg = f"字段 '{field_path}' 的值太短: {msg}"
        elif "max_length" in error_type:
            friendly_msg = f"字段 '{field_path}' 的值太长: {msg}"
        else:
            friendly_msg = f"字段 '{field_path}': {msg}"

        error_messages.append(friendly_msg)

        # 构建可序列化的错误信息
        serializable_error = {
            "type": error_type,
            "loc": [str(x) for x in loc],
            "msg": msg,
            "input": str(input_value) if input_value is not None else None,
        }
        serializable_errors.append(serializable_error)

    # 构建完整的错误信息
    detail_message = "; ".join(error_messages) if error_messages else "请求参数验证失败"

    logger.warning(f"请求验证失败: {detail_message}")

    return JSONResponse(
        status_code=422,
        content={
            "code": 422,
            "message": detail_message,
            "data": {"errors": serializable_errors},
        },
    )


# 全局 HTTPException 处理器（统一响应结构，保持 detail 原样透传）
# detail 可能是 str / dict / list，现有前端与测试均依赖 {"detail": ...} 的形态
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """处理业务抛出的 HTTPException

    覆盖所有 HTTPException（含 404/405 等框架内部抛出的），
    保持 FastAPI 默认的 {"detail": ...} 响应结构，并透传自定义响应头。

    Args:
        request: 请求对象
        exc: HTTPException 实例

    Returns:
        JSONResponse: 与默认行为一致的错误响应
    """
    logger.warning(f"HTTP {exc.status_code}: {exc.detail}")
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers,
    )


# 全局未捕获异常兜底：记录完整堆栈，返回通用 500（不向前端泄露内部细节）
@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """捕获所有未被业务代码处理的异常

    防止任何一条请求路径因未捕获异常而返回裸 500；异常详情仅写入日志，
    响应只包含通用提示，避免把内部实现细节暴露给调用方。

    Args:
        request: 请求对象
        exc: 未捕获异常

    Returns:
        JSONResponse: 通用 500 错误响应
    """
    logger.error(
        f"未捕获异常: {request.method} {request.url.path} -> {type(exc).__name__}: {exc}",
        extra={"path": request.url.path, "method": request.method},
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误"},
    )


@app.get("/")
async def read_root():
    """根路径处理函数

    Returns:
        dict: 欢迎信息
    """
    return {"message": "欢迎使用量化交易系统", "current_locale": "zh-CN"}


@app.get("/health")
async def health_check():
    """健康检查端点

    Returns:
        dict: 服务状态信息（含引擎状态）
    """
    try:
        # 延迟 import：worker.strategy_manager 在模块加载时会初始化线程池等资源，
        # 放在函数内可避免拖慢 main 模块导入（与原有 engine 懒加载同一考量）。
        from worker.strategy_manager import worker_system

        # engine_status 内部持策略表锁，放线程池避免探针期间阻塞事件循环
        engine_status = await asyncio.to_thread(worker_system.engine_status)
    except Exception:
        engine_status = {"status": "not_initialized"}
    return {
        "status": "ok",
        "service": "QuantCell API",
        "engine": engine_status,
    }


def get_uvicorn_log_level() -> str:
    """获取uvicorn日志级别

    优先级：环境变量 LOG_LEVEL（经 pydantic-settings）> config.toml 的 logging.level > 默认 INFO

    Returns:
        str: 日志级别 (DEBUG, INFO, WARNING, ERROR, CRITICAL)
    """
    from pathlib import Path

    import tomllib

    from config.settings import get_settings

    # 环境变量优先（pydantic-settings 自动读取 LOG_LEVEL / .env）
    env_level = get_settings().log_level
    if env_level:
        return env_level.upper()

    # 然后检查配置文件
    config_paths = [
        Path(__file__).parent / "config.toml",
        Path(__file__).parent / "config.local.toml",
    ]

    for config_path in config_paths:
        if config_path.exists():
            try:
                with open(config_path, "rb") as f:
                    config = tomllib.load(f)
                    level = config.get("logging", {}).get("level", "INFO")
                    return level.upper()
            except Exception:
                pass

    return "INFO"


def main(
    host: str = typer.Option("localhost", "--host", help="服务器监听地址 (默认: localhost)"),
    port: int | None = typer.Option(None, "--port", help="首选端口号（留空则自动分配）"),
    debug: bool = typer.Option(False, "--debug", help="启用调试模式 (设置日志级别为 DEBUG)"),
    reload: bool = typer.Option(
        False, "--reload", help="开发热重载：改 backend/*.py 自动重启进程（默认关闭，避免 DuckDB 锁与 worker 泵双开）"
    ),
) -> None:
    """启动 QuantCell API 服务

    使用 uvicorn 作为 ASGI 服务器，在 localhost:8000 默认启动应用；
    默认禁用自动重载，避免 DuckDB 锁冲突；开发时用 --reload 显式开启。
    """

    # ========== 关闭机制说明 ==========
    # 不安装自定义 SIGINT/SIGTERM 处理器，让 uvicorn 默认处理
    # uvicorn 收到信号后会：
    #   1. 触发 lifespan 的 shutdown 事件（清理 worker_system + service）
    #   2. 关闭 HTTP 服务器
    #   3. 正常退出事件循环
    # 自定义信号处理器会覆盖 uvicorn 的默认行为，导致进程无法退出
    #
    # 兜底机制：lifespan shutdown 事件中已包含 5 秒强制退出定时器
    # ==============================================================

    # ========== 集成 PortManager 动态端口分配 ==========
    try:
        if port:
            port_manager.set_preferred_port("fastapi", port)

        fastapi_port = port_manager.get_port("fastapi")
        logger.info(f"[PortManager] FastAPI 服务将使用端口: {fastapi_port}")

        if fastapi_port != 8000:
            logger.warning(f"[PortManager] 默认端口 8000 被占用，已自动切换到 {fastapi_port}")

    except PortAllocationError as e:
        logger.error(f"[PortManager] 端口分配失败: {e}")
        logger.error("[PortManager] 请检查端口占用情况或手动指定其他端口")
        sys.exit(1)
    # ========== PortManager 集成完毕 ==========

    # 只在主进程中初始化数据库，避免热重载时的锁冲突
    init_db()

    # 获取日志级别配置
    log_level = "DEBUG" if debug else get_uvicorn_log_level()

    uvicorn.run(
        "main:app",  # 指定应用路径
        host=host,  # 主机地址
        port=fastapi_port,  # 使用动态分配的端口
        reload=reload,  # 默认关闭避免 DuckDB 锁冲突；开发时 --reload 显式开启
        # ponytail: 热重载时 uvicorn 在子进程里 import main:app，init_db() 仍在父进程执行一次，
        # 所以 DB 锁不会被两个工作进程同时持有；若换成 --workers N 多进程部署则不能用 reload
        reload_dirs=["."] if reload else None,
        log_level=log_level.lower(),  # 设置日志级别
        # 优雅关停窗口从 ShutdownConfig 派生（P1-01），不再硬编码：保证
        # lifespan 停机预算(30) < uvicorn 窗口(35) < 看门狗(40) 链式余量成立；
        # 浏览器持有的 SSE/WebSocket 不会主动断开，默认 None 会无限等待导致
        # 一次 Ctrl+C 退不掉，超时后 uvicorn 强制取消任务，看门狗最后兜底。
        timeout_graceful_shutdown=(
            uvicorn_graceful_timeout()
            if get_flag("worker.shutdown.use_config_timeouts", True)
            else _LEGACY_UVICORN_GRACE
        ),
    )


if __name__ == "__main__":
    """当直接运行此文件时启动应用（typer 解析 --host/--port/--debug）"""
    typer.run(main)
