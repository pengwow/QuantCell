"""标的目录 API：/api/v1/data/instruments。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db.database import get_db
from ..schemas import ApiResponse
from ..services.instrument_service import get_instrument, list_futures_products, list_instruments

router = APIRouter(prefix="/data/instruments", tags=["data-instruments"])

_ASSET_CLASSES = {"crypto", "stock", "futures"}
_STATUSES = {"active", "suspended", "delisted"}
#: 股票市场取值（与 /data/instruments 的 market 参数一致）
_STOCK_MARKETS = {"cn_a", "us"}


@router.get("", response_model=ApiResponse)
def list_instrument_catalog(
    asset_class: str | None = Query(None, description="crypto / stock / futures；不传则跨资产查公共列"),
    venue: str | None = Query(None, description="交易所，如 BINANCE / XSHG / CFFEX"),
    status: str | None = Query(None, description="active / suspended / delisted"),
    q: str | None = Query(None, description="代码或名称模糊搜索"),
    instrument_class: str | None = Query(None, description="spot / swap / equity / futures"),
    board: str | None = Query(None, description="股票板块；仅 asset_class=stock"),
    product: str | None = Query(None, description="期货品种（underlying）；仅 asset_class=futures"),
    quote: str | None = Query(None, description="加密计价币；仅 asset_class=crypto"),
    instrument_ids: str | None = Query(None, description="逗号分隔的 instrument_id 白名单（自选组过滤）"),
    market: str | None = Query(None, description="股票市场 cn_a / us；仅 asset_class=stock"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    if asset_class is not None and asset_class not in _ASSET_CLASSES:
        raise HTTPException(status_code=400, detail=f"无效的 asset_class: {asset_class}")
    if status is not None and status not in _STATUSES:
        raise HTTPException(status_code=400, detail=f"无效的 status: {status}")
    if board and asset_class != "stock":
        raise HTTPException(status_code=400, detail="board 过滤必须带 asset_class=stock")
    if product and asset_class != "futures":
        raise HTTPException(status_code=400, detail="product 过滤必须带 asset_class=futures")
    if quote and asset_class != "crypto":
        raise HTTPException(status_code=400, detail="quote 过滤必须带 asset_class=crypto")
    if market and asset_class != "stock":
        raise HTTPException(status_code=400, detail="market 过滤必须带 asset_class=stock")
    if market and market not in _STOCK_MARKETS:
        raise HTTPException(status_code=400, detail=f"无效的 market: {market}")

    items, total = list_instruments(
        db,
        asset_class=asset_class,
        venue=venue,
        status=status,
        q=q,
        instrument_class=instrument_class,
        board=board,
        product=product,
        quote=quote,
        instrument_ids=[value for value in instrument_ids.split(",") if value] if instrument_ids else None,
        limit=limit,
        offset=offset,
        market=market,
    )
    return ApiResponse(code=0, message="获取标的目录成功", data={"items": items, "total": total})


@router.get("/products", response_model=ApiResponse)
def list_futures_product_options(db: Session = Depends(get_db)):
    """期货品种筛选选项（按交易所 + 品种代码聚合，带中文品种名；只统计在挂合约）。"""
    return ApiResponse(
        code=0,
        message="获取期货品种成功",
        data={"items": list_futures_products(db)},
    )


@router.get("/{instrument_id}", response_model=ApiResponse)
def get_instrument_detail(instrument_id: str, db: Session = Depends(get_db)):
    try:
        item = get_instrument(db, instrument_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"非法 instrument_id: {exc}") from exc
    if item is None:
        raise HTTPException(status_code=404, detail=f"标的不存在: {instrument_id}")
    return ApiResponse(code=0, message="获取标的详情成功", data=item)
