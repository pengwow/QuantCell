# 数据相关API路由


from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
)

from utils.logger import LogType, get_logger
from utils.timestamp_utils import parse_kline_time_bound_ns

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)

from ..db.database import get_db
from ..schemas import ApiResponse
from ..schemas.data import DownloadCryptoRequest
from ..services import DataService

# 创建API路由实例
router = APIRouter(prefix="/data", tags=["data-management"])

# 数据质量相关API
from datetime import datetime
from typing import TYPE_CHECKING

from fastapi import APIRouter

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

# 创建数据质量API子路由
quality_router = APIRouter(prefix="/quality", tags=["data-quality"])


@quality_router.get("/options", response_model=ApiResponse)
async def get_quality_options(
    symbol: str | None = Query(None, description="货币对，如BTCUSDT，为空时返回所有可用货币对"),
    market_type: str = Query(
        "crypto",
        description="市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）",
    ),
    crypto_type: str = Query(
        "spot",
        description="加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）",
    ),
):
    """
    获取数据质量检查的下拉选项API

    用于获取数据质量检查页面的货币对和时间周期下拉选项数据
    当symbol为空时，返回所有可用货币对及其对应的时间周期列表
    当symbol不为空时，返回该货币对的可用时间周期列表

    返回示例：
    {
      "code": 0,
      "message": "获取下拉选项数据成功",
      "data": {
        "BTCUSDT": ["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
        "ETHUSDT": ["1m", "5m", "1h", "1d"],
        "BNBUSDT": ["1h", "1d"]
      }
    }
    """
    try:
        from quality.parquet_provider import ParquetDataProvider

        provider = ParquetDataProvider()

        # 获取可用选项
        if symbol:
            formatted_symbol = symbol.replace("/", "")
            intervals = provider.get_available_intervals(formatted_symbol, crypto_type)
            response_data = {formatted_symbol: intervals}
        else:
            symbols = provider.list_available_symbols(candle_type=crypto_type)

            # 转换为前端期望的格式 {symbol: [intervals]}
            response_data = {}
            for sym_info in symbols:
                response_data[sym_info["symbol"]] = sym_info["intervals"]

        return ApiResponse(code=0, message="获取下拉选项数据成功", data=response_data)
    except Exception as e:
        logger.error(f"获取下拉选项数据失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@quality_router.get("/kline", response_model=ApiResponse)
async def check_kline_quality(
    symbol: str = Query(..., description="货币对，如BTCUSDT"),
    interval: str = Query(..., description="时间周期，如1m, 5m, 1h, 1d"),
    start: str | None = Query(None, description="开始时间，格式为YYYY-MM-DD HH:MM:SS或YYYY-MM-DD"),
    end: str | None = Query(None, description="结束时间，格式为YYYY-MM-DD HH:MM:SS或YYYY-MM-DD"),
    market_type: str = Query(
        "crypto",
        description="市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）",
    ),
    market: str = Query("cn_a", description="股票市场 cn_a / us；仅 market_type=stock 生效"),
    crypto_type: str = Query(
        "spot",
        description="加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）",
    ),
):
    """
    K线数据质量检查API

    - crypto：读 Parquet，四维全量检查
    - stock：读 `stock/{venue}/klines/1d`（market=cn_a 工作日近似 / us 真实交易日），一致性维显式 skipped
    - futures：读 `futures/{venue}/klines/1d`（CFFEX 股指 + 商品六所），复用完整性/有效性/唯一性 + 结算价一致性 + 到期完整性
    """
    if market_type == "stock" and market not in {"cn_a", "us"}:
        # 非股票请求不读 market（Query 默认 cn_a 恒有值），只做取值白名单，不误伤 crypto/futures
        raise HTTPException(status_code=400, detail=f"无效的 market: {market}")
    if market_type in {"stock", "futures"} and interval != "1d":
        raise HTTPException(status_code=400, detail="股票/期货目前只支持日线（interval=1d）")
    try:
        if market_type == "stock":
            from quality.stock_quality_service import check_stock_quality

            try:
                result = check_stock_quality(symbol, start, end, market)
            except ValueError as exc:  # 非该市场代码 / venue 不一致
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return ApiResponse(code=0, message="获取K线数据质量报告成功", data=result)
        if market_type == "futures":
            from quality.futures_quality_service import check_futures_quality

            try:
                result = check_futures_quality(symbol, start, end)
            except ValueError as exc:  # 非期货代码 / 缺少官方生命周期
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return ApiResponse(code=0, message="获取K线数据质量报告成功", data=result)
        from quality.kline_quality_service import KlineQualityService
        from quality.parquet_provider import ParquetDataProvider

        # 格式化 symbol 字段，去除其中的 "/" 字符
        formatted_symbol = symbol.replace("/", "")

        # 初始化服务
        provider = ParquetDataProvider()
        service = KlineQualityService(provider)

        # 执行质量检查
        result = service.check_quality(formatted_symbol, interval, crypto_type, start, end)

        return ApiResponse(code=0, message="获取K线数据质量报告成功", data=result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"检查K线数据质量失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@quality_router.get("/kline/duplicates", response_model=ApiResponse)
async def get_kline_duplicates(
    symbol: str = Query(..., description="货币对，如BTCUSDT"),
    interval: str = Query(..., description="时间周期，如1m, 5m, 1h, 1d"),
    start: str | None = Query(None, description="开始时间，格式为YYYY-MM-DD HH:MM:SS或YYYY-MM-DD"),
    end: str | None = Query(None, description="结束时间，格式为YYYY-MM-DD HH:MM:SS或YYYY-MM-DD"),
    market_type: str = Query(
        "crypto",
        description="市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）",
    ),
    crypto_type: str = Query(
        "spot",
        description="加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）",
    ),
):
    """
    获取K线重复记录详情API

    用于获取K线数据中的重复记录详细信息，支持按时间范围查询
    """
    try:
        from quality.kline_quality_service import KlineQualityService
        from quality.parquet_provider import ParquetDataProvider

        formatted_symbol = symbol.replace("/", "")

        provider = ParquetDataProvider()
        service = KlineQualityService(provider)

        # 获取数据并检查唯一性
        df = provider.get_kline_data(formatted_symbol, interval, crypto_type, start, end)
        uniqueness_result = service.check_uniqueness(df)

        return ApiResponse(
            code=0,
            message="获取K线重复记录详情成功",
            data={
                "symbol": symbol,
                "interval": interval,
                "market_type": market_type,
                "crypto_type": crypto_type,
                "start_time": start,
                "end_time": end,
                "duplicate_records": uniqueness_result["duplicate_count"],
                "duplicate_details": uniqueness_result.get("duplicate_timestamps", []),
            },
        )
    except Exception as e:
        logger.error(f"获取K线重复记录详情失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@quality_router.post("/kline/duplicates/resolve", response_model=ApiResponse)
async def resolve_kline_duplicates(
    symbol: str = Query(..., description="货币对，如BTCUSDT"),
    interval: str = Query(..., description="时间周期，如1m, 5m, 1h, 1d"),
    strategy: str = Query(
        ...,
        description="处理策略：keep_first, keep_last, keep_max_volume, keep_min_volume",
    ),
    market_type: str = Query(
        "crypto",
        description="市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）",
    ),
    crypto_type: str = Query(
        "spot",
        description="加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）",
    ),
):
    """
    处理K线重复记录API

    用于处理K线数据中的重复记录，支持多种处理策略
    """
    # 验证处理策略
    valid_strategies = ["keep_first", "keep_last", "keep_max_volume", "keep_min_volume"]
    if strategy not in valid_strategies:
        raise HTTPException(
            status_code=400,
            detail=f"无效的处理策略: {strategy}，支持的策略：{', '.join(valid_strategies)}",
        )

    try:
        from quality.kline_quality_service import KlineQualityService
        from quality.parquet_provider import ParquetDataProvider

        formatted_symbol = symbol.replace("/", "")

        provider = ParquetDataProvider()
        service = KlineQualityService(provider)

        # 执行重复记录处理
        result = service.resolve_duplicates(
            symbol=formatted_symbol,
            interval=interval,
            candle_type=crypto_type,
            strategy=strategy,
        )

        return ApiResponse(
            code=0,
            message="重复记录处理成功",
            data={
                "symbol": symbol,
                "interval": interval,
                "strategy": strategy,
                "market_type": market_type,
                "crypto_type": crypto_type,
                **result,
            },
        )
    except Exception as e:
        logger.error(f"处理重复记录失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=f"处理重复记录失败: {e!s}")


# 将数据质量路由挂载到主路由下
router.include_router(quality_router)


@router.get("/features", response_model=ApiResponse)
def get_features(
    symbol: str | None = Query(None, description="货币名称"),
    db: Session = Depends(get_db),
):
    """获取特征信息

    Args:
        symbol: 可选，指定货币名称
        db: 数据库会话依赖

    Returns:
        ApiResponse: 包含特征信息的响应
    """
    try:
        data_service = DataService(db)
        result = data_service.get_features(symbol)

        if result["success"]:
            if symbol:
                return ApiResponse(code=0, message=result["message"], data=result["feature_info"])
            else:
                return ApiResponse(code=0, message=result["message"], data=result["result"])
        else:
            return ApiResponse(code=1, message=result["message"], data={})
    except Exception as e:
        logger.error(f"获取特征失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/features/{symbol}", response_model=ApiResponse)
def get_symbol_features(symbol: str, db: Session = Depends(get_db)):
    """获取指定货币的特征数据

    Args:
        symbol: 货币名称
        db: 数据库会话依赖

    Returns:
        ApiResponse: 包含指定货币特征数据的响应
    """
    try:
        data_service = DataService(db)
        result = data_service.get_symbol_features(symbol)

        if result["success"]:
            return ApiResponse(code=0, message=result["message"], data=result["feature_info"])
        else:
            return ApiResponse(code=1, message=result["message"], data={})
    except Exception as e:
        logger.error(f"获取货币特征失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


def _resolve_collection_request(db, request: DownloadCryptoRequest) -> list:
    """解析 instrument_ids 并做数据类型相容性校验；失败统一 422 + 稳定错误码。"""
    from ..services.instrument_resolver import (
        CollectionInstrumentError,
        resolve_collection_instruments,
        validate_collection_data_type,
    )

    try:
        items = resolve_collection_instruments(db, request.instrument_ids)
        validate_collection_data_type(request.data_type, items)
    except CollectionInstrumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return items


def _start_crypto_download(request: DownloadCryptoRequest, items: list, background_tasks: BackgroundTasks):
    data_service = DataService()
    result = data_service.create_download_task(request, items)
    if not result["success"]:
        return ApiResponse(code=1, message=result["message"], data={})
    background_tasks.add_task(data_service.async_download_crypto, result["task_id"], request, items)
    return ApiResponse(
        code=0,
        message=result["message"],
        data={
            "task_id": result["task_id"],
            "message": "下载任务已创建，可通过 /api/data/task/{task_id} 查询进度",
        },
    )


def _us_directory_ids(db, *, only_missing: bool) -> list[str]:
    """scope=market 展开：目录里 active 的美股 ID（可按「已采集」差集收窄）。"""
    from market.us.share import US_VENUES

    from ..db.models import StockInstrument
    from ..services.stock_coverage_service import get_collected_ids

    rows = (
        db.query(StockInstrument.instrument_id)
        .filter(StockInstrument.status == "active", StockInstrument.venue.in_(US_VENUES))
        .all()
    )
    instrument_ids = [row[0] for row in rows]
    if only_missing:
        collected = get_collected_ids("us")
        instrument_ids = [value for value in instrument_ids if value not in collected]
    return sorted(instrument_ids)


def _start_us_download(
    request: DownloadCryptoRequest,
    background_tasks: BackgroundTasks,
    db,
    instrument_ids: list[str] | None = None,
):
    """美股采集分派：只接受 kline/1d + 全历史覆盖，建 download_us 任务。"""
    from collector.services.us_collection import (
        UsAdapterNotReady,
        create_us_collection_task,
        run_us_daily_collection,
        validate_us_request,
    )
    from market.us.share import US_VENUES

    if request.scope == "market" and not instrument_ids:
        instrument_ids = _us_directory_ids(db, only_missing=request.only_missing)
        if not instrument_ids:
            raise HTTPException(
                status_code=400,
                detail="us_collection_nothing_to_do: 目录里没有需要采集的美股标的（先同步标的目录）",
            )
    instrument_ids = list(instrument_ids or [])
    # 默认 mode=inc 是 crypto 语义；美股只支持 full，调用方显式传 inc 才按契约拒绝
    mode = request.mode if "mode" in request.model_fields_set else "full"
    try:
        validate_us_request(
            data_type=request.data_type,
            intervals=request.interval,
            has_window=bool(request.start or request.end),
            mode=mode,
        )
    except UsAdapterNotReady as exc:
        # 时间窗/增量一律拒绝，不建「成功但复权基准混杂」的任务
        raise HTTPException(status_code=400, detail=f"us_collection_full_only: {exc}") from exc

    venues = sorted({value.rsplit(".", 1)[-1] for value in instrument_ids if value.rsplit(".", 1)[-1] in US_VENUES})
    # 跨 XNYS/XNAS 允许（同一数据源同一适配器）；venue 只在单市场任务里落地，混市场记 None
    venue = venues[0] if len(venues) == 1 else None
    task_id = create_us_collection_task(symbols=instrument_ids, venue=venue)
    background_tasks.add_task(run_us_daily_collection, task_id, instrument_ids)
    return ApiResponse(
        code=0,
        message="美股日线采集任务已创建（全历史覆盖）",
        data={"task_id": task_id, "asset_class": "stock", "market": "us", "venue": venue, "total": len(instrument_ids)},
    )


def _start_futures_download(
    request: DownloadCryptoRequest,
    background_tasks: BackgroundTasks,
    items: list,
):
    """期货采集分派：六所日线；CFFEX 与商品期货共用同一任务表。"""
    from collector.services.futures_collection import (
        FuturesAdapterNotReady,
        create_futures_collection_task,
        run_futures_daily_collection,
        validate_futures_request,
    )

    try:
        validate_futures_request(data_type=request.data_type, intervals=request.interval)
    except FuturesAdapterNotReady as exc:
        # 能力没接就明说，不建一个「成功但没数据」的任务
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not request.start or not request.end:
        raise HTTPException(status_code=400, detail="期货日线采集必须提供 start / end（YYYY-MM-DD）")
    from market.cffex_if.provider import CffexDataError, validate_natural_days

    try:
        validate_natural_days(request.start, request.end)
    except CffexDataError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    instrument_ids = [item.instrument_id for item in items]
    venues = sorted({item.venue for item in items})
    market = "cffex_if" if venues == ["CFFEX"] else "cn_futures"
    task_id = create_futures_collection_task(
        symbols=instrument_ids,
        start=request.start,
        end=request.end,
    )
    background_tasks.add_task(run_futures_daily_collection, task_id, instrument_ids, request.start, request.end)
    return ApiResponse(
        code=0,
        message="期货日线采集任务已创建",
        data={"task_id": task_id, "asset_class": "futures", "market": market},
    )


@router.post("/download", response_model=ApiResponse)
def download_data(
    request: DownloadCryptoRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """统一采集入口：按标的目录反解 `asset_class` 后路由。

    - crypto：与 `/download/crypto` 完全同一条路径（任务落 `tasks.params.asset_class`）；
    - stock（沪/深/北）：走 A 股适配器（日线 + 必带 start/end）；
    - stock（XNYS/XNAS）：走美股适配器（日线 qfq + 全历史覆盖，不接受时间窗/增量）；
    - futures（CFFEX + 商品六所）：走期货适配器（官方日线/新浪兜底 + 必带 start/end）；
    - `scope=market`：只支持美股，按目录展开（可只取未采集）。
    """
    if request.scope == "market":
        return _start_us_download(request, background_tasks, db)

    items = _resolve_collection_request(db, request)
    if items[0].asset_class == "futures":
        return _start_futures_download(request, background_tasks, items)
    if items[0].asset_class == "stock":
        from market.us.share import US_VENUES

        venues = {item.venue for item in items}
        us_venues = venues & US_VENUES
        if us_venues and us_venues != venues:
            # A 股 + 美股混选：两套口径（raw/腾讯源 vs qfq/新浪）不能塞进同一个任务
            raise HTTPException(
                status_code=422,
                detail="mixed_stock_market: 一个采集任务不能同时包含 A 股与美股标的",
            )
        if us_venues:
            return _start_us_download(
                request,
                background_tasks,
                db,
                instrument_ids=[item.instrument_id for item in items],
            )

        from collector.services.stock_collection import (
            StockAdapterNotReady,
            create_stock_collection_task,
            run_stock_daily_collection,
            validate_stock_request,
        )

        try:
            validate_stock_request(data_type=request.data_type, intervals=request.interval)
        except StockAdapterNotReady as exc:
            # 能力没接就明说，不建一个「成功但没数据」的任务
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not request.start or not request.end:
            raise HTTPException(status_code=400, detail="股票日线采集必须提供 start / end（YYYY-MM-DD）")

        instrument_ids = [item.instrument_id for item in items]
        task_id = create_stock_collection_task(
            symbols=instrument_ids,
            start=request.start,
            end=request.end,
        )
        background_tasks.add_task(run_stock_daily_collection, task_id, instrument_ids, request.start, request.end)
        return ApiResponse(
            code=0,
            message="股票日线采集任务已创建",
            data={"task_id": task_id, "asset_class": "stock"},
        )

    return _start_crypto_download(request, items, background_tasks)


@router.post("/tasks/{task_id}/cancel", response_model=ApiResponse)
def cancel_task(task_id: str = Path(..., description="任务 ID")):
    """请求停止运行中的采集任务（协作式取消，已采数据保留）

    只置取消标志，任务循环在下一个标的前检查并自行收口为 failed（备注含「用户取消」）。
    """
    from ..utils.task_manager import TaskStatus, task_manager

    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") != TaskStatus.RUNNING:
        return ApiResponse(code=1, message="任务不在运行中", data={"task_id": task_id})
    task_manager.request_cancel(task_id)
    return ApiResponse(code=0, message="已请求停止，当前标的完成后停止", data={"task_id": task_id})


@router.post("/download/crypto", response_model=ApiResponse)
def download_crypto(
    request: DownloadCryptoRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """下载加密货币数据（异步）。

    只收 `instrument_ids`；`exchange` / `symbols` / `market` 等旧字段会被
    `extra="forbid"` 直接 422。
    """
    items = _resolve_collection_request(db, request)
    if items[0].asset_class != "crypto":
        raise HTTPException(
            status_code=400,
            detail=f"asset_class_mismatch: /download/crypto 只收 crypto 标的，收到 {items[0].asset_class}",
        )
    try:
        return _start_crypto_download(request, items, background_tasks)
    except Exception as e:
        logger.error(f"创建加密货币数据下载任务失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/stock/coverage", response_model=ApiResponse)
def get_stock_coverage(
    market: str = Query("us", description="股票市场 cn_a / us"),
    instrument_ids: str = Query(..., description="逗号分隔的完整标的 ID（一次最多 200 个）"),
):
    """按页批量查询日线覆盖率（目录 join parquet footer，缺失返回 has_data=false）"""
    from ..services.stock_coverage_service import get_coverage

    try:
        items = get_coverage(market, [value for value in instrument_ids.split(",") if value])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiResponse(code=0, message="获取覆盖率成功", data={"market": market, "items": items})


@router.get("/stock/coverage/summary", response_model=ApiResponse)
def get_stock_coverage_summary(
    market: str = Query("us", description="股票市场 cn_a / us"),
    db: Session = Depends(get_db),
):
    """全市场覆盖率汇总：目录 active 数 / 已采集数 / 行数 / 日期区间（60s 缓存）"""
    from ..services.stock_coverage_service import get_summary

    try:
        summary = get_summary(db, market)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiResponse(code=0, message="获取覆盖率汇总成功", data=summary)


@router.get("/futures/coverage", response_model=ApiResponse)
def get_futures_coverage(
    instrument_ids: str = Query(..., description="逗号分隔的完整合约 ID（如 IF2512.CFFEX,rb2605.SHFE）"),
):
    """按合约批量查询日线覆盖率（parquet footer；缺失返回 has_data=false）"""
    from ..services.futures_archive_service import get_coverage

    ids = [value for value in instrument_ids.split(",") if value]
    try:
        items = get_coverage(ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiResponse(code=0, message="获取覆盖率成功", data={"asset_class": "futures", "items": items})


@router.get("/futures/main", response_model=ApiResponse)
def get_futures_main(
    venue: str | None = Query(None, description="期货交易所（product 必填时必选）"),
    product: str | None = Query(None, description="品种代码（如 rb / SR）；省略则列出已生成主力序列"),
    start: str | None = Query(None, description="起始交易日 YYYY-MM-DD"),
    end: str | None = Query(None, description="结束交易日 YYYY-MM-DD"),
    refresh: bool = Query(False, description="按本地逐合约日线重建该品种主力连续"),
    db: Session = Depends(get_db),
):
    """主力连续：列出 / 读取（``contract`` + ``roll_flag`` 标明每日合约与换月）。"""
    from market.cn_futures.main_series import build_main_series, list_main_series, read_main_series
    from market.cn_futures.share import is_cn_futures_venue

    if not product:
        items = list_main_series(venue if isinstance(venue, str) else None)
        return ApiResponse(
            code=0,
            message="获取主力连续列表成功",
            data={"items": items, "total": len(items)},
        )
    refresh = refresh is True
    if not venue or not is_cn_futures_venue(venue):
        raise HTTPException(status_code=400, detail="读取主力连续必须提供商品期货 venue（SHFE/DCE/CZCE/INE/GFEX）")
    if refresh:
        try:
            build_main_series(db, venue, product)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = read_main_series(venue, product, start=start, end=end)
    for row in payload["rows"]:
        row["timestamp"] = int(row["timestamp"]) // 1_000_000
    return ApiResponse(code=0, message="获取主力连续成功", data=payload)


@router.get("/futures/coverage/summary", response_model=ApiResponse)
def get_futures_coverage_summary(
    db: Session = Depends(get_db),
    venue: str | None = Query(None, description="期货交易所（缺省统计六所）"),
):
    """全市场覆盖率汇总：目录 active 数 / 已采集数 / 行数 / 日期区间 / 磁盘体积"""
    from ..services.futures_archive_service import get_coverage_summary

    try:
        summary = get_coverage_summary(db, venue=venue)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiResponse(code=0, message="获取覆盖率汇总成功", data=summary)


@router.get("/task/{task_id}", response_model=ApiResponse)
def get_task_status(task_id: str):
    """查询任务状态

    Args:
        task_id: 任务ID

    Returns:
        ApiResponse: 包含任务状态和进度的响应
    """
    try:
        data_service = DataService()
        result = data_service.get_task_status(task_id)

        if result["success"]:
            return ApiResponse(code=0, message=result["message"], data=result["task_info"])
        else:
            return ApiResponse(code=1, message=result["message"], data={"task_id": result["task_id"]})
    except Exception as e:
        logger.error(f"查询任务状态失败，任务ID: {task_id}, 错误: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/crypto/symbols", response_model=ApiResponse)
def get_crypto_symbols(
    request: Request,
    exchange: str = Query(default="binance", description="交易所名称，如binance、okx等"),
    crypto_type: str | None = Query(default=None, description="加密货币类型，如spot（现货）、future（合约）等"),
    filter: str | None = Query(default=None, description="过滤条件，如'USDT'表示只返回USDT交易对"),
    quote: str | None = Query(
        default=None,
        description="计价货币，如BTC；传all表示不限计价货币（数据管理页按计价货币前端筛选用），不传则沿用系统配置计价货币",
    ),
    limit: int | None = Query(default=100, description="返回数量限制"),
    offset: int | None = Query(default=0, description="返回偏移量"),
):
    """获取加密货币对列表

    Args:
        request: FastAPI请求对象，用于访问应用实例
        exchange: 交易所名称，如binance、okx等
        crypto_type: 加密货币类型，如spot（现货）、future（合约）等
        filter: 过滤条件，如'USDT'表示只返回USDT交易对
        quote: 计价货币。不传 = 沿用系统配置；all = 不限；BTC 等具体值 = 只返回该计价货币
        limit: 返回数量限制
        offset: 返回偏移量

    Returns:
        ApiResponse: 包含货币对列表的响应
    """
    try:
        data_service = DataService()
        configs = request.app.state.configs
        result = data_service.get_crypto_symbols(exchange, filter, limit, offset, configs, crypto_type, quote)

        if result["success"]:
            return ApiResponse(code=0, message=result["message"], data=result["response_data"])
        else:
            return ApiResponse(
                code=1,
                message=result["message"],
                data={"error": result["error"], "exchange": result["exchange"]},
            )
    except Exception as e:
        logger.error(f"获取加密货币对列表失败: {e}")
        logger.exception(e)
        # 返回友好的错误信息给客户端
        return ApiResponse(
            code=1,
            message="获取加密货币对列表失败，请检查参数或稍后重试",
            data={"error": str(e), "exchange": exchange},
        )


@router.get("/tasks", response_model=ApiResponse)
def get_all_tasks(
    page: int = Query(1, ge=1, description="当前页码"),
    page_size: int = Query(10, ge=1, le=100, description="每页数量"),
    task_type: str | None = Query(None, description="任务类型"),
    status: str | None = Query(None, description="任务状态"),
    start_time: str | None = Query(None, description="开始时间，格式YYYY-MM-DD HH:MM:SS"),
    end_time: str | None = Query(None, description="结束时间，格式YYYY-MM-DD HH:MM:SS"),
    created_at: str | None = Query(None, description="创建时间，格式YYYY-MM-DD HH:MM:SS"),
    updated_at: str | None = Query(None, description="更新时间，格式YYYY-MM-DD HH:MM:SS"),
    sort_by: str = Query("created_at", description="排序字段"),
    sort_order: str = Query("desc", description="排序顺序，asc或desc"),
    db: Session = Depends(get_db),
):
    """查询所有任务状态，支持分页和过滤

    Args:
        page: 当前页码
        page_size: 每页数量
        task_type: 任务类型过滤
        status: 任务状态过滤
        start_time: 开始时间过滤
        end_time: 结束时间过滤
        created_at: 创建时间过滤
        updated_at: 更新时间过滤
        sort_by: 排序字段
        sort_order: 排序顺序
        db: 数据库会话

    Returns:
        ApiResponse: 包含任务列表和分页信息的响应
    """
    try:
        data_service = DataService(db)
        result = data_service.get_all_tasks(
            page=page,
            page_size=page_size,
            task_type=task_type,
            status=status,
            start_time=start_time,
            end_time=end_time,
            created_at=created_at,
            updated_at=updated_at,
            sort_by=sort_by,
            sort_order=sort_order,
        )

        if result["success"]:
            return ApiResponse(code=0, message=result["message"], data=result["result"])
        else:
            return ApiResponse(code=1, message=result["message"], data={})
    except Exception as e:
        logger.error(f"查询任务列表失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/klines", response_model=ApiResponse)
def get_klines(
    symbol: str = Query(..., description="交易商标识"),
    interval: str = Query(..., description="时间周期，如5m、10m、1H、D等"),
    market_type: str = Query(
        "crypto",
        description="市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）",
    ),
    crypto_type: str | None = Query(
        "spot",
        description="加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）",
    ),
    venue: str | None = Query(
        None,
        description="交易所/市场，crypto 如 BINANCE/OKX；stock 的 cn_a/us 与期货的 CFFEX 等由完整 symbol 后缀决定",
    ),
    start_time: str | int | None = Query(
        None, description="开始时间，格式YYYY-MM-DD HH:MM:SS 或毫秒时间戳（行情回放用毫秒）"
    ),
    end_time: str | int | None = Query(None, description="结束时间，格式YYYY-MM-DD HH:MM:SS 或毫秒时间戳"),
    limit: int | None = Query(5000, ge=1, le=10000, description="返回数据条数，默认5000条"),
    order: str = Query(
        "desc",
        pattern="^(asc|desc)$",
        description="取数方向：asc=时间窗口内从最早端取limit条（行情回放分块用），desc=从最新端取（默认）；返回恒为升序",
    ),
):
    """获取K线数据

    从本地 parquet 读取指定交易对和周期的K线数据（加密/股票已统一 parquet）。
    时间参数非法（既不是毫秒时间戳也不是 YYYY-MM-DD HH:MM:SS）时返回 400，不再静默忽略。

    Args:
        symbol: 交易商标识
        interval: 时间周期，如5m、10m、1H、D等
        market_type: 市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）
        crypto_type: 加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）
        venue: 交易所/市场；crypto 显式按 Venue 取数，不与旧布局混读
        start_time: 开始时间，格式YYYY-MM-DD HH:MM:SS 或毫秒时间戳
        end_time: 结束时间，格式YYYY-MM-DD HH:MM:SS 或毫秒时间戳
        limit: 返回数据条数，默认5000条
        order: 取数方向，asc=从窗口最早端取，desc=从最新端取（默认）

    Returns:
        ApiResponse: 包含K线数据的响应
    """
    try:
        # 验证市场类型参数
        valid_market_types = ["stock", "futures", "crypto"]
        if market_type not in valid_market_types:
            raise HTTPException(
                status_code=400,
                detail=f"无效的市场类型: {market_type}，可选值：{', '.join(valid_market_types)}",
            )

        # 验证加密货币类型参数
        if market_type == "crypto":
            valid_crypto_types = ["spot", "future"]
            if crypto_type not in valid_crypto_types:
                raise HTTPException(
                    status_code=400,
                    detail=f"无效的加密货币类型: {crypto_type}，可选值：{', '.join(valid_crypto_types)}",
                )

        # 时间参数预校验：非法格式立即 400（与 parquet 服务共用同一解析器）
        for field_label, field_value in (("开始时间", start_time), ("结束时间", end_time)):
            if field_value:
                try:
                    parse_kline_time_bound_ns(field_value, field_label)
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e)) from e

        from ..services.kline_parquet_service import get_kline_data as get_parquet_kline_data

        result = get_parquet_kline_data(
            symbol=symbol,
            interval=interval,
            market_type=market_type,
            crypto_type=crypto_type,
            venue=venue,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            order=order,
        )

        if result["success"]:
            return ApiResponse(code=0, message=result["message"], data=result["kline_data"])
        else:
            return ApiResponse(code=1, message=result["message"], data=[])
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取K线数据失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/products", response_model=ApiResponse)
def get_products(
    market_type: str = Query(
        "crypto",
        description="市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）",
    ),
    crypto_type: str | None = Query(
        "spot",
        description="加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）",
    ),
    exchange: str | None = Query(None, description="交易商名称"),
    filter: str | None = Query(None, description="过滤条件"),
    limit: int | None = Query(100, ge=1, le=10000, description="返回数量限制，默认100条"),
    offset: int | None = Query(0, ge=0, description="返回偏移量，默认0"),
    db: Session = Depends(get_db),
):
    """获取商品列表

    根据市场类型和交易商获取商品列表数据

    Args:
        market_type: 市场类型，可选值：stock（股票）、futures（期货）、crypto（加密货币）
        crypto_type: 加密货币类型，当market_type为crypto时有效，可选值：spot（现货）、future（合约）
        exchange: 交易商名称
        filter: 过滤条件
        limit: 返回数量限制，默认100条
        offset: 返回偏移量，默认0
        db: 数据库会话

    Returns:
        ApiResponse: 包含商品列表的响应
    """
    try:
        # 验证市场类型参数
        valid_market_types = ["stock", "futures", "crypto"]
        if market_type not in valid_market_types:
            raise HTTPException(
                status_code=400,
                detail=f"无效的市场类型: {market_type}，可选值：{', '.join(valid_market_types)}",
            )

        # 验证加密货币类型参数
        if market_type == "crypto":
            valid_crypto_types = ["spot", "future"]
            if crypto_type not in valid_crypto_types:
                raise HTTPException(
                    status_code=400,
                    detail=f"无效的加密货币类型: {crypto_type}，可选值：{', '.join(valid_crypto_types)}",
                )

        data_service = DataService(db)
        result = data_service.get_product_list(
            market_type=market_type,
            crypto_type=crypto_type,
            exchange=exchange,
            filter=filter,
            limit=limit,
            offset=offset,
        )

        if result["success"]:
            return ApiResponse(
                code=0,
                message=result["message"],
                data={"products": result["products"], "total": result["total"]},
            )
        else:
            return ApiResponse(code=1, message=result["message"], data={"products": [], "total": 0})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取商品列表失败: {e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/tasks/{task_id}", response_model=ApiResponse)
def delete_task(task_id: str = Path(..., description="任务ID"), db: Session = Depends(get_db)):
    """删除采集任务记录（仅删除执行历史，不影响已采集的数据）

    Args:
        task_id: 要删除的任务 ID
        db: 数据库会话

    Returns:
        ApiResponse: 删除结果
    """
    from ..db import crud

    ok = crud.delete_task(db, task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在或已删除")

    return ApiResponse(code=0, message="删除任务成功", data={"task_id": task_id})


@router.get("/tasks/{task_id}/details", response_model=ApiResponse)
def get_task_details(task_id: str = Path(..., description="任务ID"), db: Session = Depends(get_db)):
    """获取任务的子任务详情列表

    Args:
        task_id: 任务ID
        db: 数据库会话

    Returns:
        ApiResponse: 包含子任务详情列表的响应
    """
    try:
        from ..db.models import TaskDetailBusiness

        # 从数据库获取任务明细
        details = TaskDetailBusiness.get_by_task_id(task_id)

        # 转换为前端需要的格式
        task_details = [
            {
                "task_key": f"{d['interval']}:{d['symbol']}",
                "symbol": d["symbol"],
                "interval": d["interval"],
                "percentage": d["percentage"],
                "status": d["status_text"],
                "completed": d["completed"],
                "total": d["total"],
                "failed": d["failed"],
            }
            for d in details
        ]

        return ApiResponse(
            code=0,
            message="获取任务详情成功",
            data={
                "task_id": task_id,
                "details": task_details,
                "total": len(task_details),
            },
        )
    except Exception as e:
        logger.error(f"获取任务详情失败: task_id={task_id}, error={e}")
        logger.exception(e)
        raise HTTPException(status_code=500, detail=str(e))
