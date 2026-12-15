"""
Worker API路由定义

整合所有Worker相关的API端点
薄封装层：所有业务逻辑委托给 WorkerCoreService
"""

import asyncio
import contextlib
import json
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, Field
from sqlalchemy import func

from config.capabilities import require_live_trading
from markets.capabilities import ensure_supported
from markets.catalog import MarketSelectionError
from strategy.decision_recording import list_decisions_from_file, load_record_by_seq, worker_replay_path
from utils.auth import authenticate_request, get_current_user
from utils.logger import LogType, get_logger
from utils.rbac import Permission, require_permission
from worker.state import connection_manager, strategy_registry

from . import crud, schemas
from .core_service import worker_core_service
from .decorators import handle_worker_exceptions
from .dependencies import (
    _OWNER_FILTER_EXEMPT_ROLES,
    check_worker_permission,
    get_db_session,
)
from .exceptions import (
    WorkerAlreadyRunningException,
    WorkerNotFoundException,
)
from .models import Worker, WorkerCapital, WorkerTrade
from .vocab import normalize_position_side, normalize_side
from .worker_state import worker_state_manager

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = get_logger(__name__, LogType.APPLICATION)


def _validate_worker_market(config: schemas.TradingConfig) -> None:
    """市场能力校验；不支持的组合按 400 返回，而不是 500。"""
    try:
        ensure_supported("worker", config.asset_class, config.venue, config.instrument_class)
    except MarketSelectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validate_stored_worker_market(worker: Worker) -> None:
    config = worker.get_trading_config_dict()
    if config.get("migration_status") == "unresolved":
        reason = str(config.get("migration_error") or "市场配置无法自动迁移")
        raise HTTPException(status_code=400, detail=f"Worker 市场配置待迁移：{reason}")
    try:
        ensure_supported(
            "worker",
            config.get("asset_class"),
            config.get("venue"),
            config.get("instrument_class"),
        )
    except MarketSelectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _worker_owner_filter(current_user: dict) -> int | None:
    """按当前用户决定 worker 列表归属过滤。

    - 鉴权开启：human（role=user/guest）只能看到 owner_id 等于自己的 worker；
      admin/agent 免过滤。user_id 是 JWT sub，human 为数字串，解析失败宁可
      不返回数据（-1）也不全量泄露。
    - 鉴权关闭（debug/桌面本地，config.toml security.auth_enabled=false）：
      get_current_user 返回 {}，当前不存在"用户"概念——单机模式不过滤，
      与整个平台在该模式下的行为（调试、本地跑通）一致。
    """
    role = current_user.get("role")
    if not role:
        # 鉴权关闭路径：{} 或缺 role 一律视为单机模式
        return None
    if role in _OWNER_FILTER_EXEMPT_ROLES:
        return None
    try:
        return int(current_user.get("user_id"))
    except (TypeError, ValueError):
        return -1


router = APIRouter(
    prefix="/api/v1/workers",
    tags=["workers"],
    responses={
        404: {"description": "Worker不存在"},
        500: {"description": "服务器内部错误"},
    },
)


def _side_filter(side: str | None) -> str | None:
    """buy/sell 值域查询参数归一：空值透传 None，垃圾值转 422（不 500）。"""
    if not side:
        return None
    try:
        return normalize_side(side)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def _position_side_filter(side: str | None) -> str | None:
    """long/short/both 值域查询参数归一（positions 端点的 side 参数语义=持仓方向）。"""
    if not side:
        return None
    try:
        return normalize_position_side(side)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def _strategy_has_price_plan(strategy_name: str | None) -> bool:
    """详情接口的策略价格计划能力位（strategy registry AST 探测）。

    registry 读不到 / 探测异常一律回退 False（前端详情页据此隐藏价格计划入口），
    绝不让详情接口因能力探测炸掉。
    """
    if not strategy_name:
        return False
    try:
        # 函数内 import：strategy.service 在模块加载期与 workers 包有循环依赖
        # （同 strategy_manager._persist_worker_price_plan）
        from strategy.routes import get_strategy_service

        return bool(get_strategy_service().has_price_plan(strategy_name))
    except Exception as exc:
        logger.debug(f"has_price_plan 探测失败，回退 False: name={strategy_name}, err={exc}")
        return False


# ==================== WebSocket端点 ====================


async def websocket_endpoint(
    websocket: WebSocket,
    token: str | None = Query(None),
):
    # 认证失败：先 accept 才能 close（4401 自定义未授权），与 /ws/research 行为对齐
    try:
        await authenticate_request(websocket, token=token)
    except HTTPException:
        await websocket.accept()
        await websocket.close(code=4401)
        return
    await connection_manager.connect(websocket)
    await websocket.send_json({"type": "connection", "status": "connected"})

    last_snapshot_time = time.time()
    try:
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=2.0)
                try:
                    msg = json.loads(data)
                    if msg.get("type") == "ping":
                        await websocket.send_json({"type": "pong"})
                except json.JSONDecodeError:
                    pass
            except TimeoutError:
                await websocket.send_json({"type": "heartbeat"})

            now = time.time()
            if now - last_snapshot_time >= 3.0:
                strategies = [s.to_dict() for s in strategy_registry.list_all()]
                await websocket.send_json(
                    {
                        "type": "state_snapshot",
                        "strategies": strategies,
                        "timestamp": datetime.now(UTC).isoformat(),
                    }
                )
                last_snapshot_time = now
    except WebSocketDisconnect:
        connection_manager.disconnect(websocket)


# ==================== 基础管理模块 ====================


