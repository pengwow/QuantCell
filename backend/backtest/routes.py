"""
回测模块API路由

提供回测相关的RESTful API端点。

路由前缀: /api/backtest
标签: backtest

包含端点:
    - GET /list: 获取回测列表
    - POST /run: 执行回测
    - POST /stop: 终止回测
    - GET /{backtest_id}: 获取回测详情
    - GET /{backtest_id}/replay: 获取回测回放数据
    - GET /{backtest_id}/instruments: 获取回测完整标的 ID 列表
    - POST /analyze: 分析回测结果
    - DELETE /delete/{backtest_id}: 删除回测结果
    - POST /check-data: 检查数据完整性
    - POST /download-data: 下载缺失数据

作者: QuantCell Team
版本: 1.0.0
日期: 2026-02-12
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from backtest.models import BacktestTask
from collector.db.models import DataPool, DataPoolBusiness
from common.notifications.task_notices import (
    TASK_STATUS_FAILED,
    TASK_STATUS_INTERRUPTED,
    TASK_STATUS_SUCCEEDED,
    notify_task_event,
)
from instrument_ids import InstrumentId, crypto_instrument_id
from jobs.backtest_manager import backtest_job_manager
from jobs.pool import JobPoolFullError, pool_enabled
from market.cn_a.share import cn_a_share_instrument_id, cn_a_share_spec
from strategy.decision_recording import default_replay_dir, load_record_by_seq
from strategy.llm_replay import resolve_replay_path
from strategy.schemas import StrategyUploadRequest
from utils.auth import get_current_user
from utils.db_session import get_db_session
from utils.logger import LogType, get_logger
from utils.rbac import is_guest_user

from .async_runner import run_backtest_task
from .data_provider import BacktestDataProvider
from .progress_tracker import StageStatus, get_progress_tracker
from .report_service import render_backtest_report, report_filename
from .schemas import (
    ApiResponse,
    BacktestAnalyzeRequest,
    BacktestProgressResponse,
    BacktestRunRequest,
    BacktestStopRequest,
    DataDownloadResponse,
    DataIntegrityCheckRequest,
    DataIntegrityCheckResponse,
    StrategyConfigRequest,
)
from .service import BacktestService

# 获取模块日志器（import 全部完成后定义）
logger = get_logger(__name__, LogType.APPLICATION)

# 创建回测服务实例
backtest_service = BacktestService()


def notify_backtest_result(task_id: str, result: dict, *, name: str) -> None:
    """回测结果 → 终态通知唯一出口

    status∈{success,completed} 发成功；stopped 是用户主动终止不发；
    其余一律按失败发（未知状态也报，避免静默丢通知）。
    """
    status = result.get("status")
    if status == "stopped":
        return
    if status in ("success", "completed"):
        notify_task_event("backtest", task_id, TASK_STATUS_SUCCEEDED, name=name or None)
    else:
        notify_task_event(
            "backtest",
            task_id,
            TASK_STATUS_FAILED,
            name=name or None,
            error=str(result.get("message") or "回测失败"),
        )


def attach_list_extra_fields(rows: list[dict]) -> None:
    """列表行补 pool_name / elapsed_seconds（页内一次批量查，不逐行 N+1）。

    - pool_name：用本页出现的 pool_id 一次 IN 查 data_pools；池已删/非自选组任务 → None
    - elapsed_seconds：backtest_tasks 按本页 id 一次查 started_at/completed_at，
      两者齐全才算真实差值；running/旧任务缺任一 → None（不写 0 冒充）

    查询失败只降级为 None（列表照常返回），不把整页打成 500。
    """
    if not rows:
        return

    pool_ids = {row.get("pool_id") for row in rows if isinstance(row.get("pool_id"), int)}
    pool_names: dict[int, str] = {}
    if pool_ids:
        try:
            with get_db_session() as db:
                for pool_id, name in db.query(DataPool.id, DataPool.name).filter(DataPool.id.in_(pool_ids)).all():
                    pool_names[pool_id] = name
        except Exception as e:
            logger.warning(f"批量查询自选组名称失败: {e}")

    task_ids = [str(row.get("id")) for row in rows if row.get("id") is not None]
    elapsed: dict[str, int] = {}
    if task_ids:
        try:
            with get_db_session() as db:
                for task_id, started_at, completed_at in (
                    db.query(BacktestTask.id, BacktestTask.started_at, BacktestTask.completed_at)
                    .filter(BacktestTask.id.in_(task_ids))
                    .all()
                ):
                    if started_at is not None and completed_at is not None:
                        elapsed[str(task_id)] = int((completed_at - started_at).total_seconds())
        except Exception as e:
            logger.warning(f"批量查询回测耗时失败: {e}")

    for row in rows:
        row["pool_name"] = pool_names.get(row.get("pool_id"))
        row["elapsed_seconds"] = elapsed.get(str(row.get("id")))


def compensate_interrupted_tasks() -> int:
    """重启补偿：backtest_tasks 残留 pending/running 的行置 failed 并补发中断通知

    回测跑在后台线程，进程重启即全部中断；status 值域无 interrupted，落库置 failed。
    """
    try:
        with get_db_session() as db:
            rows = db.query(BacktestTask).filter(BacktestTask.status.in_(("pending", "running"))).all()
            stale = [(r.id, r.strategy_name) for r in rows]
            for row in rows:
                row.status = "failed"
                row.completed_at = datetime.now(UTC)
            db.commit()
    except Exception:
        logger.exception("[回测] 启动补偿扫描失败")
        return 0
    for task_id, strategy_name in stale:
        notify_task_event(
            "backtest",
            task_id,
            TASK_STATUS_INTERRUPTED,
            name=strategy_name or None,
            error="服务重启，回测被中断",
        )
    return len(stale)


def _resolve_pool_instrument_ids(pool_id: int, trading_mode: str) -> list[str]:
    """数据池成分 → 完整 ID；加密 venue 来自 CryptoSymbol，A 股按代码段映射。

    数据池目前没有 venue/合约类别字段。加密 raw 查不到唯一交易所或同一 raw
    跨交易所存在时，不能默认 BINANCE；A 股只接受沪深主板六位代码，完整 ID
    会再次校验 venue 与代码段一致。
    """
    from collector.db.models import CryptoSymbol
    from utils.db_session import get_db_session
    from vocab import normalize_symbol

    raw_symbols = DataPoolBusiness.resolve_symbols(pool_id)
    if raw_symbols is None:
        raise HTTPException(status_code=404, detail=f"自选组不存在: {pool_id}")
    if not raw_symbols:
        raise HTTPException(status_code=400, detail=f"自选组 {pool_id} 当前没有成分，无法发起回测")

    is_cn_a = trading_mode == "equity"
    instrument_class = "swap" if trading_mode == "futures" else "spot"
    resolved: list[str] = []
    with get_db_session() as db:
        for raw in raw_symbols:
            try:
                # 已经是完整 ID 的池成分直接保留；A 股随后统一做主板规格校验。
                instrument_id = str(InstrumentId(raw))
                if is_cn_a:
                    cn_a_share_spec(instrument_id)
                resolved.append(instrument_id)
                continue
            except ValueError as exc:
                if is_cn_a and "." in str(raw):
                    # 形如 600000.XSHG 但 venue/板块非法：保留具体拒因，
                    # 不能继续走加密 raw 查表并报出误导性的“无法确定 venue”。
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                if is_cn_a:
                    try:
                        instrument_id = str(cn_a_share_instrument_id(str(raw).strip()))
                    except ValueError as cn_exc:
                        raise HTTPException(status_code=400, detail=str(cn_exc)) from cn_exc
                    resolved.append(instrument_id)
                    continue
            normalized = normalize_symbol(raw)
            # 数据池可能保存 BTC_USDT/BTC-USDT，而采集表保存 BTCUSDT；
            # 在本次少量成分集合内按 normalize_symbol 对齐，不做交易所默认猜测。
            candidate_rows = db.query(CryptoSymbol.symbol, CryptoSymbol.exchange, CryptoSymbol.type).all()
            rows = [
                (exchange, market_type)
                for stored_symbol, exchange, market_type in candidate_rows
                if normalize_symbol(stored_symbol) == normalized
            ]
            venues = {str(exchange).upper() for exchange, _market_type in rows if exchange}
            if len(venues) != 1:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"自选组成分 {raw} 无法确定唯一 venue（候选: {sorted(venues)}）；"
                        "请在 instrument_ids 中显式提供 SYMBOL.VENUE"
                    ),
                )
            resolved.append(str(crypto_instrument_id(normalized, next(iter(venues)), instrument_class)))
    return resolved


# 创建API路由实例
router = APIRouter(
    prefix="/api/v1/backtest",
    tags=["backtest"],
    responses={
        200: {"description": "成功响应", "model": ApiResponse},
        500: {"description": "内部服务器错误"},
    },
)


@router.get(
    "/list",
    response_model=ApiResponse,
    summary="获取回测列表",
    description="获取回测任务列表，支持服务端分页、状态/关键字/策略/类型筛选与排序",
    responses={
        200: {"description": "获取回测列表成功"},
        500: {"description": "获取回测列表失败"},
    },
)
def get_backtest_list(
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    status: str | None = Query(
        None, description="状态过滤：completed/running/failed/pending，'running' 同时匹配 in_progress"
    ),
    keyword: str | None = Query(None, description="关键字，模糊匹配策略名称或任务ID"),
    strategy: str | None = Query(None, description="精确匹配策略名称"),
    source: str | None = Query(None, description="来源过滤：'rl' 匹配 rl_model:/rl_ensemble: 前缀策略，其他值忽略"),
    kind: str | None = Query(
        None,
        pattern=r"^(rule|rl|llm)$",
        description="策略类型过滤：rule/rl/llm（按策略文件 AST 判定，与列表「类型」列同源）",
    ),
    sort_by: str = Query("created_at", description="排序字段：created_at/total_return/max_drawdown/strategy_name"),
    sort_order: str = Query("desc", description="排序方向：asc/desc"),
    start_time: str | None = Query(
        None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="创建日期过滤起（含），YYYY-MM-DD"
    ),
    end_time: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="创建日期过滤止（含），YYYY-MM-DD"),
) -> ApiResponse:
    """
    获取回测结果列表

    历史教训：该接口曾用 Pydantic body 模型收参（BacktestListRequest），而 FastAPI 的
    GET 请求不解析 body，参数恒为 None，导致前端本地假分页。必须用显式 Query 参数。

    Args:
        page: 页码（从 1 开始）
        page_size: 每页数量
        status: 状态过滤，'all' 视为不过滤
        keyword: 模糊匹配策略名称/任务ID
        strategy: 精确匹配策略名称
        kind: 策略类型过滤（rule/rl/llm，按策略文件 AST 判定，与列表「类型」列同源）
        sort_by: 排序字段
        sort_order: 排序方向

    Returns:
        ApiResponse: data 含 backtests / total / page / page_size
    """
    try:
        logger.info(
            f"获取回测结果列表请求 page={page} page_size={page_size} "
            f"status={status} keyword={keyword} strategy={strategy} source={source} "
            f"kind={kind} sort_by={sort_by} sort_order={sort_order}"
        )

        backtests, total = backtest_service.get_result_list(
            limit=page_size,
            offset=(page - 1) * page_size,
            status_filter=status if status and status != "all" else None,
            keyword=keyword,
            strategy=strategy,
            source=source,
            sort_by=sort_by,
            sort_order=sort_order,
            start_time=start_time,
            end_time=end_time,
            kind=kind,
        )

        # 列表行补自选组名 / 真实耗时（页内批量查；缺值留 None，不改筛选排序分页语义）
        attach_list_extra_fields(backtests)

        logger.info(f"成功获取回测结果列表，共 {total} 条，返回 {len(backtests)} 条")

        return ApiResponse(
            code=0,
            message="获取回测结果列表成功",
            data={"backtests": backtests, "total": total, "page": page, "page_size": page_size},
        )
    except Exception as e:
        logger.error(f"获取回测结果列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/strategies",
    response_model=ApiResponse,
    summary="获取策略类型列表",
    description="获取所有支持的策略类型列表",
)
def get_strategy_list() -> ApiResponse:
    """
    获取所有支持的策略类型列表

    Returns:
        ApiResponse: API响应，包含策略类型列表
    """
    try:
        logger.info("获取策略类型列表请求")

        # 直接返回空列表，保持原有接口，但实际不再使用
        strategies = []

        logger.info("成功获取策略类型列表")

        return ApiResponse(code=0, message="获取策略类型列表成功", data={"strategies": strategies})
    except Exception as e:
        logger.error(f"获取策略类型列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/precheck-data",
    response_model=ApiResponse,
    summary="回测前数据预检",
    description="检查给定品种×周期的 Parquet 文件是否存在，返回缺失列表。只读文件系统，不加载数据。",
)
def precheck_data(
    instrument_ids: str | None = Query(None, description="完整 instrument_id 逗号分隔；数据层内部转 raw symbol"),
    raw_symbols: str | None = Query(None, description="采集/研究等 raw 行情代码逗号分隔；与 instrument_ids 二选一"),
    intervals: str = Query(..., description='K线周期，逗号分隔，如 "15m,1h"（canonical 参数名）'),
    timeframes: str | None = Query(None, deprecated=True, description="旧参数名，等价于 intervals；双接受过渡期后移除"),
    candle_type: str = "spot",
    start_date: str | None = Query(None, description="A 股预检请求开始日（ISO 日期/时间）"),
    end_date: str | None = Query(None, description="A 股预检请求结束日（ISO 日期/时间）"),
) -> ApiResponse:
    """回测前预检哪些品种缺少本地数据。

    Args:
        instrument_ids: 逗号分隔的完整标的 ID，如 "BTCUSDT.BINANCE,ETHUSDT.BINANCE"
        intervals: 逗号分隔的周期列表，如 "15m,1h"（旧名 timeframes 仍被接受）
        candle_type: 市场类型 spot/future

    Returns:
        ApiResponse: data 包含 all_available / missing / available
    """
    try:
        from instrument_ids import to_raw_symbol

        if candle_type == "stock":
            # A 股预检不能查加密 Parquet：即使存在同名 600000 文件，也不是
            # 本轮授权的数据集。传入日期时还必须核对下载区间是否覆盖本次请求，
            # 否则“曾下载过一小段”会被误报为 all_available=true。
            # 函数内 import：该分支仅 A 股预检进入；market 层依赖 pandas/akshare
            # 重依赖，避免路由模块加载时就拉起。
            from collector.db.models import MarketDataDataset
            from market.cn_a.data import ns_to_cn_date
            from market.cn_a.gate import (
                CnDataGateError,
                load_cn_trading_calendar,
                strict_cn_date,
            )

            if not instrument_ids:
                raise HTTPException(status_code=400, detail="A 股预检必须提供完整 instrument_ids")
            try:
                cn_ids = [str(InstrumentId(s.strip())) for s in instrument_ids.split(",") if s.strip()]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"instrument_ids 非法: {exc}") from exc
            required_days: list[str] | None = None
            if start_date or end_date:
                try:
                    if not start_date or not end_date:
                        raise CnDataGateError("A 股预检必须同时提供 start_date 和 end_date")
                    start_day = strict_cn_date(start_date, field="预检开始日", raw_symbol="A 股")
                    end_day = strict_cn_date(end_date, field="预检结束日", raw_symbol="A 股")
                    if start_day > end_day:
                        raise CnDataGateError(f"预检开始日 {start_day} 不能晚于结束日 {end_day}")
                except CnDataGateError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                from market.cn_a.akshare_provider import fetch_cn_trading_calendar

                calendar = load_cn_trading_calendar(fetch_cn_trading_calendar())
                if not calendar.covers(start_day, end_day):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"交易日历未覆盖请求区间 {start_day} ~ {end_day}"
                            f"（可用范围 {calendar.first} ~ {calendar.last}）"
                        ),
                    )
                required_days = calendar.trade_days_between(start_day, end_day)
                if not required_days:
                    raise HTTPException(
                        status_code=400,
                        detail=f"请求区间 {start_day} ~ {end_day} 内没有交易日",
                    )
            available: list[dict] = []
            missing: list[dict] = []
            with get_db_session() as db:
                for instrument_id in cn_ids:
                    spec = cn_a_share_spec(instrument_id)
                    datasets = (
                        db.query(MarketDataDataset)
                        .filter_by(
                            instrument_id=spec.instrument_id,
                            source="akshare_tx",
                            data_type="kline",
                            interval="1d",
                            adjust="raw",
                        )
                        .all()
                    )
                    dataset = datasets[0] if len(datasets) == 1 else None
                    item = {"symbol": spec.raw_symbol, "interval": "1d"}
                    # 零条或重复绑定都不算可用；重复绑定留给引擎门禁明确拒绝。
                    covered = dataset is not None
                    if covered and required_days is not None:
                        if dataset.start_ts is None or dataset.end_ts is None:
                            covered = False
                        else:
                            covered = (
                                ns_to_cn_date(dataset.start_ts) <= required_days[0]
                                and ns_to_cn_date(dataset.end_ts) >= required_days[-1]
                            )
                        if not covered:
                            item["requested_start"] = required_days[0]
                            item["requested_end"] = required_days[-1]
                    (available if covered else missing).append(item)
            return ApiResponse(
                code=0,
                message="A 股数据预检完成",
                data={
                    "all_available": not missing,
                    "missing": [{**item, "expected_path": "cn_a_daily_klines"} for item in missing],
                    "available": available,
                },
            )

        if bool(instrument_ids) == bool(raw_symbols):
            raise HTTPException(status_code=400, detail="instrument_ids 与 raw_symbols 必须且只能提供一个")
        if instrument_ids:
            try:
                id_list = [str(InstrumentId(s.strip())) for s in instrument_ids.split(",") if s.strip()]
                symbols_to_check = [to_raw_symbol(value) for value in id_list]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"instrument_ids 非法: {exc}") from exc
        else:
            # raw_symbols 仅用于因子/研究等尚未形成统一身份的行情预检，不做 venue 猜测。
            symbols_to_check = [s.strip() for s in (raw_symbols or "").split(",") if s.strip()]
        if len(set(symbols_to_check)) != len(symbols_to_check):
            raise HTTPException(status_code=400, detail="预检列表包含同 raw symbol 的重复标的")
        # 旧参数名 timeframes 仍接受（interval 优先），过渡期后移除
        effective_intervals = intervals or timeframes or ""
        timeframe_list = [t.strip() for t in effective_intervals.split(",") if t.strip()]

        if not symbols_to_check or not timeframe_list:
            return ApiResponse(
                code=0,
                message="参数为空，无需检查",
                data={"all_available": True, "missing": [], "available": []},
            )

        provider = BacktestDataProvider()
        result = provider.check_data_availability(
            symbols=symbols_to_check,
            timeframes=timeframe_list,
            candle_type=candle_type,
        )

        return ApiResponse(code=0, message="数据预检完成", data=result)
    except HTTPException:
        # 参数冲突/非法 ID 是客户端错误，不能被下面的兜底统一包装成 500。
        raise
    except Exception as e:
        logger.error(f"数据预检失败: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post(
    "/run",
    response_model=ApiResponse,
    summary="执行回测",
    description="根据策略配置和回测配置创建回测任务，异步执行并立即返回任务ID",
    responses={
        200: {"description": "回测任务创建成功"},
        500: {"description": "回测任务创建失败"},
    },
)
def run_backtest(request: BacktestRunRequest) -> ApiResponse:
    """
    创建回测任务并异步执行

    创建回测任务后立即返回任务ID，后端在后台线程中异步执行回测。
    前端可以通过 /api/backtest/progress/{task_id} 接口轮询获取进度。

    Args:
        request: 回测执行请求参数，包含策略配置和回测配置

    Returns:
        ApiResponse: API响应，包含任务ID和初始状态
    """
    import json
    import threading
    import uuid
    from datetime import datetime

    from backtest.models import BacktestTask
    from utils.db_session import get_db_session
    from utils.validation import parse_time_range, validate_time_range

    # LLM 策略回测必须能回放历史响应：缺录制文件直接 400 拒绝，
    # 不允许回测里真调 LLM 或静默降级成 heuristic（结果会不可复现）。
    # 必须放在下面的 try 之前，否则会被兜底的 except Exception 改写成 500。
    strategy_params = request.strategy_config.params or {}
    if (
        strategy_params.get("mode") == "llm"
        and resolve_replay_path(request.strategy_config.strategy_name, strategy_params) is None
    ):
        logger.warning(f"拒绝 LLM 策略回测：缺少 replay 记录 strategy={request.strategy_config.strategy_name}")
        raise HTTPException(
            status_code=400,
            detail="LLM 策略回测必须提供 replay 记录（策略参数 llm_replay_path），禁止静默降级为 heuristic",
        )

    # 自选组入参：pool_id 在此解析为当前成分（需查库，schema 层只验二选一）。
    # 必须放在 try 之前：404/空池是用户输入错误，不能被兜底 except 改写成 500。
    if request.backtest_config.pool_id is not None:
        resolved_instrument_ids = _resolve_pool_instrument_ids(
            request.backtest_config.pool_id,
            request.backtest_config.trading_mode,
        )
        # 组成分解析前无法校验 margin_specs 标的归属（schema 层跳过），在此补齐
        invalid = {m.instrument_id for m in request.backtest_config.margin_specs} - set(resolved_instrument_ids)
        if invalid:
            raise HTTPException(status_code=400, detail=f"margin_specs 中的 {sorted(invalid)} 不在自选组成分内")
        param_overrides = request.strategy_config.strategy_params_by_instrument or {}
        invalid_params = set(param_overrides) - set(resolved_instrument_ids)
        if invalid_params:
            raise HTTPException(
                status_code=400,
                detail=f"strategy_params_by_instrument 中的 {sorted(invalid_params)} 不在自选组成分内",
            )
        # pool_id 保留原值入库便于详情页溯源；请求模型不接受旧 symbols 别名。
        request.backtest_config.instrument_ids = resolved_instrument_ids
        if request.backtest_config.trading_mode == "equity":
            try:
                venues = {cn_a_share_spec(value).venue for value in resolved_instrument_ids}
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if len(venues) > 1:
                raise HTTPException(
                    status_code=400,
                    detail="A 股多标的首轮仅支持同 venue（全部 XSHG 或全部 XSHE）",
                )

    try:
        logger.info("=" * 80)
        logger.info("收到回测任务请求")
        logger.info(f"策略名称: {request.strategy_config.strategy_name}")
        logger.info(f"策略参数: {json.dumps(request.strategy_config.params, ensure_ascii=False)}")
        logger.info(f"回测引擎: {request.backtest_config.engine_type}")
        logger.info(f"回测标的: {request.backtest_config.instrument_ids}")
        logger.info(f"时间周期: {request.backtest_config.interval}")
        logger.info(f"初始资金: {request.backtest_config.initial_cash}")
        logger.info(f"时间范围: {request.backtest_config.start_time} 至 {request.backtest_config.end_time}")
        logger.info("=" * 80)

        # 处理时间范围格式（支持YYYYMMDD-YYYYMMDD格式）
        backtest_config_dict = request.backtest_config.model_dump()
        strategy_config_dict = request.strategy_config.model_dump()
        # 策略参数一并入库：任务结束后详情页需要还原「创建回测时用的策略参数」
        backtest_config_dict["strategy_params"] = strategy_config_dict.get("params", {})
        backtest_config_dict["strategy_params_by_instrument"] = (
            strategy_config_dict.get("strategy_params_by_instrument") or {}
        )

        # 检查并转换时间范围格式
        start_time = backtest_config_dict.get("start_time")
        backtest_config_dict.get("end_time")

        # 如果是YYYYMMDD-YYYYMMDD格式，解析并转换
        if start_time and "-" in start_time and len(start_time) == 17:
            try:
                if validate_time_range(start_time):
                    start_dt, end_dt = parse_time_range(start_time)
                    backtest_config_dict["start_time"] = start_dt.strftime("%Y-%m-%d 00:00:00")
                    backtest_config_dict["end_time"] = end_dt.strftime("%Y-%m-%d 23:59:59")
                    logger.info(
                        f"时间范围格式转换: {start_time} -> {backtest_config_dict['start_time']} 至 {backtest_config_dict['end_time']}"
                    )
            except Exception as e:
                logger.warning(f"时间范围格式转换失败，使用原值: {e}")

        # 生成任务ID
        task_id = str(uuid.uuid4())
        logger.info(f"生成任务ID: {task_id}")

        with get_db_session() as db:
            # 创建回测任务记录
            task = BacktestTask(
                id=task_id,
                strategy_name=request.strategy_config.strategy_name,
                backtest_config=json.dumps(backtest_config_dict, default=str, ensure_ascii=False),
                status="pending",
                started_at=datetime.now(UTC),
            )
            db.add(task)
            db.commit()

            logger.info(f"回测任务记录已保存到数据库: {task_id}")

            # 创建进度记录
            progress_tracker = get_progress_tracker()
            progress_tracker.create_progress(task_id)
            progress_tracker.update_progress(task_id, "overall", {"status": "running"})

            strategy_name = str(strategy_config_dict.get("strategy_name") or "")
            strategy_params = strategy_config_dict.get("params", {}) or {}

            if pool_enabled():
                # 进程池路径：API 进程先落任务文件（stop 端点与重启补偿都以该文件判定
                # 任务存在），之后的执行、进度落库、终态通知全部交给 BacktestJobManager
                backtest_service.create_task(
                    strategy_name=strategy_name,
                    strategy_params=strategy_params,
                    instrument_ids=backtest_config_dict.get("instrument_ids", []),
                    timeframes=[backtest_config_dict.get("interval", "1h")],
                    engine_type=backtest_config_dict.get("engine_type", "default"),
                    config=backtest_config_dict,
                    task_id=task_id,
                )
                try:
                    backtest_job_manager.submit(task_id, strategy_name, strategy_params, backtest_config_dict)
                except JobPoolFullError as exc:
                    backtest_job_manager.mark_rejected(task_id, strategy_name, f"回测作业池繁忙: {exc}")
                    raise HTTPException(status_code=503, detail="回测作业池繁忙，请稍后重试") from exc
                logger.info(f"回测任务 {task_id} 已投递进程池")
            else:
                # 线程路径（灰度开关关闭）：保持原有行为，执行主体为模块级函数
                def run_backtest_async():
                    try:
                        logger.info(f"[任务 {task_id}] 开始后台执行回测")
                        logger.info(f"[任务 {task_id}] 使用引擎: {backtest_config_dict.get('engine_type', 'default')}")

                        result = run_backtest_task(
                            task_id,
                            strategy_name,
                            strategy_params,
                            backtest_config_dict,
                            progress_tracker,
                        )

                        # 终态通知唯一出口：stopped 由挂钩内部静默
                        notify_backtest_result(task_id, result, name=strategy_name)

                        logger.info(f"[任务 {task_id}] 回测执行完成，状态: {result.get('status')}")
                        # 回测成功状态可能是 'success' 或 'completed'
                        if result.get("status") in ("success", "completed"):
                            logger.info(f"[任务 {task_id}] 回测成功完成: {result.get('message')}")
                            # 如果有失败的货币对，记录警告日志
                            failed_currencies = result.get("failed_currencies", [])
                            if failed_currencies:
                                logger.warning(f"[任务 {task_id}] 部分货币对回测失败: {failed_currencies}")
                        elif result.get("status") == "stopped":
                            # 用户主动终止：不是失败，收尾日志用 info
                            logger.info(f"[任务 {task_id}] 回测已被用户终止: {result.get('message')}")
                        else:
                            # 增强失败日志，显示更多详细信息
                            failed_currencies = result.get("failed_currencies", [])
                            successful_currencies = result.get("successful_currencies", [])
                            error_details = result.get("results", {}).get("errors", [])
                            logger.error(
                                f"[任务 {task_id}] 回测失败: {result.get('message')}, "
                                f"成功: {len(successful_currencies)}个, "
                                f"失败: {len(failed_currencies)}个, "
                                f"失败货币对: {failed_currencies}, "
                                f"错误详情: {error_details}"
                            )
                    except Exception as e:
                        logger.error(f"[任务 {task_id}] 回测执行发生异常: {e}")
                        logger.exception(e)
                        # 更新进度为失败状态
                        progress_tracker.fail_progress(task_id, f"回测执行失败: {e!s}", "execution")
                        notify_task_event(
                            "backtest",
                            task_id,
                            TASK_STATUS_FAILED,
                            name=strategy_name,
                            error=f"回测执行发生异常: {e}",
                        )

                # 启动后台线程
                thread = threading.Thread(target=run_backtest_async, daemon=True)
                thread.start()

                logger.info(f"回测任务 {task_id} 已在后台线程启动")

            # 立即返回任务ID
            return ApiResponse(
                code=0,
                message="回测任务已创建",
                data={
                    "task_id": task_id,
                    "status": "pending",
                    "message": "回测任务已创建并开始执行，请通过进度接口查询状态",
                },
            )

    except HTTPException:
        # 作业池满等已知错误已在上面给出明确状态码，不能被兜底 except 改写成 500
        raise
    except Exception as e:
        logger.error(f"创建回测任务失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/stop",
    response_model=ApiResponse,
    summary="终止回测",
    description=(
        "终止正在进行的回测任务。投递取消令牌后限时等待执行线程退出确认："
        "status=success 为终止成功；status=forced 为等待超时已强制标记终止"
        "（引擎将在品种边界自动退出）；两者均返回 code=0"
    ),
    responses={
        200: {"description": "回测终止成功"},
        404: {"description": "回测任务不存在"},
        500: {"description": "终止回测失败"},
    },
)
def stop_backtest(request: BacktestStopRequest) -> ApiResponse:
    """
    终止回测

    Args:
        request: 终止回测请求参数，包含任务ID

    Returns:
        ApiResponse: API响应，包含终止结果（data.status: success/forced/error）
    """
    try:
        logger.info(f"终止回测请求，任务ID: {request.task_id}")

        # 进程池作业（灰度开启）由管理器终结：写取消标志 + 限时等待，超时强杀；
        # 不是池作业（或开关关闭）走原有线程路径
        result = backtest_job_manager.stop(request.task_id) if pool_enabled() else None
        if result is None:
            result = backtest_service.stop_backtest(request.task_id)

        logger.info(f"回测终止完成，结果: {result}")

        # forced（超时强制终止）不是错误：任务已被强制标记 stopped，code=0 让
        # 前端按后端 message 展示警告级反馈
        if result.get("status") in ("success", "forced"):
            return ApiResponse(code=0, message=result.get("message", "回测已终止"), data=result)
        else:
            return ApiResponse(code=1, message=result.get("message", "终止回测失败"), data=result)
    except Exception as e:
        logger.error(f"终止回测失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/analyze",
    response_model=ApiResponse,
    summary="分析回测结果",
    description="分析回测结果并返回详细分析数据",
)
def analyze_backtest(request: BacktestAnalyzeRequest) -> ApiResponse:
    """
    分析回测结果

    Args:
        request: 回测分析请求参数，包含回测ID

    Returns:
        ApiResponse: API响应，包含回测分析结果
    """
    try:
        logger.info(f"分析回测结果请求，回测ID: {request.backtest_id}")

        # 分析回测结果
        result = backtest_service.analyze_backtest(request.backtest_id)

        logger.info(f"回测结果分析完成，结果: {result}")

        # 与 stop 端点一致：按 service 返回的 status 区分成败，error 时 message 透传原因
        if result.get("status") == "success":
            return ApiResponse(code=0, message="回测结果分析成功", data=result)
        return ApiResponse(code=1, message=result.get("message", "回测结果分析失败"), data=result)
    except Exception as e:
        logger.error(f"回测结果分析失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete(
    "/delete",
    response_model=ApiResponse,
    summary="删除回测结果（无ID）",
    description="删除回测结果（未提供ID时返回重定向提示）",
)
def delete_backtest_no_id(request: Request, current_user: dict = Depends(get_current_user)) -> JSONResponse:
    """
    删除回测结果（无ID时返回重定向）

    Returns:
        JSONResponse: 重定向响应
    """
    return JSONResponse(
        status_code=307,
        content={
            "code": -1,
            "message": "请提供回测ID",
            "data": {"redirect": "/api/v1/backtest/list"},
        },
    )


@router.delete(
    "/delete/{backtest_id}",
    response_model=ApiResponse,
    summary="删除回测结果",
    description="删除指定ID的回测结果",
)
def delete_backtest(request: Request, backtest_id: str, current_user: dict = Depends(get_current_user)) -> ApiResponse:
    """
    删除回测结果

    Args:
        backtest_id: 回测ID

    Returns:
        ApiResponse: API响应，包含回测删除结果
    """
    try:
        logger.info(f"删除回测结果请求，回测ID: {backtest_id}")

        # 检查是否为访客用户
        if is_guest_user(request):
            logger.warning(f"访客用户尝试删除回测结果，回测ID: {backtest_id}")
            raise HTTPException(
                status_code=403,
                detail={
                    "code": 403,
                    "message": "访客用户无法删除回测记录，请使用普通用户账号登录",
                    "data": {"is_guest": True},
                },
            )

        # 删除回测结果
        result = backtest_service.delete_backtest_result(backtest_id)

        if result:
            logger.info(f"回测结果删除成功，回测ID: {backtest_id}")
            return ApiResponse(
                code=0,
                message="回测结果删除成功",
                data={"backtest_id": backtest_id, "result": result},
            )
        else:
            logger.warning(f"回测结果删除失败，回测ID: {backtest_id}")
            return ApiResponse(
                code=1,
                message="回测结果删除失败",
                data={"backtest_id": backtest_id, "result": result},
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"回测结果删除失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/strategy/config",
    response_model=ApiResponse,
    summary="创建策略配置",
    description="创建策略配置并返回配置信息",
)
def create_strategy_config(request: StrategyConfigRequest) -> ApiResponse:
    """
    创建策略配置

    Args:
        request: 策略配置请求参数，包含策略名称和参数

    Returns:
        ApiResponse: API响应，包含策略配置
    """
    try:
        logger.info(f"创建策略配置请求，策略名称: {request.strategy_name}")

        # 创建策略配置
        strategy_config = {
            "strategy_name": request.strategy_name,
            "params": request.params,
        }

        logger.info(f"策略配置创建成功，策略名称: {request.strategy_name}")
        return ApiResponse(
            code=0,
            message="策略配置创建成功",
            data={"strategy_config": strategy_config},
        )
    except Exception as e:
        logger.error(f"策略配置创建失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/strategy",
    response_model=ApiResponse,
    summary="上传策略文件",
    description="上传策略文件到系统",
)
def upload_strategy(request: StrategyUploadRequest) -> ApiResponse:
    """
    上传策略文件

    Args:
        request: 策略上传请求参数，包含策略名称和文件内容

    Returns:
        ApiResponse: API响应，包含策略上传结果
    """
    try:
        logger.info(f"上传策略文件请求，策略名称: {request.strategy_name}")

        # 上传策略文件
        result = backtest_service.upload_strategy_file(
            strategy_name=request.strategy_name, file_content=request.file_content
        )

        if result:
            logger.info(f"策略文件上传成功，策略名称: {request.strategy_name}")
            return ApiResponse(
                code=0,
                message="策略文件上传成功",
                data={"strategy_name": request.strategy_name},
            )
        else:
            logger.error(f"策略文件上传失败，策略名称: {request.strategy_name}")
            return ApiResponse(code=1, message="策略文件上传失败", data={})
    except Exception as e:
        logger.error(f"策略文件上传失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{backtest_id}",
    response_model=ApiResponse,
    summary="获取回测详情",
    description="获取指定回测ID的详细结果，多标的回测可通过 instrument_id 参数切换标的",
)
def get_backtest_detail(
    backtest_id: str,
    request: Request,
    instrument_id: str | None = Query(default=None),
) -> ApiResponse:
    """
    获取回测结果详情

    任务信息与策略代码从数据库读取；结果数据仅来自结果 JSON 文件
    （文件不存在时相关字段返回空列表）。多标的回测通过 instrument_id 指定标的；
    传 "all" 或缺省时返回组合视图（组合指标 + 各标的交易/持仓拼接 +
    按时间戳对齐求和的组合权益曲线）。旧 ``symbol=`` 查询参数不静默接受。

    Args:
        backtest_id: 回测ID
        instrument_id: 完整标的 ID，或 "all" 查看组合视图；缺省同 "all"（多标的）

    Returns:
        ApiResponse: API响应，包含回测结果详情
    """
    if "symbol" in request.query_params:
        raise HTTPException(
            status_code=400,
            detail="查询参数 symbol 已迁移为 instrument_id，请传完整 SYMBOL.VENUE",
        )
    try:
        logger.info(f"获取回测结果详情请求，回测ID: {backtest_id}")

        # models/db_session 在函数内 import：依赖数据库连接初始化时机，保持原有加载模式
        from backtest.models import BacktestTask
        from strategy.models import Strategy
        from utils.db_session import get_db_session

        with get_db_session() as db:
            task = db.query(BacktestTask).filter_by(id=backtest_id).first()

            if not task:
                # 兜底：部分任务只有任务文件 + 结果 JSON、没有 DB 行（如历史版本
                # /backtest/run 或外部入口直接落盘）。结果 JSON 才是详情的真实数据
                # 源，文件任务也应可打开，不能因 DB 缺行把详情页打死。
                # ponytail: SimpleNamespace 影子对象承接 ORM task 被读取的三个字段
                file_task = backtest_service.get_task_file(backtest_id)
                if not file_task:
                    logger.error(f"回测任务不存在，回测ID: {backtest_id}")
                    return ApiResponse(code=1, message="回测任务不存在", data={})
                task = SimpleNamespace(
                    id=str(backtest_id),
                    strategy_name=str(file_task.get("strategy_name") or ""),
                    status=str(file_task.get("status") or "completed"),
                    # 任务文件存 ISO 字符串，转 datetime 与 DB 行路径同构（响应统一 isoformat()）
                    created_at=datetime.fromisoformat(str(file_task["created_at"]))
                    if file_task.get("created_at")
                    else None,
                    backtest_config=json.dumps(file_task.get("config") or {}, ensure_ascii=False, default=str),
                )

            # 解析回测配置
            backtest_config = {}
            try:
                if task.backtest_config:
                    backtest_config = json.loads(task.backtest_config)
            except Exception as e:
                logger.warning(f"解析回测配置失败: {e}")

            # 获取策略代码（Strategy 模型的代码字段是 code，不是 content）
            strategy_code = None
            try:
                strategy = db.query(Strategy).filter_by(name=task.strategy_name).first()
                if strategy:
                    strategy_code = strategy.code
            except Exception as e:
                logger.warning(f"获取策略代码失败: {e}")

            status = task.status
            metrics: list = []
            trades: list = []
            # 逐笔成交明细（fill 粒度）：round-trip trades 稀疏时（如 RL 目标仓位
            # 策略持仓长期不归零）详情页兜底展示，随单品种 entry 透传
            fills_detail: list = []
            # 悬空成交（开仓未平仓 fill）：指标卡 fills 计数与回合表展开明细的差集，
            # 与 fills_detail 一起构成完整对账闭环
            unclosed_fills: list = []
            equity_curve: list = []
            positions: list = []
            factors: dict = {}
            # A 股来源/费用/限制：旧结果缺键时为 None，前端按通用回测展示。
            cn_a_metadata = None
            fee_model = None
            currency = None
            skipped_instrument_ids: dict = {}
            # 保证金模拟结果：旧结果 JSON 无这些键时保持空值，前端按「无强平」降级
            liquidation_events: list = []
            insurance_fund_loss: float = 0.0
            price_basis: str = "close"
            # 生效保证金回显：引擎回填的实际杠杆/档位来源 + 强平/缩量统计
            margin_applied: bool = False
            margin_specs_effective: list = []
            liquidation_count: int = 0
            shortfall_count: int = 0
            # cascade 决策记录（任务级，引擎结束时从录制 JSONL 采集；非 cascade 无此字段）
            decisions: list = []

            # 结果 JSON 是回测结果的唯一真实来源；无 JSON（未跑完/已清理）时保持空列表
            json_result = backtest_service.get_result(backtest_id)
            result_instrument_ids: list[str] = []
            if isinstance(json_result, dict):
                status = json_result.get("status") or status
                results = json_result.get("results") or {}
                fee_model = results.get("fee_model")
                currency = results.get("currency")
                # 决策记录在 results 顶层（任务级），不随品种视图切换
                decisions = results.get("decisions") or []
                # 无数据被跳过的标的（完整 ID → 原因）
                skipped_instrument_ids = results.get("skipped_instrument_ids") or {}
                entries = backtest_service.extract_instrument_entries(results)
                result_instrument_ids = list(entries.keys())

                # 多标的组合视图：instrument_id=all，或多标的缺省
                is_multi = len(result_instrument_ids) > 1
                use_portfolio = is_multi and (instrument_id == "all" or instrument_id is None)
                if use_portfolio:
                    view = backtest_service.build_portfolio_view(results)
                    metrics = view["metrics"]
                    trades = view["trades"]
                    equity_curve = view["equity_curve"]
                    positions = view["positions"]
                    factors = {}
                    cn_a_metadata = {
                        entry_id: entry["cn_a_metadata"]
                        for entry_id, entry in entries.items()
                        if isinstance(entry, dict) and entry.get("cn_a_metadata")
                    } or None
                    currency = currency or view.get("currency")
                    liquidation_events = view.get("liquidation_events") or []
                    insurance_fund_loss = view.get("insurance_fund_loss") or 0.0
                    price_basis = view.get("price_basis") or "close"
                    margin_applied = bool(view.get("margin_applied"))
                    margin_specs_effective = view.get("margin_specs_effective") or []
                    liquidation_count = int(view.get("liquidation_count") or 0)
                    # 旧结果 JSON 的键名是 margin_shortfall_count，回退一行避免历史统计归零
                    shortfall_count = int(view.get("shortfall_count") or view.get("margin_shortfall_count") or 0)
                else:
                    # 指定标的必须精确匹配完整 ID；不再把未知 query 静默回退到首标的。
                    entry = entries.get(instrument_id) if instrument_id else None
                    if entry is None and instrument_id and instrument_id != "all":
                        raise HTTPException(
                            status_code=404,
                            detail=f"结果中不存在 instrument_id={instrument_id}",
                        )
                    if entry is None:
                        entry = next(iter(entries.values()), {})

                    metrics = entry.get("metrics") or []
                    trades = entry.get("trades") or []
                    fills_detail = entry.get("fills_detail") or []
                    unclosed_fills = entry.get("unclosed_fills") or []
                    equity_curve = entry.get("equity_curve") or []
                    positions = entry.get("positions") or []
                    factors = entry.get("factors") or {}
                    cn_a_metadata = entry.get("cn_a_metadata") or results.get("cn_a_metadata")
                    currency = entry.get("currency") or currency
                    # 强平事件随品种条目走；旧结果无该键时保持空列表
                    liquidation_events = entry.get("liquidation_events") or []
                    insurance_fund_loss = entry.get("insurance_fund_loss") or 0.0
                    price_basis = entry.get("price_basis") or "close"
                    margin_applied = bool(entry.get("margin_applied"))
                    margin_specs_effective = entry.get("margin_specs_effective") or []
                    liquidation_count = int(entry.get("liquidation_count") or 0)
                    # 旧结果 JSON 的键名是 margin_shortfall_count，回退一行避免历史统计归零
                    shortfall_count = int(entry.get("shortfall_count") or entry.get("margin_shortfall_count") or 0)

            # 构建前端期望的响应格式
            detail_data = {
                "id": task.id,
                "strategy_name": task.strategy_name,
                "backtest_config": backtest_config,
                "metrics": metrics,
                "equity_curve": equity_curve,
                "trades": trades,
                "fills_detail": fills_detail,
                "unclosed_fills": unclosed_fills,
                "positions": positions,
                "factors": factors,
                # A 股可解释性元数据：单品种为 dict，组合视图为 {ID: metadata}；
                # 旧结果无这些键时为 null，不影响加密详情。
                "cn_a_metadata": cn_a_metadata,
                "fee_model": fee_model,
                "currency": currency,
                # 保证金模拟结果（逐档强平审计视图 + 穿仓损失），前端据此渲染强平卡片
                "liquidation_events": liquidation_events,
                "insurance_fund_loss": insurance_fund_loss,
                "price_basis": price_basis,
                # 生效保证金回显：前端展示实际杠杆、档位来源与强平/缩量次数
                "margin_applied": margin_applied,
                "margin_specs_effective": margin_specs_effective,
                "liquidation_count": liquidation_count,
                "shortfall_count": shortfall_count,
                # 结果中实际有数据的标的列表（多标的切换用）及当前选中 ID。
                "instrument_ids": result_instrument_ids,
                "selected_instrument_id": (
                    "all"
                    if len(result_instrument_ids) > 1 and (instrument_id == "all" or instrument_id is None)
                    else (
                        instrument_id
                        if instrument_id in result_instrument_ids
                        else (result_instrument_ids[0] if result_instrument_ids else None)
                    )
                ),
                "is_multi_instrument": len(result_instrument_ids) > 1,
                "skipped_instrument_ids": skipped_instrument_ids,
                # cascade 决策详情卡片数据源（非 cascade 策略回测为空列表，前端不渲染）
                "decisions": decisions,
                "status": status,
                "created_at": task.created_at.isoformat() if task.created_at else None,
                "code": strategy_code,
            }

            logger.info(f"成功获取回测结果详情，回测ID: {backtest_id}")
            return ApiResponse(code=0, message="获取回测结果详情成功", data=detail_data)

    except Exception as e:
        logger.error(f"获取回测结果详情失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{backtest_id}/summary",
    response_model=ApiResponse,
    summary="获取回测轻量摘要",
    description="列表行内部分详情：任务级字段 + 组合级指标字典 + 回测配置 + 权益曲线采样（completed）；不返回 trades/equity 全量大字段",
)
def get_backtest_summary(backtest_id: str) -> ApiResponse:
    """回测中心行点击的内联摘要（demo #view-backtest .bt-detail 对位）。

    与 GET /{backtest_id}（全量详情）的差异：只读任务文件与任务级指标摘要。
    completed 任务附带权益曲线采样点（结果 JSON 首读一次后回写任务文件，
    之后毫秒级），传输量 ≤ 采样点对，不透传 trades / equity 全量 —— 结果
    JSON 可达几百 MB。回测配置（初始资金/手续费/起止区间）任务文件里
    常为空对象，从 DB 任务行补全；耗时仅在 completed 且起止时间齐全时给出真实值。
    """
    try:
        summary = backtest_service.get_inline_summary(backtest_id)
        if summary is None:
            logger.warning(f"回测任务不存在，回测ID: {backtest_id}")
            return ApiResponse(code=1, message="回测任务不存在", data={})

        # 任务文件里的 config 键常是空对象：初始资金/手续费/起止区间从 DB 行补
        config: dict = {}
        row = None
        try:
            from backtest.models import BacktestTask
            from utils.db_session import get_db_session

            with get_db_session() as db:
                row = db.query(BacktestTask).filter_by(id=backtest_id).first()
                if row and row.backtest_config:
                    config = json.loads(row.backtest_config)
        except Exception as e:
            logger.warning(f"读取回测配置失败 task={backtest_id}: {e}")

        summary["backtest_config"] = config

        # 耗时：仅 completed 且 DB 有起止时间时给真实值（秒，整型）；其余不留字段不造数
        if (
            summary.get("status") == "completed"
            and row is not None
            and row.started_at is not None
            and row.completed_at is not None
        ):
            summary["elapsed_seconds"] = int((row.completed_at - row.started_at).total_seconds())

        logger.info(f"成功获取回测轻量摘要，回测ID: {backtest_id}")
        return ApiResponse(code=0, message="获取回测轻量摘要成功", data=summary)

    except Exception as e:
        logger.error(f"获取回测轻量摘要失败，回测ID: {backtest_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{backtest_id}/decisions/detail",
    response_model=ApiResponse,
    summary="获取单条决策录制详情",
    description="按录制 JSONL 的原始行号 seq + 行内 fingerprint 双重校验定位录制行，"
    "返回完整内容（decision/state/questions/meta 与 S1/S2 原始输出）。\n"
    "_seq 是排序前的文件行号，与轻列表 decisions[] 的 _seq 一一对应；"
    "录制文件按 task_id 命名，与详情页任务一一对应。逐行流式扫描命中即停"
    "（内存 O(单行)，万行级毫秒），不建索引文件。",
)
def get_decision_detail(
    backtest_id: str = Path(..., pattern=r"^[A-Za-z0-9_-]+$"),  # 白名单拒绝路径分隔符，防目录穿越
    seq: int = Query(..., ge=0, description="录制 JSONL 的原始行号（0-based，排序前）"),
    fingerprint: str = Query(..., min_length=64, max_length=64, description="决策指纹，与行内录制值一致才返回"),
) -> ApiResponse:
    # 文件即事实来源：任务不存在/旧版本任务没有按 task_id 命名的录制文件，
    # 统一以「文件不存在」回复，不引入对任务库的额外查询
    path = default_replay_dir() / f"{backtest_id}.jsonl"
    if not path.is_file():
        return ApiResponse(
            code=1,
            message=f"决策录制文件不存在（任务 {backtest_id} 可能由旧版本引擎生成或已被清理）",
            data={},
        )
    record = load_record_by_seq(path, seq, fingerprint)
    if record is None:
        return ApiResponse(
            code=1,
            message=f"决策详情未命中：seq={seq} 与 fingerprint 不匹配或行超出范围",
            data={},
        )
    return ApiResponse(code=0, message="ok", data=record)


@router.get(
    "/{backtest_id}/replay",
    response_model=ApiResponse,
    summary="获取回测回放数据",
    description="获取回放所需的 K 线、成交记录与权益曲线（取自结果 JSON 文件），支持按品种过滤",
)
def get_backtest_replay(
    backtest_id: str,
    request: Request,
    instrument_id: str | None = None,
) -> ApiResponse:
    """获取回放数据；``instrument_id`` 必须是结果中的完整 ID。"""
    if "symbol" in request.query_params:
        raise HTTPException(
            status_code=400,
            detail="查询参数 symbol 已迁移为 instrument_id，请传完整 SYMBOL.VENUE",
        )
    try:
        logger.info(f"获取回放数据请求，回测ID: {backtest_id}, 标的: {instrument_id}")

        # 任务信息走数据库（结果 JSON 里只有结果数据）
        from backtest.models import BacktestTask
        from utils.db_session import get_db_session

        json_result = backtest_service.get_result(backtest_id)
        if not isinstance(json_result, dict):
            return ApiResponse(code=1, message="回测结果文件不存在", data={})

        results = json_result.get("results") or {}

        entries = backtest_service.extract_instrument_entries(results)
        entry = entries.get(instrument_id) if instrument_id else None
        if entry is None and instrument_id:
            raise HTTPException(status_code=404, detail=f"结果中不存在 instrument_id={instrument_id}")
        if entry is None:
            entry = next(iter(entries.values()), {})
        entry = entry if isinstance(entry, dict) else {}

        backtest_config = {}
        created_at = None
        strategy_name = ""
        task_status = ""
        with get_db_session() as db:
            task = db.query(BacktestTask).filter_by(id=backtest_id).first()
            if task:
                strategy_name = task.strategy_name
                created_at = task.created_at.isoformat() if task.created_at else None
                task_status = task.status
                try:
                    if task.backtest_config:
                        backtest_config = json.loads(task.backtest_config)
                except Exception as e:
                    logger.warning(f"解析回测配置失败: {e}")

        # 回放配置使用完整 ID；数据加载边界会自行转 raw。
        if entry.get("instrument_id"):
            backtest_config["instrument_ids"] = [entry["instrument_id"]]
        if entry.get("timeframe"):
            backtest_config["interval"] = entry["timeframe"]

        # 仅输出完整 round-trip 契约记录；旧格式/中间版不迁移，回放页表现为无成交
        entry_trades = backtest_service.filter_contract_trades(entry.get("trades"))

        replay_data = {
            "id": backtest_id,
            "strategy_name": strategy_name,
            "backtest_config": backtest_config,
            "metrics": entry.get("metrics") or [],
            "kline_data": entry.get("klines") or [],
            "trades": entry_trades,
            "equity_curve": entry.get("equity_curve") or [],
            "factors": entry.get("factors") or {},
            # 生效保证金回显：与 /detail 同源（entry），回放页交易表据此渲染「保证金占用」列
            "margin_applied": bool(entry.get("margin_applied")),
            "margin_specs_effective": [
                dict(spec) for spec in entry.get("margin_specs_effective") or [] if isinstance(spec, dict)
            ],
            "status": json_result.get("status") or task_status,
            "created_at": created_at,
            "metadata": {
                "successful_currencies": json_result.get("successful_currencies", []),
                "failed_currencies": json_result.get("failed_currencies", []),
            },
        }

        logger.info(f"成功获取回放数据，回测ID: {backtest_id}")
        return ApiResponse(code=0, message="获取回放数据成功", data=replay_data)

    except Exception as e:
        logger.error(f"获取回放数据失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{backtest_id}/report",
    summary="导出回测报告",
    description=(
        "生成自包含 HTML 回测报告（配置概览/核心指标/权益回撤曲线/成交明细/因子归因），"
        "以附件形式下载，可直接离线打开或打印为 PDF。"
        "symbol 缺省时多品种回测导出组合视角，传入具体品种则导出该品种视角"
    ),
)
def download_backtest_report(
    backtest_id: str,
    request: Request,
    instrument_id: str | None = None,
) -> HTMLResponse:
    """下载回测 HTML 报告文件

    Args:
        backtest_id: 回测ID
        symbol: 品种视角（如 "ETH/USDT"），缺省或 "all" 为组合视角（仅多品种）

    Returns:
        HTMLResponse: Content-Disposition 为 attachment 的报告文件
    """
    if "symbol" in request.query_params:
        raise HTTPException(status_code=400, detail="查询参数 symbol 已迁移为 instrument_id")
    try:
        html = render_backtest_report(backtest_id, instrument_id)
    except ValueError as e:
        # 任务/结果不存在属于资源缺失语义，转 404
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"生成回测报告失败，回测ID: {backtest_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

    # 中文文件名走 RFC 5987 扩展头，浏览器直接按该名保存
    return HTMLResponse(
        content=html,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{report_filename(backtest_id)}"},
    )


@router.get(
    "/{backtest_id}/replay/portfolio",
    response_model=ApiResponse,
    summary="获取全局视角回测回放时间轴",
    description="多品种回测的全局回放：统一时间网格 + 组合账户序列 + 成交流重建的持仓事件 + 持仓期收盘价点",
)
def get_backtest_replay_portfolio(backtest_id: str) -> ApiResponse:
    """
    获取全局视角回测回放数据（组合时间机器）

    与单品种 /replay 接口的区别：时钟是覆盖全部品种的统一时间网格，账户数字
    为各独立资金池合并口径，持仓由跨品种成交流重建。

    Args:
        backtest_id: 回测ID

    Returns:
        ApiResponse: 包含 start_ms/end_ms/grid_count/grid_step_ms/account/
                     position_events/position_prices/trades
    """
    try:
        logger.info(f"获取全局回放数据请求，回测ID: {backtest_id}")

        # models/db_session 在函数内 import：依赖数据库连接初始化时机，保持原有加载模式
        from backtest.models import BacktestTask
        from utils.db_session import get_db_session

        json_result = backtest_service.get_result(backtest_id)
        if not isinstance(json_result, dict):
            return ApiResponse(code=1, message="回测结果文件不存在", data={})

        results = json_result.get("results") or {}
        entries = backtest_service.extract_instrument_entries(results)
        if len(entries) <= 1:
            return ApiResponse(code=1, message="该回测不是多标的回测，无全局视角", data={})

        backtest_config: dict = {}
        with get_db_session() as db:
            task = db.query(BacktestTask).filter_by(id=backtest_id).first()
            if task:
                try:
                    if task.backtest_config:
                        backtest_config = json.loads(task.backtest_config)
                except Exception as e:
                    logger.warning(f"解析回测配置失败: {e}")

        data = backtest_service.build_portfolio_replay(results, backtest_config)
        # 生效保证金回显：直接读落盘的 portfolio 字段（与 build_portfolio_view 口径一致），
        # 组合回放交易表据此渲染「保证金占用」列；旧结果无键时按默认值降级
        portfolio = results.get("portfolio") if isinstance(results, dict) else None
        portfolio = portfolio if isinstance(portfolio, dict) else {}
        data["margin_applied"] = bool(portfolio.get("margin_applied"))
        raw_specs = portfolio.get("margin_specs_effective")
        data["margin_specs_effective"] = (
            [dict(spec) for spec in raw_specs if isinstance(spec, dict)] if isinstance(raw_specs, list) else []
        )
        logger.info(
            f"全局回放数据构建成功，回测ID: {backtest_id}, "
            f"网格点数: {data['grid_count']}, 持仓事件: {len(data['position_events'])}"
        )
        return ApiResponse(code=0, message="获取全局回放数据成功", data=data)

    except Exception as e:
        logger.error(f"获取全局回放数据失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{backtest_id}/instruments",
    response_model=ApiResponse,
    summary="获取回测标的列表",
    description="获取回测包含的所有完整 instrument_id，用于多标的切换展示",
)
def get_backtest_instruments(backtest_id: str) -> ApiResponse:
    """获取回测包含的完整统一标的 ID。"""
    try:
        result = backtest_service.get_backtest_instrument_ids(backtest_id)
        if result and result.get("status") == "success":
            return ApiResponse(code=0, message="获取回测标的列表成功", data=result.get("data"))
        return ApiResponse(code=1, message="获取回测标的列表失败", data={})
    except Exception as e:
        logger.error(f"获取回测标的列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/check-data",
    response_model=DataIntegrityCheckResponse,
    summary="检查回测数据完整性",
    description="检查指定交易对在指定时间范围内的数据完整性",
)
def check_data_integrity(
    request: DataIntegrityCheckRequest,
) -> DataIntegrityCheckResponse:
    """
    检查回测数据完整性

    Args:
        request: 数据完整性检查请求参数

    Returns:
        DataIntegrityCheckResponse: 检查结果
    """
    try:
        logger.info(f"数据完整性检查请求: {request.symbol} {request.interval}")

        # 解析时间
        start_time = datetime.strptime(request.start_time, "%Y-%m-%d %H:%M:%S")
        end_time = datetime.strptime(request.end_time, "%Y-%m-%d %H:%M:%S")

        # 执行检查
        from .data_integrity import DataIntegrityChecker

        checker = DataIntegrityChecker()
        result = checker.check_data_completeness(
            symbol=request.symbol,
            interval=request.interval,
            start_time=start_time,
            end_time=end_time,
            market_type=request.market_type,
            crypto_type=request.crypto_type,
        )

        # 转换结果为响应格式
        response_data = {
            "is_complete": result.is_complete,
            "total_expected": result.total_expected,
            "total_actual": result.total_actual,
            "missing_count": result.missing_count,
            "missing_ranges": [
                {"start": start.isoformat(), "end": end.isoformat()} for start, end in result.missing_ranges
            ],
            "quality_issues": result.quality_issues,
            "coverage_percent": round(result.coverage_percent, 2),
        }

        logger.info(f"数据完整性检查完成: {request.symbol}, 覆盖率: {result.coverage_percent:.2f}%")

        return DataIntegrityCheckResponse(code=0, message="数据完整性检查完成", data=response_data)
    except Exception as e:
        logger.error(f"数据完整性检查失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/download-data",
    response_model=DataDownloadResponse,
    summary="下载缺失的回测数据",
    description="下载指定交易对在指定时间范围内的缺失数据",
)
def download_missing_data(request: DataIntegrityCheckRequest) -> DataDownloadResponse:
    """
    下载缺失的回测数据

    Args:
        request: 数据下载请求参数

    Returns:
        DataDownloadResponse: 下载进度信息
    """
    try:
        logger.info(f"数据下载请求: {request.symbol} {request.interval}")

        # 解析时间
        start_time = datetime.strptime(request.start_time, "%Y-%m-%d %H:%M:%S")
        end_time = datetime.strptime(request.end_time, "%Y-%m-%d %H:%M:%S")

        # 创建下载器
        from .data_downloader import BacktestDataDownloader

        downloader = BacktestDataDownloader()

        # 执行下载（同步方式，会等待下载完成）
        success, _result = downloader.ensure_data_complete(
            symbol=request.symbol,
            interval=request.interval,
            start_time=start_time,
            end_time=end_time,
            market_type=request.market_type,
            crypto_type=request.crypto_type,
            max_wait_time=300,  # 最多等待5分钟
        )

        response_data = {
            "task_id": "sync_download",
            "symbol": request.symbol,
            "interval": request.interval,
            "status": "completed" if success else "failed",
            "progress": 100.0 if success else 0.0,
            "message": "数据下载完成" if success else "数据下载失败",
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "error": None if success else "下载失败或超时",
        }

        logger.info(f"数据下载完成: {request.symbol}, 成功: {success}")

        return DataDownloadResponse(
            code=0 if success else 1,
            message="数据下载完成" if success else "数据下载失败",
            data=response_data,
        )
    except Exception as e:
        logger.error(f"数据下载失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/progress/{task_id}",
    response_model=BacktestProgressResponse,
    summary="获取回测任务进度",
    description="获取指定回测任务的实时进度信息",
    responses={
        200: {"description": "获取进度成功"},
        404: {"description": "任务不存在"},
        500: {"description": "获取进度失败"},
    },
)
def get_backtest_progress(task_id: str) -> BacktestProgressResponse:
    """
    获取回测任务进度

    Args:
        task_id: 回测任务ID

    Returns:
        BacktestProgressResponse: 回测进度数据
    """
    try:
        logger.debug(f"获取回测任务进度: {task_id}")

        # 获取进度跟踪器
        tracker = get_progress_tracker()
        progress = tracker.get_progress(task_id)
        if progress is None:
            # 内存没有时回退影子表：进程池作业重启后仍能读到最后一次落库的进度
            progress = backtest_job_manager.load_progress(task_id)

        if not progress:
            return BacktestProgressResponse(code=1, message=f"任务不存在: {task_id}", data=None)

        # 转换为响应格式
        response_data = {
            "task_id": progress.task_id,
            "status": progress.status.value if isinstance(progress.status, StageStatus) else progress.status,
            "current_stage": progress.current_stage.value
            if hasattr(progress.current_stage, "value")
            else progress.current_stage,
            "overall_progress": progress.overall_progress,
            "data_prep": {
                "status": progress.data_prep.status.value
                if isinstance(progress.data_prep.status, StageStatus)
                else progress.data_prep.status,
                "progress": progress.data_prep.progress,
                "current_step": progress.data_prep.current_step.value
                if hasattr(progress.data_prep.current_step, "value")
                else progress.data_prep.current_step,
                "checked_instruments": progress.data_prep.checked_instruments,
                "total_instruments": progress.data_prep.total_instruments,
                "downloading": progress.data_prep.downloading,
                "message": progress.data_prep.message,
            },
            "execution": {
                "status": progress.execution.status.value
                if isinstance(progress.execution.status, StageStatus)
                else progress.execution.status,
                "progress": progress.execution.progress,
                "current_instrument_id": progress.execution.current_instrument_id,
                "completed_instruments": progress.execution.completed_instruments,
                "total_instruments": progress.execution.total_instruments,
                "message": progress.execution.message,
            },
            "analysis": {
                "status": progress.analysis.status.value
                if isinstance(progress.analysis.status, StageStatus)
                else progress.analysis.status,
                "progress": progress.analysis.progress,
                "message": progress.analysis.message,
            },
            "error": {"stage": progress.error.stage, "message": progress.error.message} if progress.error else None,
            "created_at": progress.created_at,
            "updated_at": progress.updated_at,
        }

        # 前端轮询顺带落一条进度日志，后台不看页面也能跟上进度
        logger.info(
            f"[回测进度] task={task_id} 阶段={response_data['current_stage']} "
            f"总体={response_data['overall_progress']}% "
            f"执行={response_data['execution']['progress']}% "
            f"{response_data['execution']['message']}"
        )

        return BacktestProgressResponse(code=0, message="获取进度成功", data=response_data)

    except Exception as e:
        logger.error(f"获取回测任务进度失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
