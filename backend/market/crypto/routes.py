"""市场数据补充接口。所有响应统一 {code, message, data} 信封。

信封为什么内嵌 _ok 而不 import main：main.py 是应用组装入口，
路由模块反向 import main 会形成模块依赖倒置（main → routes → main 循环）；
common.schemas.ApiResponse 虽是统一模型但额外带服务端 timestamp 字段，
本组契约（前端已按三键解析）固定为 {code, message, data}，故内嵌同构 helper。
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from market.crypto import service
from utils.logger import LogType, get_logger

router = APIRouter(prefix="/api/v1/marketdata", tags=["marketdata"])
logger = get_logger(__name__, LogType.APPLICATION)


def _ok(data: Any) -> dict:
    # 与 main.py 的统一响应信封 {code, message, data} 字段完全一致（见模块 docstring）
    return {"code": 0, "message": "success", "data": data}


@router.get(
    "/depth",
    summary="现货订单簿快照",
    description="直接回源 binance 现货 /api/v3/depth，作为图表页订单簿面板 WS 推送前的初始兜底数据。",
)
async def get_depth(
    symbol: str = Query(..., min_length=4, max_length=30, description="交易对，如 BTCUSDT"),
    limit: int = Query(20, ge=5, le=50, description="盘口档位数量"),
):
    try:
        return _ok(await service.fetch_depth_snapshot(symbol, limit))
    except Exception as exc:  # 回源失败统一 502，前端降级展示「暂无数据」
        logger.warning(f"订单簿快照回源失败 symbol={symbol} limit={limit}: {exc}")
        raise HTTPException(status_code=502, detail=f"获取订单簿快照失败: {exc}") from exc


@router.get(
    "/oi/history",
    summary="永续未平仓合约(OI)历史",
    description="币安 USDT-M 永续聚合 OI（sumOpenInterestValue，USD 口径）；历史仅近 30 天，现货品种返回空数组。",
)
async def get_oi_history(
    symbol: str = Query(..., min_length=4, max_length=30, description="交易对，如 BTCUSDT"),
    interval: str = Query("5m", description="K 线粒度 5m..1d，接口不支持的间隔回源按 1h 兜底"),
    limit: int = Query(96, ge=1, le=96, description="返回点数上限"),
):
    try:
        return _ok(await service.fetch_oi_history(symbol, interval, limit))
    except Exception as exc:
        logger.warning(f"OI 历史回源失败 symbol={symbol} interval={interval} limit={limit}: {exc}")
        raise HTTPException(status_code=502, detail=f"获取 OI 历史失败: {exc}") from exc


@router.get(
    "/funding/history",
    summary="永续资金费率历史",
    description="币安 USDT-M 永续资金费率（固定 8h 结算，无 interval 参数），近 14 天窗口内按 limit 截取。",
)
async def get_funding_history(
    symbol: str = Query(..., min_length=4, max_length=30, description="交易对，如 BTCUSDT"),
    limit: int = Query(42, ge=1, le=42, description="返回点数上限（8h 结算，14 天共 42 点）"),
):
    try:
        return _ok(await service.fetch_funding_history(symbol, limit))
    except Exception as exc:
        logger.warning(f"资金费率历史回源失败 symbol={symbol} limit={limit}: {exc}")
        raise HTTPException(status_code=502, detail=f"获取资金费率历史失败: {exc}") from exc


@router.get(
    "/price",
    summary="获取实时最新价",
    description=(
        "回源 binance 公共 ticker（spot/margin→api.binance.com，futures→fapi.binance.com）"
        "取实时最新价，供价格计划参考价自动预览。30s 微缓存只缓存成功结果；"
        "交易所不可达返回 502 如实暴露，不做本地数据降级。"
    ),
)
async def get_latest_price(
    symbol: str = Query(..., min_length=4, max_length=30, description="交易对，如 BTCUSDT 或 BTC/USDT"),
    market_type: str = Query("spot", description="市场类型：spot / margin / futures"),
    exchange: str = Query("binance", description="交易所，当前仅支持 binance"),
) -> dict:
    try:
        data = await service.fetch_latest_price(symbol, market_type, exchange)
    except service.UnsupportedExchangeError as exc:
        # 未支持的交易所/市场类型是调用方参数问题，400 让前端如实展示
        raise HTTPException(status_code=400, detail={"code": "unsupported_exchange", "message": str(exc)}) from exc
    except Exception as exc:
        # 交易所不可达就是策略上线前要暴露的问题，502 如实上报，不做本地降级
        raise HTTPException(
            status_code=502,
            detail={"code": "exchange_unreachable", "message": f"获取实时价格失败: {exc}"},
        ) from exc
    return _ok(data)


@router.get(
    "/klines",
    summary="真实K线回源（价格计划预览用）",
    description=(
        "币安公共 REST 直连（spot/margin→api.binance.com，futures→fapi.binance.com），无缓存。"
        "interval 白名单 1m/5m/15m/1h/4h/1d，limit 1-500 缺省 120。"
    ),
)
async def get_recent_klines(
    symbol: str = Query(..., min_length=4, max_length=30, description="交易对，如 BTCUSDT 或 BTC/USDT"),
    market_type: str = Query("spot", description="市场类型：spot / margin / futures"),
    exchange: str = Query("binance", description="交易所，当前仅支持 binance"),
    interval: str = Query("15m", description="K线周期：1m/5m/15m/1h/4h/1d"),
    limit: int | None = Query(None, ge=1, le=500, description="返回根数，缺省 120"),
) -> dict:
    """K线序列 [{ts,open,high,low,close,volume}]（ts 毫秒、时间升序）。错误契约同 /price：
    不支持的交易所/市场类型 → 400；周期非法 → 422；回源失败 → 502 exchange_unreachable。"""
    try:
        data = await service.fetch_recent_klines(symbol, market_type, exchange, interval, limit)
    except service.UnsupportedExchangeError as exc:
        # 未支持的交易所/市场类型是调用方参数问题，400 让前端如实展示
        raise HTTPException(status_code=400, detail={"code": "unsupported_exchange", "message": str(exc)}) from exc
    except ValueError as exc:
        # interval 白名单越界同样是参数问题，422 与 FastAPI 校验错误状态码对齐
        raise HTTPException(status_code=422, detail={"code": "invalid_interval", "message": str(exc)}) from exc
    except Exception as exc:
        # 交易所不可达如实上报 502，不做本地降级
        raise HTTPException(
            status_code=502,
            detail={"code": "exchange_unreachable", "message": f"获取K线数据失败: {exc}"},
        ) from exc
    return _ok(data)