@router.post(
    "",
    response_model=schemas.ApiResponse,
    # P1-07 权限灰度：写 worker 需 WORKER_WRITE（enforcement off 时依赖直接放行）
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE))],
)
@handle_worker_exceptions("创建Worker")
async def create_worker(
    request: schemas.WorkerCreate,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """创建新的Worker节点 - 委托给 WorkerCoreService"""
    _validate_worker_market(request.trading_config)
    # P2-02 实盘闸门：live_trading 能力关闭时拒绝创建 live/testnet 配置的 worker
    require_live_trading(request.trading_config.trading_mode)
    data = request.dict()
    # P1-07 工人属地：归属来自登录态（JWT sub），服务端注入不信任前端传值；
    # debug 假用户/非数字 sub 归为无归属（None），不阻断创建
    with contextlib.suppress(TypeError, ValueError):
        data["owner_id"] = int(current_user.get("user_id"))
    result = await worker_core_service.async_create_worker(data)
    return schemas.ApiResponse(code=0, message="Worker创建成功", data=result)


@router.get("", response_model=schemas.ApiResponse)
@handle_worker_exceptions("获取Worker列表")
async def list_workers(
    status: str | None = Query(None, description="按状态筛选"),
    strategy_id: int | None = Query(None, description="按策略ID筛选"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    获取Worker列表（支持分页、状态筛选和策略筛选）

    每个列表项包含简化的实时状态信息：
    - _status: 当前状态 (starting/running/stopping/stopped/error)
    - _pid: 进程ID
    - _updated_at: 状态最后更新时间

    性能优化：使用 get_all_states() 批量获取，避免 N+1 查询问题
    """
    result = await worker_core_service.async_list_workers(
        status=status,
        strategy_id=strategy_id,
        page=page,
        page_size=page_size,
        owner_id=_worker_owner_filter(current_user),
    )

    all_states = await worker_state_manager.get_all_states()
    items = result.get("items", [])
    # 运行时快照一次取齐（进程内缓存）：last_price 用于推导计划触发进度
    runtime_snapshots = {r.worker_id: r.to_dict() for r in strategy_registry.list_all()}

    for item in items:
        worker_id = item.get("id")
        if not worker_id:
            continue
        # get_all_states 只返回缓存中已水合的记录；后端重启后缓存为空，
        # 未命中会导致列表与 GET /{id}/state（有惰性水合）口径分裂——
        # 列表显示 DB 残留值（如 interrupted），单查显示修正后的 stopped。
        # 因此未命中时必须走 get_state 触发同样的惰性水合，保证口径一致。
        state = all_states.get(worker_id) or await worker_state_manager.get_state(worker_id)
        if state:
            item["_status"] = state.status
            item["_pid"] = state.pid
            item["_updated_at"] = state.updated_at.isoformat()
            # 启动/重启失败原因直接随列表返回（此前只在详情接口有，异常行展开为空）
            item["_error_message"] = state.error_message
            # 优先使用实时状态覆盖数据库中的过时status值
            item["status"] = state.status

        # 列表摘要 chip 数据源（spec §4.A 列表展开面板）：只带计数/下一触发，
        # 不带全量 levels。config 随 items 的 to_dict 一起带出，零额外查询；
        # 未固化/固化失败（pending 计划为空）的行不加 plan_summary 字段。
        plan_entry = (item.get("config") or {}).get("price_plan")
        plan = (plan_entry or {}).get("plan")
        if plan:
            item["plan_summary"] = {
                "layer_total": len(plan.get("levels") or []),
                **_plan_runtime_progress(plan, runtime_snapshots.get(worker_id)),
            }

    return schemas.ApiResponse(code=0, message="success", data=result)


@router.get(
    "/stats/pnl-overview",
    response_model=schemas.ApiResponse,
    summary="首页 KPI 今日盈亏（近 24h 已实现盈亏占配置资金比 + 昨日同期对照）",
)
@handle_worker_exceptions("获取今日盈亏汇总")
async def get_pnl_overview(
    hours: int = Query(24, ge=1, le=168, description="回看小时数"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """首页看板「今日盈亏」口径（只算真实数据，算不出的留空）：

    - 分子 = SUM(worker_trades.realized_pnl)，窗口按 entry_time 过滤（与
      ``crud.sum_daily_realized_pnl`` 的日度口径同源）；realized_pnl 是配对
      **毛**盈亏（见 paper_trade_sync 模块头：手续费不挤入盈亏，live 口径与
      币安 myTrades.realizedPnl 一致），因此这里不宣称「已扣手续费」。
    - 分母 = 配置资金合计：worker_capital.initial_capital（有行时）否则
      workers.config.initial_capital。``current_capital`` 全库无写入方，
      读它只会拿到默认值，不构成「当前权益」，故不用。
    - 分母为 0（历史 worker 未配初始资金）→ ``pnl_pct`` 为 null，前端渲染「—」。
    - 归属过滤与列表同口径（``_worker_owner_filter``）。

    「较昨日同期」口径（``prev_*``）：把同一窗口整体前移一个 ``hours``，即
    ``[now-2h, now-h)``。分子分母与今日**完全同源**（同一 SUM/COUNT 子查询、
    同一 ``Σ initial_capital``），只换时间边界，不另立算法；因此
    ``pnl_pct - prev_pnl_pct`` 是百分点差，可直接展示为 pp。

    只读聚合，不改动任何既有接口字段。
    """
    owner_id = _worker_owner_filter(current_user)
    query = db.query(Worker.id, Worker.config)
    if owner_id is not None:
        query = query.filter(Worker.owner_id == owner_id)
    rows = query.all()
    worker_ids = [row[0] for row in rows]

    # 单一时点算两个窗口的边界：今日 [window_start, +∞)，昨日同期 [prev_start, window_start)
    now = datetime.now()
    window_start = now - timedelta(hours=hours)
    prev_start = window_start - timedelta(hours=hours)

    def _window_totals(start: datetime | None, end: datetime | None) -> tuple[float, int]:
        """按 entry_time 统计窗口内已实现盈亏与成交笔数（None 表示该侧不限）。"""
        if not worker_ids:
            return 0.0, 0
        q = db.query(
            func.coalesce(func.sum(WorkerTrade.realized_pnl), 0.0),
            func.count(WorkerTrade.id),
        ).filter(
            WorkerTrade.worker_id.in_(worker_ids),
            WorkerTrade.realized_pnl.isnot(None),
        )
        if start is not None:
            q = q.filter(WorkerTrade.entry_time >= start)
        if end is not None:
            q = q.filter(WorkerTrade.entry_time < end)
        pnl, trades = q.one()
        return float(pnl or 0.0), int(trades or 0)

    realized, trade_count = _window_totals(window_start, None)
    prev_realized, prev_trade_count = _window_totals(prev_start, window_start)

    capital = 0.0
    if worker_ids:
        cap_rows = dict(
            db.query(WorkerCapital.worker_id, WorkerCapital.initial_capital)
            .filter(WorkerCapital.worker_id.in_(worker_ids))
            .all()
        )
        for worker_id, config_json in rows:
            cap = cap_rows.get(worker_id)
            if cap is None:
                try:
                    cap = float(json.loads(config_json or "{}").get("initial_capital") or 0.0)
                except (TypeError, ValueError):
                    cap = 0.0
            capital += float(cap or 0.0)

    return schemas.ApiResponse(
        code=0,
        message="success",
        data={
            "window_hours": hours,
            "realized_pnl": round(realized, 8),
            "trade_count": trade_count,
            "capital": round(capital, 8),
            # 分母为 0 时不给百分比：0/0 不是 0%，是无意义
            "pnl_pct": round(realized / capital * 100, 4) if capital > 0 else None,
            # 昨日同期（now-2h ~ now-h）：同一分子口径、同一分母，仅窗口前移
            "prev_realized_pnl": round(prev_realized, 8),
            "prev_trade_count": prev_trade_count,
            "prev_pnl_pct": round(prev_realized / capital * 100, 4) if capital > 0 else None,
        },
    )


class RustLogLevelRequest(BaseModel):
    """Rust 引擎日志级别切换请求体（多选集合，Literal 兜死枚举，min_length=1 拒绝空选）"""

    levels: list[Literal["error", "warn", "info", "debug"]] = Field(min_length=1)


@router.get(
    "/rust-log-level",
    response_model=schemas.ApiResponse,
    summary="读取 Rust 引擎日志级别",
)
@handle_worker_exceptions("获取Rust日志级别")
async def get_rust_log_level() -> schemas.ApiResponse:
    """读取 axon 日志桥当前级别（进程级全局，重启回退 warn）"""
    # 函数内 import：worker/__init__ 顺序加载 manager→routes→strategy_manager，
    # routes 顶部反向 import 会撞上注册未完成的 worker 包形成导入环
    from worker import strategy_manager as sm

    return schemas.ApiResponse(code=0, message="success", data={"level": sm.get_rust_log_level()})


@router.post(
    "/rust-log-level",
    response_model=schemas.ApiResponse,
    summary="切换 Rust 引擎日志级别",
    description="前端多选级别集合，后端聚合取最详细档作为 Rust 单门限；进程级全局生效（同时影响所有 live/paper worker 的 Rust 日志输出），后端重启后回退 warn",
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE))],
)
@handle_worker_exceptions("切换Rust日志级别")
async def set_rust_log_level(req: RustLogLevelRequest) -> schemas.ApiResponse:
    """动态切换 axon 日志桥级别，live/paper 排障用，O(1) 生效无需重启"""
    # 函数内 import 原因同上（worker 包导入环）
    from worker import strategy_manager as sm

    level = sm.set_rust_log_levels(req.levels)
    return schemas.ApiResponse(code=0, message="success", data={"level": level})


@router.get(
    "/{worker_id}",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker详情")
async def get_worker(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    获取Worker详情（包含实时状态信息）

    返回内容：
    - 基础信息：来自数据库的 Worker 配置
    - _state_info：来自 state_manager 的实时状态详情
      * status: 当前状态 (starting/running/stopping/stopped/error)
      * previous_status: 前一状态
      * pid: 进程ID
      * started_at: 启动时间
      * stopped_at: 停止时间
      * error_message: 错误信息
      * updated_at: 状态最后更新时间
    """
    result = await worker_core_service.async_get_worker(worker_id)

    state = await worker_state_manager.get_state(worker_id)
    if state:
        result["_state_info"] = state.to_dict()

    return schemas.ApiResponse(code=0, message="success", data=result)


def _plan_runtime_progress(plan: dict, snapshot: dict | None) -> dict:
    """由最新价推导固化计划的运行态增量（spec §4.A：已触发打勾/淡化 + 下一触发）。

    口径（tests/unit/worker/test_plan_runtime_progress.py 钉死）：triggered =
    严格穿越（buy 跌破层价 / sell·tp 升破），恰在层价上不算；next_trigger =
    按计划层序找第一个「未到价」的层（到价判定含相等——入口层恰在现价时不
    重复提示，也不计入已触发）。
    ponytail: 用最新价单点穿越近似触发计数，且层触发按计划层序推进（网格双向
    挂单的并行语义取顺序近似）——停机期间跳空会少记，精确口径应回放 decisions
    流（升级路径：decision type=plan_fill）。
    """
    last_price = None
    if snapshot:
        status = snapshot.get("status")
        # status 兼容两种形态：runtime.to_dict 是字符串（取顶层 last_price），
        # 旧式嵌套快照是 {"status": {"last_price": ...}}
        last_price = (status.get("last_price") if isinstance(status, dict) else None) or snapshot.get("last_price")
    levels = [lv for lv in (plan.get("levels") or []) if lv.get("action") in ("buy", "sell", "tp")]
    # last_price 未就绪（None）或非法（<=0，如刚启动快照尚未收到行情）时无运行态增量可算；
    # 0 值放行会在 distance_pct 除零炸 500（2026-11-28 多标的启动冒烟踩坑）
    if last_price is None or last_price <= 0 or not levels:
        return {
            "triggered_count": 0,
            "triggered_indexes": [],
            "next_trigger": None,
            "last_price": last_price,
        }
    triggered = [
        lv for lv in levels if (lv["price"] > last_price if lv["action"] == "buy" else lv["price"] < last_price)
    ]
    reached = {
        lv["index"]
        for lv in levels
        if (lv["price"] >= last_price if lv["action"] == "buy" else lv["price"] <= last_price)
    }
    nxt = next((lv for lv in levels if lv["index"] not in reached), None)
    return {
        "triggered_count": len(triggered),
        "triggered_indexes": [lv["index"] for lv in triggered],
        "last_price": last_price,
        "next_trigger": None
        if nxt is None
        else {
            "price": nxt["price"],
            "label": nxt.get("label"),
            "distance_pct": round((nxt["price"] - last_price) / last_price * 100, 2),
        },
    }


@router.get(
    "/{worker_id}/plan",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
    summary="worker 固化价格计划（含运行态增量）",
)
@handle_worker_exceptions("获取Worker价格计划")
async def get_worker_plan(
    worker_id: int,
    instrument_id: str | None = Query(None, description="统一标的 ID 过滤（多标的分散执行，缺省返回第一个标的）"),
):
    """返回启动时固化的执行中计划（改参数不影响运行中 worker）。

    计划在启动时按标的多份固化进 Worker.config['price_plan']（DB 即事实源）；
    无固化记录或计划为空时统一返回 pending。instrument_ids 返回全部标的的固化状态
    （[{instrument_id, state}]，详情页 chips 用）。
    """
    stored, instrument_states = crud.get_worker_price_plan(str(worker_id), instrument_id)
    if not stored or not stored.get("plan"):
        return schemas.ApiResponse(
            code=0,
            message="success",
            data={"state": "pending", "plan": None, "instrument_ids": instrument_states},
        )
    # 运行态快照与 /{worker_id}/state 的 runtime 字段同源（strategy_registry 进程内缓存）
    runtime = strategy_registry.get(worker_id)
    snapshot = runtime.to_dict() if runtime is not None else None
    return schemas.ApiResponse(
        code=0,
        message="success",
        data={
            "state": "fixed",
            "instrument_id": stored.get("instrument_id"),
            "ref_price": stored["ref_price"],
            **_plan_runtime_progress(stored["plan"], snapshot),
            "plan": stored["plan"],
            "instrument_ids": instrument_states,
        },
    )


@router.get(
    "/{worker_id}/state",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker状态")
async def get_worker_state(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    获取Worker详细状态信息（专用端点）

    用于前端轮询或 WebSocket 推送，返回完整的 WorkerState 对象。
    同时从数据库查询Worker基本信息（名称、策略、交易配置等）并合并返回。

    返回内容：
    - worker_id: Worker ID
    - name: Worker名称
    - status: 当前状态 (starting/running/stopping/stopped/error)
    - previous_status: 前一状态
    - strategy_id: 策略ID
    - asset_class / venue / instrument_class: 市场身份
    - instrument_ids: 统一标的 ID 列表
    - interval: K线周期（canonical 键，旧名 timeframe 已废弃）
    - pid: 进程ID
    - started_at: 启动时间 (ISO 8601)
    - stopped_at: 停止时间 (ISO 8601)
    - error_message: 错误信息（如果有）
    - updated_at: 状态最后更新时间 (ISO 8601)
    - strategy_info: 策略基本信息（含 has_price_plan 价格计划能力位）

    性能特点：
    - 内存缓存查询状态，数据库查询Worker信息
    - 适合高频轮询场景

    示例请求:
        GET /api/workers/10/state
    """
    state = await worker_state_manager.get_state(worker_id)

    if not state:
        raise HTTPException(status_code=404, detail=f"Worker {worker_id} 状态信息不存在")

    result = state.to_dict()

    worker = crud.get_worker(db, worker_id)
    if worker:
        result["name"] = worker.name
        result["strategy_id"] = worker.strategy_id
        trading_config = worker.get_trading_config_dict()
        result["asset_class"] = trading_config.get("asset_class")
        result["venue"] = trading_config.get("venue")
        result["instrument_class"] = trading_config.get("instrument_class")
        result["instrument_ids"] = worker.get_instrument_ids()
        result["interval"] = worker.get_interval()
        result["trading_mode"] = trading_config.get("trading_mode", "paper")

        strategy_info = None
        if worker.strategy:
            strategy_info = {
                "id": worker.strategy.id,
                "name": worker.strategy.name,
                "description": worker.strategy.description,
                "strategy_type": worker.strategy.strategy_type,
                "version": worker.strategy.version,
                # has_price_plan：registry AST 探测（方法声明），失败回退 False
                "has_price_plan": _strategy_has_price_plan(worker.strategy.name),
            }
            # has_decision 双来源合并：registry 侧 has_decision_layer（源码显式 import
            # decision_service → cascade_signal 类）OR strategy_type==RL（启动链路
            # 硬编码 wrap_rl_predict 插桩）。探测失败均回退 False，详情接口不因探测炸掉。
            try:
                from strategy.routes import get_strategy_service

                registry = get_strategy_service().get_strategy(worker.strategy.name)
                reg_map = registry if isinstance(registry, dict) else {}
                has_layer = bool(reg_map.get("has_decision_layer"))
            except Exception as exc:
                logger.debug(f"has_decision_layer 探测失败，回退 False: name={worker.strategy.name}, err={exc}")
                has_layer = False
            st = worker.strategy.strategy_type
            st_value = getattr(st, "value", st)
            strategy_info["has_decision"] = bool(has_layer or st_value == "rl")
        result["strategy_info"] = strategy_info

    logger.debug(f"获取Worker {worker_id} 状态: {state.status}")

    return schemas.ApiResponse(code=0, message="success", data=result)


@router.get(
    "/{worker_id}/decisions",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker决策列表")
async def get_worker_decisions(
    worker_id: int,
    limit: int = Query(500, ge=1, le=2000, description="最多返回条数（按时间倒序取最近 N 条）"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取该 Worker 的 cascade 决策轻列表（录制文件 worker_{id}.jsonl）。

    - 数据源为 paper/testnet 运行期录制，按时间倒序返回最近 limit 条
    - 非 cascade 策略、或该 Worker 从未启动过 → decisions 为空列表
    - P2 之前启动的旧录制文件（{strategy}_{mode}_{ts}.jsonl）不读取（不迁移）
    """
    if crud.get_worker(db, worker_id) is None:
        raise HTTPException(status_code=404, detail=f"Worker {worker_id} 不存在")

    # 录制为 append-only，尾部 max_rows=limit 行即最新；list_decisions_from_file 内部
    # 用 deque(maxlen=limit) 只留尾部，内存 O(limit)，单次遍历同时统计 total（无需全量排序）
    rows, total = list_decisions_from_file(worker_replay_path(worker_id), max_rows=limit, return_total=True)
    rows.reverse()  # 最新在前（deque 保留的是文件升序尾段，倒序即时间倒序）
    return schemas.ApiResponse(
        code=0,
        message="ok",
        data={"worker_id": worker_id, "total": total, "decisions": rows},
    )


@router.get(
    "/{worker_id}/decisions/detail",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker单条决策详情")
async def get_worker_decision_detail(
    worker_id: int,
    seq: int = Query(..., ge=0, description="录制 JSONL 的原始行号（0-based）"),
    fingerprint: str = Query(..., min_length=64, max_length=64, description="录制行指纹，防行号错位"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """按 (_seq, fingerprint) 返回完整录制行（含 state/questions/meta/s1_raw 等）。"""
    if crud.get_worker(db, worker_id) is None:
        raise HTTPException(status_code=404, detail=f"Worker {worker_id} 不存在")

    path = worker_replay_path(worker_id)
    if not path.is_file():
        return schemas.ApiResponse(
            code=1,
            message=f"决策录制文件不存在（Worker {worker_id} 未运行过 cascade 策略）",
            data={},
        )

    record = load_record_by_seq(path, seq, fingerprint)
    if record is None:
        return schemas.ApiResponse(
            code=1,
            message=f"决策详情未命中：seq={seq} 与 fingerprint 不匹配或行超出范围",
            data={},
        )
    return schemas.ApiResponse(code=0, message="ok", data=record)


@router.put(
    "/{worker_id}",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("更新Worker")
async def update_worker(
    worker_id: int,
    request: schemas.WorkerUpdate,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """更新Worker配置 - 委托给 WorkerCoreService"""
    if request.trading_config is not None:
        _validate_worker_market(request.trading_config)
    result = await worker_core_service.async_update_worker(worker_id, request.dict(exclude_unset=True))
    return schemas.ApiResponse(code=0, message="Worker更新成功", data=result)


@router.patch(
    "/{worker_id}/config",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("更新Worker配置")
async def update_worker_config(
    worker_id: int,
    request: schemas.WorkerConfigUpdate,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """部分更新Worker配置 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_update_worker_config(worker_id, request.config)
    return schemas.ApiResponse(code=0, message="配置更新成功", data=result)


@router.delete(
    "/{worker_id}",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("删除Worker")
async def delete_worker(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """删除Worker - 委托给 WorkerCoreService"""
    await worker_core_service.async_delete_worker(worker_id)
    return schemas.ApiResponse(code=0, message="Worker删除成功")


@router.post(
    "/{worker_id}/clone",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("克隆Worker")
async def clone_worker(
    worker_id: int,
    request: schemas.WorkerCloneRequest,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """克隆Worker - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_clone_worker(
        worker_id, request.new_name, request.copy_config, request.copy_parameters
    )
    return schemas.ApiResponse(code=0, message="Worker克隆成功", data=result)


@router.post(
    "/batch",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE))],
)
@handle_worker_exceptions("批量操作Worker")
async def batch_operation(
    request: schemas.BatchOperationRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """批量操作Worker（支持批量启动、停止、重启）- 委托给 WorkerCoreService"""
    # P0-1 归属校验：批量端点接收 id 列表而非 path worker_id，逐个校验归属；
    # 非本人 worker 直接 403（宁整批拒绝也不放行越权子集）
    role = current_user.get("role")
    if role and role not in _OWNER_FILTER_EXEMPT_ROLES:
        try:
            owner_id = int(current_user.get("user_id"))
        except (TypeError, ValueError):
            owner_id = -1
        for wid in request.worker_ids:
            worker_rec = crud.get_worker(db, wid)
            if worker_rec is None:
                raise WorkerNotFoundException(wid)
            if worker_rec.owner_id != owner_id:
                raise HTTPException(status_code=403, detail=f"无权访问 Worker {wid}")
    # P2-02 实盘闸门：批量启动/重启时任一 live/testnet worker 命中即整批 403
    # （stop 是安全方向操作，不拦；命中后整批拒绝，避免部分启动造成状态混乱）
    if request.operation in ("start", "restart"):
        for wid in request.worker_ids:
            worker_rec = crud.get_worker(db, wid)
            if worker_rec is not None:
                require_live_trading(worker_rec.get_trading_config_dict().get("trading_mode", "paper"))
    result = await worker_core_service.async_batch_operation(request.worker_ids, request.operation)
    return schemas.ApiResponse(code=0, message="批量操作完成", data=result)


# ==================== 生命周期管理模块 ====================


@router.post(
    "/{worker_id}/lifecycle/start",
    response_model=schemas.ApiResponse,
    # 生命周期操作单独走 WORKER_OPERATE（启停/归档/优化），与配置写分离
    dependencies=[Depends(require_permission(Permission.WORKER_OPERATE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("启动Worker")
async def start_worker(
    worker_id: int,
    background_tasks: BackgroundTasks,
    body: schemas.WorkerStartRequest | None = None,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    启动Worker（异步操作）

    业务逻辑委托给 WorkerCoreService，状态管理由 WorkerStateManager 负责。

    可选 body：ref_price 为启动参考价，用于锚定并固化价格计划（缺省计划落 pending）。

    返回内容：
    - status: "starting" 表示已接收启动请求
    - message: 提示信息说明这是异步操作
    - _state_info: 当前状态快照（可选）

    错误处理：
    - 404: Worker 不存在
    - 409: 非法状态转换（如重复启动）
    - 400: 其他业务错误
    - 500: 内部服务器错误

    注意：此操作为异步执行，实际状态变更请通过 GET /workers/{worker_id}/state 轮询
    """
    # P2-02 实盘闸门：live/testnet 模式的 worker 启动需要 live_trading 能力；
    # worker 不存在时不抢答 404，交由 service 统一处理。paper 模式不受影响。
    worker_rec = crud.get_worker(db, worker_id)
    if worker_rec is not None:
        _validate_stored_worker_market(worker_rec)
        require_live_trading(worker_rec.get_trading_config_dict().get("trading_mode", "paper"))

    state = await worker_state_manager.get_state(worker_id)

    if state and state.status in ("running", "starting"):
        raise WorkerAlreadyRunningException(worker_id)

    # ref_prices（多标的启动弹窗逐标的采集）优先，缺省回落标量 ref_price
    ref_price = (body.ref_prices or body.ref_price) if body else None
    result = await worker_core_service.async_start_worker(worker_id, ref_price=ref_price)

    current_state = await worker_state_manager.get_state(worker_id)
    response_data = {
        "worker_id": worker_id,
        "status": "starting",
        "message": "Worker 启动请求已接收，正在异步处理中。请通过 GET /workers/{worker_id}/state 查询最新状态。",
    }
    if current_state:
        response_data["_state_snapshot"] = {
            "status": current_state.status,
            "updated_at": current_state.updated_at.isoformat(),
        }
    result.update(response_data)

    logger.info(f"Worker {worker_id} 启动请求已接收")

    return schemas.ApiResponse(code=0, message="Worker启动中（异步操作）", data=result)


@router.post(
    "/{worker_id}/lifecycle/stop",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_OPERATE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("停止Worker")
async def stop_worker(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    停止Worker（异步操作）

    业务逻辑委托给 WorkerCoreService，状态管理由 WorkerStateManager 负责。

    返回内容：
    - status: "stopping" 表示已接收停止请求
    - message: 提示信息说明这是异步操作
    - _state_info: 当前状态快照（可选）

    错误处理：
    - 404: Worker 不存在
    - 409: 非法状态转换（如重复停止）
    - 400: 其他业务错误
    - 500: 内部服务器错误

    注意：此操作为异步执行，实际状态变更请通过 GET /workers/{worker_id}/state 轮询
    """
    state = await worker_state_manager.get_state(worker_id)

    if state and state.status in ("stopped", "stopping"):
        raise HTTPException(
            status_code=409,
            detail=f"Worker {worker_id} 当前状态为 {state.status}，不允许再次停止。",
        )

    result = await worker_core_service.async_stop_worker(worker_id)

    current_state = await worker_state_manager.get_state(worker_id)
    response_data = {
        "worker_id": worker_id,
        "status": "stopping",
        "message": "Worker 停止请求已接收，正在异步处理中。请通过 GET /workers/{worker_id}/state 查询最新状态。",
    }
    if current_state:
        response_data["_state_snapshot"] = {
            "status": current_state.status,
            "updated_at": current_state.updated_at.isoformat(),
        }
    result.update(response_data)

    logger.info(f"Worker {worker_id} 停止请求已接收")

    return schemas.ApiResponse(code=0, message="Worker停止中（异步操作）", data=result)


@router.post(
    "/{worker_id}/lifecycle/restart",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_OPERATE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("重启Worker")
async def restart_worker(
    worker_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """重启Worker - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_restart_worker(worker_id)
    return schemas.ApiResponse(code=0, message="Worker重启中", data=result)


@router.post(
    "/{worker_id}/lifecycle/archive",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_OPERATE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("归档Worker journal")
async def archive_worker_journal(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """归档Worker journal - 移动到 archive/ 子目录，下次启动 fresh start 重锚"""
    result = await worker_core_service.async_archive_worker_journal(worker_id)
    return schemas.ApiResponse(code=0, message="归档完成", data=result)


@router.get(
    "/{worker_id}/lifecycle/status",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker实时状态")
async def get_worker_status(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取Worker实时状态 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_get_worker_status(worker_id)
    return schemas.ApiResponse(code=0, message="success", data=result)


@router.get(
    "/{worker_id}/lifecycle/health",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("Worker健康检查")
async def health_check(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """Worker健康检查 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_health_check(worker_id)
    return schemas.ApiResponse(code=0, message="success", data=result)


# ==================== 监控数据模块 ====================


@router.get(
    "/{worker_id}/monitoring/metrics",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker性能指标")
async def get_worker_metrics(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取Worker实时性能指标 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_get_worker_metrics(worker_id)
    return schemas.ApiResponse(code=0, message="success", data=result)


@router.get(
    "/{worker_id}/monitoring/metrics/history",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker历史指标")
async def get_metrics_history(
    worker_id: int,
    start_time: datetime | None = Query(None, description="开始时间"),
    end_time: datetime | None = Query(None, description="结束时间"),
    interval: str = Query("1m", description="时间间隔: 1m, 5m, 1h"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取历史性能指标 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_get_metrics_history(worker_id, start_time, end_time, interval)
    return schemas.ApiResponse(code=0, message="success", data=result)


@router.get(
    "/{worker_id}/monitoring/logs",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker日志")
async def get_worker_logs(
    worker_id: int,
    level: str | None = Query(None, description="日志级别筛选 (DEBUG/INFO/WARNING/ERROR)"),
    start_time: datetime | None = Query(None, description="开始时间 (ISO 8601)"),
    end_time: datetime | None = Query(None, description="结束时间 (ISO 8601)"),
    limit: int = Query(100, ge=1, le=1000, description="返回条数 (1-1000)"),
    offset: int = Query(0, ge=0, description="偏移量（用于分页）"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    获取 Worker 日志（基于文件系统 - 高性能方案）

    直接从日志文件读取，支持分页查询，无数据库压力 - 委托给 WorkerCoreService
    """
    try:
        result = await worker_core_service.async_get_worker_logs(worker_id, level, start_time, end_time, limit, offset)
        return schemas.ApiResponse(code=0, message="success", data=result)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"Worker {worker_id} 的日志文件不存在") from e


@router.delete(
    "/{worker_id}/monitoring/logs",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("清理Worker日志")
async def clear_worker_logs(
    worker_id: int,
    before_days: int | None = Query(None, description="清理多少天前的日志，不指定则清理所有"),
    confirm: bool = Query(False, description="确认清空操作（安全措施）"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    清理 Worker 日志文件

    安全措施：需要确认参数，记录操作审计日志 - 委托给 WorkerCoreService
    """
    try:
        result = await worker_core_service.async_clear_worker_logs(worker_id, before_days, confirm)
        logger.info(
            f"用户 {current_user.get('username')} 清理了 Worker {worker_id} 的日志文件, "
            f"删除 {result.get('deleted_count', 0)} 个文件"
        )
        return schemas.ApiResponse(
            code=0,
            message=f"成功清理 {result.get('deleted_count', 0)} 个日志文件",
            data=result,
        )
    except ValueError as e:
        return schemas.ApiResponse(code=400, message=str(e), data=None)


@router.get(
    "/{worker_id}/reconciliation/summary",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取最近对账摘要")
async def get_reconcile_summary(
    worker_id: int,
    limit: int = Query(5, ge=1, le=50, description="返回条数 (1-50)"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    获取最近对账摘要（新→旧）

    数据来源为 worker_logs 中 source=reconciliation 的记录（resume 对账报告
    导入 + 运行期周期对账），供前端"最近对账"卡片与告警消费。
    """
    # 函数内 import：reconciliation 依赖 axon_quant 重绑定，与 worker 包延迟
    # 加载口径一致，避免拉长路由模块导入链
    from worker.reconciliation import recent_reconcile_summaries

    return schemas.ApiResponse(
        code=0,
        message="success",
        data=recent_reconcile_summaries(worker_id, limit, db=db),
    )


@router.get(
    "/{worker_id}/monitoring/logs/stream",
    dependencies=[Depends(check_worker_permission)],
)
async def log_stream_sse(
    worker_id: int,
    request: Request,
    token: str | None = Query(
        None,
        description="JWT token for SSE authentication (EventSource cannot send headers)",
    ),
):
    """
    SSE 实时日志流 (推荐方案)

    通过 Server-Sent Events 实时推送 Worker 日志。

    特殊路由：保留较多代码因为涉及 EventSourceResponse 和流式生成器
    但日志读取逻辑委托给 core_service 的 _get_log_file_reader 方法
    """
    import json as json_module

    from fastapi.responses import EventSourceResponse
    from fastapi.sse import format_sse_event

    # EventSource 无法发送 Authorization 头，token 走 query 参数，由统一认证入口校验
    await authenticate_request(request, token=token)

    reader = worker_core_service._get_log_file_reader(str(worker_id))

    async def event_generator():
        logger.info(f"Worker {worker_id} SSE 日志流: 开始生成事件流")
        try:
            history_logs = reader.tail_logs(str(worker_id), lines=100)
            logger.info(f"SSE 日志流: tail_logs 返回 {len(history_logs)} 条历史日志")
            for idx, log_entry in enumerate(history_logs):
                if await request.is_disconnected():
                    logger.info(f"SSE 日志流: 客户端已断开 (history #{idx})")
                    break
                yield format_sse_event(
                    data_str=json_module.dumps(log_entry, ensure_ascii=False),
                    event="history",
                    id=f"history-{idx}",
                )

            if await request.is_disconnected():
                return

            logger.info("SSE 日志流: 发送 history_complete 信号")
            yield format_sse_event(event="history_complete", data_str='{"status": "complete"}')

            event_id = 1000
            logger.info("SSE 日志流: 开始监控实时日志 (poll_interval=0.2s)")
            async for new_log in reader.watch_logs(
                worker_id=str(worker_id),
                poll_interval=0.2,
                idle_heartbeat_s=20.0,
            ):
                if await request.is_disconnected():
                    logger.info(f"SSE 日志流: 客户端已断开 (log #{event_id})")
                    break

                # 空窗心跳哨兵：worker 停止打日志时仍周期性下发事件，前端据此
                # 区分「流活着但没日志」与「流已死」，也能刷新中间层空闲超时。
                # 前端未监听 heartbeat 具名事件时自动忽略，无兼容影响。
                if new_log is None:
                    yield format_sse_event(event="heartbeat", data_str='{"status": "alive"}')
                    continue

                event_id += 1
                yield format_sse_event(
                    data_str=json_module.dumps(new_log, ensure_ascii=False),
                    event="log",
                    id=str(event_id),
                )
        except Exception as e:
            import traceback

            error_msg = str(e).lower()
            if any(keyword in error_msg for keyword in ["close", "disconnect", "cancelled"]):
                logger.info(f"Worker {worker_id} SSE 日志流: 客户端断开连接")
            else:
                logger.error(f"SSE 日志流异常: {e}\n{traceback.format_exc()}")
            yield format_sse_event(event="error", data_str=json_module.dumps({"error": str(e)}))

    return EventSourceResponse(event_generator())


@router.websocket(
    "/{worker_id}/monitoring/logs/stream/ws",
    dependencies=[Depends(check_worker_permission)],
)
async def log_stream(websocket: WebSocket, worker_id: int):
    """
    WebSocket实时日志流 (降级方案)

    仅用于不支持 SSE 的旧浏览器或特殊场景。
    新代码推荐使用 SSE 端点：GET /api/workers/{worker_id}/monitoring/logs/stream
    """
    from . import service

    await websocket.accept()
    try:
        await service.stream_logs(websocket, worker_id)
    except Exception as e:
        await websocket.close(code=1011, reason=str(e))


@router.get(
    "/{worker_id}/monitoring/trades",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker交易记录")
async def get_worker_trades(
    worker_id: int,
    instrument_id: str | None = Query(None, description="统一标的 ID 筛选"),
    side: str | None = Query(None, description="方向（canonical，大小写不敏感）: buy/sell"),
    order_type: str | None = Query(None, description="订单类型: market/limit/stop"),
    pnl_status: str | None = Query(
        None, description="盈亏状态: profit/loss/flat/closed(已平仓=realized_pnl非空)/open(持仓中=realized_pnl为空)"
    ),
    start_time: datetime | None = Query(None, description="开始时间"),
    end_time: datetime | None = Query(None, description="结束时间"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    # 新增两个过滤参数（追加在原参数列表尾部，与 orders 端点口径一致，trades 表列相同）
    position_side: str | None = Query(None, description="持仓方向过滤（canonical，大小写不敏感）: long/short/both"),
    reduce_only: bool | None = Query(None, description="只减仓过滤: true/false"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取Worker交易记录 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_get_worker_trades(
        worker_id,
        instrument_id,
        _side_filter(side),
        order_type,
        pnl_status,
        start_time,
        end_time,
        page,
        page_size,
        position_side=_position_side_filter(position_side),
        reduce_only=reduce_only,
    )
    return schemas.ApiResponse(code=0, message="success", data=result)


@router.get(
    "/{worker_id}/monitoring/trades/grouped",
    response_model=schemas.ApiResponse,
    summary="获取Worker成交分组（round-trip）",
    description="按引擎配对（round_trip_id）聚合的成交列表，响应契约与回测结果详情页一致；无配对行自成一组并标记 unpaired。",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker成交分组")
async def get_worker_trades_grouped(
    worker_id: int,
    instrument_id: str | None = Query(None, description="统一标的 ID 筛选"),
    direction: str | None = Query(None, description="持仓方向: long/short（unpaired 组无方向，会被排除）"),
    start_time: datetime | None = Query(None, description="开始时间"),
    end_time: datetime | None = Query(None, description="结束时间（只给日期时自动补到当日末）"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(10, ge=1, le=100, description="每页组数"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """按 round-trip 分组获取成交 - 委托给 WorkerCoreService"""
    result = await worker_core_service.async_get_worker_trades_grouped(
        worker_id,
        instrument_id,
        direction,
        start_time,
        end_time,
        page,
        page_size,
    )
    return schemas.ApiResponse(code=0, message="success", data=result)


# ==================== 策略代理模块 ====================


@router.get(
    "/{worker_id}/strategy/parameters",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取策略参数")
async def get_strategy_parameters(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取策略参数 - 策略库 schema 为主干 + worker 级覆盖值合并（见 crud.get_worker_strategy_parameters）。

    参数事实源 = config.strategy_params（2026-11-28 起），旧 worker_parameters 快照表只读 fallback。
    """
    from . import crud

    params = crud.get_worker_strategy_parameters(db, worker_id)
    return schemas.ApiResponse(code=0, message="success", data=params)


@router.put(
    "/{worker_id}/strategy/parameters",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("更新策略参数")
async def update_strategy_parameters(
    worker_id: int,
    request: schemas.StrategyParameterUpdate,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """
    更新策略参数

    写入 config.strategy_params（2026-11-28 起），旧 worker_parameters 快照表只读 fallback。
    """
    from . import crud

    crud.update_worker_parameters(db, worker_id, request.parameters)
    return schemas.ApiResponse(code=0, message="参数更新成功")


@router.get(
    "/{worker_id}/strategy/param-overrides",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取策略参数覆盖")
async def get_strategy_param_overrides(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取按完整 instrument_id 的策略参数覆盖。"""
    from . import crud

    return schemas.ApiResponse(code=0, message="success", data=crud.get_worker_param_overrides(db, worker_id))


@router.put(
    "/{worker_id}/strategy/param-overrides",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("更新策略参数覆盖")
async def update_strategy_param_overrides(
    worker_id: int,
    request: schemas.WorkerParamOverridesUpdate,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """更新按标的策略参数覆盖（整体替换；键服务端规范化，spec 2026-11-28 §3.3）"""
    from . import crud

    crud.update_worker_param_overrides(db, worker_id, request.overrides)
    return schemas.ApiResponse(code=0, message="参数覆盖更新成功")


# ==================== 人工风控管控 ====================


@router.get(
    "/{worker_id}/risk-control",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("查询人工风控配置")
async def get_worker_risk_control(
    worker_id: int,
    current_user: dict = Depends(get_current_user),
):
    """查询 Worker 人工风控配置 - 未配置时 data 为 null（前端回落继承策略参数展示）"""
    data = await worker_core_service.async_get_risk_control(worker_id)
    return schemas.ApiResponse(code=0, message="success", data=data)


@router.get(
    "/{worker_id}/risk-status",
    response_model=schemas.ApiResponse,
    summary="查询 Worker 风控运行时状态快照",
    description="返回风控装配三态（人工管控/策略参数直通/未配置）、当日盈亏与亏损额度消耗、推导熔断态。"
    "当日盈亏与 B3 风控回灌共用同一聚合口径；熔断态为推导值（tripped_source=derived），"
    "引擎侧精确快照（含冷却恢复）由后续引擎迭代提供。",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("查询风控状态快照")
async def get_worker_risk_status(
    worker_id: int,
    current_user: dict = Depends(get_current_user),
):
    """与 get_worker_risk_control 同形：鉴权 + core_service 查询 + ApiResponse 包装"""
    data = await worker_core_service.async_get_risk_status(worker_id)
    return schemas.ApiResponse(code=0, message="success", data=data)


@router.put(
    "/{worker_id}/risk-control",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("保存人工风控配置")
async def update_worker_risk_control(
    worker_id: int,
    payload: schemas.RiskControlUpsert,
    current_user: dict = Depends(get_current_user),
):
    """保存人工风控配置 - upsert 全 8 字段（未填显式 None），并实时推送运行中 driver（applied=hot|on_start）"""
    data = await worker_core_service.async_upsert_risk_control(worker_id, payload)
    return schemas.ApiResponse(code=0, message="风控配置已保存", data=data)


@router.delete(
    "/{worker_id}/risk-control",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(require_permission(Permission.WORKER_WRITE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("取消人工风控管控")
async def delete_worker_risk_control(
    worker_id: int,
    current_user: dict = Depends(get_current_user),
):
    """取消人工风控管控 - 删除管控行并实时推送，语义回落策略参数 risk 直通；删除幂等"""
    data = await worker_core_service.async_delete_risk_control(worker_id)
    return schemas.ApiResponse(code=0, message="人工风控管控已取消", data=data)


@router.get(
    "/{worker_id}/strategy/positions",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker持仓信息")
async def get_positions(
    worker_id: int,
    status: str | None = Query("OPEN", description="持仓状态: OPEN/CLOSED"),
    instrument_id: str | None = Query(None, description="统一标的 ID 筛选"),
    side: str | None = Query(None, description="持仓方向（canonical，大小写不敏感）: long/short/both；deprecated 别名"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """获取Worker持仓。

    worker_positions 表常态写入口：paper 由 PaperTradeSync._sync_positions 每泵
    轮对账落库（P1-10）；live/testnet 由 LiveTradeSync.sync_positions 每 10s 以
    交易所 fetch_positions 对账落库。表空且查询 OPEN 时仅 paper 走成交明细
    未配对 fill 推导兜底（crud.derive_positions_from_trades），与「交易」tab
    的「持仓中」行同口径。

    live/testnet 不走推导兜底：未配对 fill 净额跨重启/round-trip 聚合出幻影
    持仓（交易所实际已平仓），宁可显示空也不显示幻影。
    """
    positions = crud.get_worker_positions_filtered(db, worker_id, status, instrument_id, _position_side_filter(side))
    if positions or status != "OPEN":
        return schemas.ApiResponse(code=0, message="success", data=positions)

    worker_rec = crud.get_worker(db, worker_id)
    trading_mode = (worker_rec.get_trading_config_dict() or {}).get("trading_mode", "paper") if worker_rec else "paper"
    if trading_mode != "paper":
        return schemas.ApiResponse(code=0, message="success", data=[])

    # 兜底推导行同样应用 instrument_id/side 过滤（垃圾值由 helper 已拦截）
    derived = crud.derive_positions_from_trades(db, worker_id)
    if instrument_id:
        derived = [d for d in derived if d["instrument_id"] == instrument_id]
    if side:
        derived = [d for d in derived if d["position_side"] == normalize_position_side(side)]
    return schemas.ApiResponse(code=0, message="success", data=derived)


@router.get(
    "/{worker_id}/strategy/orders",
    response_model=schemas.ApiResponse,
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker订单信息")
async def get_orders(
    worker_id: int,
    status: str | None = Query(None, description="订单状态筛选: OPEN/FILLED/CANCELED 等"),
    instrument_id: str | None = Query(None, description="统一标的 ID"),
    side: str | None = Query(None, description="方向（canonical，大小写不敏感）: buy/sell"),
    order_type: str | None = Query(None, description="订单类型"),
    start_time: datetime | None = Query(None, description="开始时间"),
    end_time: datetime | None = Query(None, description="结束时间"),
    page_size: int = Query(50, ge=1, le=100, description="每页数量"),
    page: int = Query(1, ge=1, description="页码"),
    # 新增两个过滤参数（追加在原参数列表尾部，顺序不影响既有 front-end 调用）
    position_side: str | None = Query(None, description="持仓方向过滤（canonical，大小写不敏感）: long/short/both"),
    reduce_only: bool | None = Query(None, description="只减仓过滤: true/false"),
    exclude_open: bool = Query(False, description="排除 OPEN（历史委托页签语义，total 即历史精确计数）"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    from . import crud

    skip = (page - 1) * page_size
    orders, total = crud.get_worker_orders_paginated(
        db,
        worker_id,
        status=status,
        instrument_id=instrument_id,
        side=_side_filter(side),
        order_type=order_type,
        start_time=start_time,
        end_time=end_time,
        skip=skip,
        limit=page_size,
        position_side=_position_side_filter(position_side),
        reduce_only=reduce_only,
        exclude_open=exclude_open,
    )
    return schemas.ApiResponse(
        code=0,
        message="success",
        data={
            "items": [o.to_dict() for o in orders],
            "total": total,
            "page": page,
            "page_size": page_size,
        },
    )


# ========== 兼容性函数（供 main.py 和 core/lifespan.py 使用）==========


async def shutdown_worker_manager():
    """
    关闭 WorkerManager（兼容性接口）

    直接委托给 worker_system.shutdown()，由它统一处理：
    - 状态记录 + 线程诊断 + 线程池关闭
    - 不调用 node.stop()（因为 kernel 事件循环可能卡死）
    - daemon 线程由 OS 在进程退出时回收
    """
    try:
        logger.info("[routes] 正在关闭 WorkerManager...")
        logger.info("[routes] TradingSystem 未初始化，跳过关闭")
    except Exception as e:
        logger.error(f"[routes] 关闭 WorkerManager 失败: {e}")


# ==================== 实时日志模块 ====================


@router.get("/{worker_id}/logs/recent", response_model=schemas.ApiResponse)
@handle_worker_exceptions("获取Worker最近日志")
async def get_worker_recent_logs(
    worker_id: str,
    limit: int = Query(default=100, ge=1, le=1000, description="最大返回条数"),
    level: str | None = Query(
        default=None,
        pattern=r"^(DEBUG|INFO|WARNING|ERROR)$",
        description="日志级别过滤",
    ),
    keyword: str | None = Query(default=None, description="关键词搜索（不区分大小写）"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    # P0-1 归属校验：path 参数是字符串（历史契约），不走 check_worker_permission
    # 依赖（其声明 int 类型会对 "001" 这类旧写法抛 422），在函数内转换校验
    role = current_user.get("role")
    if role and role not in _OWNER_FILTER_EXEMPT_ROLES:
        try:
            numeric_id = int(worker_id)
        except ValueError:
            numeric_id = -1
        worker_rec = crud.get_worker(db, numeric_id)
        if worker_rec is None:
            raise WorkerNotFoundException(worker_id)
        try:
            owner_id = int(current_user.get("user_id"))
        except (TypeError, ValueError):
            owner_id = -1
        if worker_rec.owner_id != owner_id:
            raise HTTPException(status_code=403, detail="无权访问该 Worker")

    """
    获取 Worker 最近日志（从内存缓冲区实时查询）

    适用场景：
    - 实时查看 Worker 运行状态
    - 快速定位错误日志
    - 开发调试
    - 监控告警

    示例请求:
        GET /api/workers/001/logs/recent?limit=50&level=ERROR&keyword=timeout
    """
    from .log_utils import get_global_buffer

    buffer = get_global_buffer()
    logs = buffer.get_recent(
        limit=limit,
        level=level,
        worker_id=worker_id,
        keyword=keyword,
    )

    return schemas.ApiResponse(
        code=0,
        message=f"获取成功，共 {len(logs)} 条日志",
        data={
            "worker_id": worker_id,
            "count": len(logs),
            "logs": logs,
            "query_time": datetime.now().isoformat(),
        },
    )


@router.get("/logs/stats", response_model=schemas.ApiResponse)
@handle_worker_exceptions("获取日志统计信息")
async def get_global_log_stats():
    """
    获取全局日志统计信息

    返回：
    - 缓冲区使用率
    - 各级别日志分布
    - 总追加/淘汰数量
    """
    from .log_utils import get_global_buffer

    buffer = get_global_buffer()
    stats = buffer.get_stats()

    return schemas.ApiResponse(code=0, message="获取统计信息成功", data=stats)


@router.get("/logs/search", response_model=schemas.ApiResponse)
@handle_worker_exceptions("搜索日志")
async def search_logs(
    query: str = Query(..., description="搜索关键词", min_length=1),
    limit: int = Query(default=100, ge=1, le=500, description="最大返回条数"),
):
    """
    全文搜索日志

    在所有日志消息、logger名称、Worker ID 中搜索匹配的条目
    """
    from .log_utils import get_global_buffer

    buffer = get_global_buffer()
    results = buffer.search(query=query, limit=limit)

    return schemas.ApiResponse(
        code=0,
        message=f"搜索完成，找到 {len(results)} 条匹配",
        data={
            "query": query,
            "count": len(results),
            "results": results,
        },
    )


# ==================== 统计相关路由 ====================

# 时间窗口 → 天数 / start_time 映射，用于 stats 端点统一处理
WINDOW_TO_TIMEDELTA = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "all": None,
}


def _resolve_window(window: str) -> datetime | None:
    """根据窗口字符串计算 start_time，all 时返回 None（不限制）"""
    delta = WINDOW_TO_TIMEDELTA.get(window)
    if delta is None:
        return None
    return datetime.now() - delta


@router.get(
    "/{worker_id}/stats/trading-summary",
    summary="获取交易汇总统计",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取交易汇总统计")
async def get_trading_summary(
    worker_id: int,
    window: str = Query(
        "30d",
        pattern="^(24h|7d|30d|90d|all)$",
        description="时间窗口: 24h/7d/30d/90d/all",
    ),
    db: Session = Depends(get_db_session),
    _current_user: dict = Depends(get_current_user),
):
    worker = crud.get_worker(db, worker_id)
    if not worker:
        raise WorkerNotFoundException(worker_id)

    from .stats_service import TradingStatsService

    stats_service = TradingStatsService(db)
    result = stats_service.get_trading_summary(worker_id, window=window)
    return schemas.ApiResponse(data=result)


@router.get(
    "/{worker_id}/stats/overview",
    summary="获取Worker总览（合并绩效+统计+图表）",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取Worker总览")
async def get_overview(
    worker_id: int,
    window: str = Query(
        "30d",
        pattern="^(24h|7d|30d|90d|all)$",
        description="时间窗口: 24h/7d/30d/90d/all",
    ),
    db: Session = Depends(get_db_session),
    _current_user: dict = Depends(get_current_user),
):
    worker = crud.get_worker(db, worker_id)
    if not worker:
        raise WorkerNotFoundException(worker_id)

    from .stats_service import TradingStatsService

    stats_service = TradingStatsService(db)
    result = stats_service.get_overview(worker_id, window=window)
    return schemas.ApiResponse(data=result)


@router.get(
    "/{worker_id}/stats/position-summary",
    summary="获取持仓汇总统计",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取持仓汇总统计")
async def get_position_summary(
    worker_id: int,
    db: Session = Depends(get_db_session),
    _current_user: dict = Depends(get_current_user),
):
    worker = crud.get_worker(db, worker_id)
    if not worker:
        raise WorkerNotFoundException(worker_id)

    from .stats_service import TradingStatsService

    stats_service = TradingStatsService(db)
    result = stats_service.get_position_summary(worker_id)
    return schemas.ApiResponse(data=result)


@router.get(
    "/{worker_id}/stats/pnl-distribution",
    summary="获取盈亏分布",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取盈亏分布")
async def get_pnl_distribution(
    worker_id: int,
    db: Session = Depends(get_db_session),
    _current_user: dict = Depends(get_current_user),
):
    worker = crud.get_worker(db, worker_id)
    if not worker:
        raise WorkerNotFoundException(worker_id)

    from .stats_service import TradingStatsService

    stats_service = TradingStatsService(db)
    result = stats_service.get_pnl_distribution(worker_id)
    return schemas.ApiResponse(data=result)


@router.get(
    "/{worker_id}/stats/trade-history-chart",
    summary="获取交易历史图表数据",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取交易历史图表数据")
async def get_trade_history_chart(
    worker_id: int,
    days: int = Query(30, ge=1, le=365, description="查询天数"),
    db: Session = Depends(get_db_session),
    _current_user: dict = Depends(get_current_user),
):
    worker = crud.get_worker(db, worker_id)
    if not worker:
        raise WorkerNotFoundException(worker_id)

    from .stats_service import TradingStatsService

    stats_service = TradingStatsService(db)
    result = stats_service.get_trade_history_chart(worker_id, days)
    return schemas.ApiResponse(data=result)


@router.get(
    "/{worker_id}/stats/trading-summary-filtered",
    summary="获取带时间过滤的交易汇总",
    dependencies=[Depends(check_worker_permission)],
)
@handle_worker_exceptions("获取带时间过滤的交易汇总")
async def get_trading_summary_filtered(
    worker_id: int,
    start_time: datetime | None = Query(None, description="开始时间"),
    end_time: datetime | None = Query(None, description="结束时间"),
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    from . import crud
    from .models import Worker

    worker = db.query(Worker).filter(Worker.id == worker_id).first()
    if not worker:
        raise WorkerNotFoundException(worker_id)
    result = crud.get_trading_summary_optimized(db, worker_id, start_time, end_time)
    return schemas.ApiResponse(code=0, message="success", data=result)


# ==================== 生命周期端点 ====================


# 注意：lifecycle/start 与 lifecycle/stop 已在本文件上方（start_worker /
# stop_worker，走 WorkerCoreService 真实启停语义）注册，此处不得重复注册，
# 否则 FastAPI 先注册优先会把这里的假停止路由顶掉真实路由（B4 修复）。
@router.post(
    "/{worker_id}/lifecycle/optimize",
    summary="手动触发一次优化",
    dependencies=[Depends(require_permission(Permission.WORKER_OPERATE)), Depends(check_worker_permission)],
)
@handle_worker_exceptions("触发优化")
async def trigger_optimize(
    worker_id: int,
    db: Session = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
):
    """手动触发一次策略优化（不启动循环）"""
    from .models import Worker

    worker = db.query(Worker).filter(Worker.id == worker_id).first()
    if not worker:
        raise WorkerNotFoundException(worker_id)

    strategy_type = worker.strategy_type or "rule"

    from worker.lifecycle import WorkerLifecycle, WorkerLifecycleConfig

    instrument_ids = worker.get_instrument_ids()
    if not instrument_ids:
        raise HTTPException(status_code=409, detail="自选组 worker 需先展开为具体合约后才能优化")
    trading_config = worker.get_trading_config_dict()
    instrument_class = str(trading_config.get("instrument_class") or "spot")
    candle_type = "future" if instrument_class == "swap" else "spot"
    config = WorkerLifecycleConfig(
        worker_id=worker_id,
        strategy_type=strategy_type,
        instrument_id=instrument_ids[0],
        interval=str(trading_config.get("interval") or "1h"),
        candle_type=candle_type,
    )

    # 同步执行一次优化
    if strategy_type == "rl":
        config.retrain_timesteps = 5000
    else:
        config.hpo_trials = 10

    lifecycle = WorkerLifecycle(config)
    lifecycle._iteration()

    return schemas.ApiResponse(
        code=0,
        message=f"优化完成 (type={strategy_type})",
        data={"worker_id": worker_id, "strategy_type": strategy_type},
    )
