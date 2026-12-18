"""数据管理「行情标的」页报价补充 API：A 股（cn_a）+ 期货。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from ..schemas import ApiResponse
from ..services.quote_service import get_futures_quotes, get_stock_quotes

router = APIRouter(prefix="/data", tags=["data-quotes"])

#: 当前页最多 96 个标的；上限放宽到 200，超限直接 400 不放大外部请求
_MAX_IDS = 200


def _parse_ids(instrument_ids: str) -> list[str]:
    ids = list(dict.fromkeys(value.strip() for value in instrument_ids.split(",") if value.strip()))
    if len(ids) > _MAX_IDS:
        raise HTTPException(status_code=400, detail=f"一次最多查询 {_MAX_IDS} 个标的")
    return ids


@router.get("/stock/quotes", response_model=ApiResponse)
def list_stock_quotes(
    market: str = Query("cn_a", description="股票市场 cn_a / us；当前仅 cn_a 接入报价"),
    instrument_ids: str = Query(..., description="逗号分隔的完整标的 ID（一次最多 200 个）"),
):
    """A 股当前页最新价 / 涨跌幅 / 成交额（新浪全市场快照，60s 缓存）；美股返回空。"""
    try:
        data = get_stock_quotes(market, _parse_ids(instrument_ids))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiResponse(code=0, message="获取股票行情成功", data=data)


@router.get("/futures/quotes", response_model=ApiResponse)
def list_futures_quotes(
    instrument_ids: str = Query(..., description="逗号分隔的完整合约 ID（如 RB2701.SHFE，一次最多 200 个）"),
):
    """期货当前页最新价 / 涨跌幅（较上日结算价）/ 成交量 / 持仓量（CTP 快照，60s 缓存）。"""
    try:
        data = get_futures_quotes(_parse_ids(instrument_ids))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ApiResponse(code=0, message="获取期货行情成功", data=data)
