"""美股日线下载 API。路由只接参数调 service，错误映射 HTTP。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from collector.db.database import get_db
from common.schemas import ApiResponse
from market.us.provider import UsKlineFetchError
from market.us.service import download_us_daily

router = APIRouter(prefix="/api/v1/market/us", tags=["us-market"])


class UsDailyDownloadRequest(BaseModel):
    instrument_id: str = Field(..., description="完整标的 ID，如 AAPL.XNAS（XNYS/XNAS）", examples=["AAPL.XNAS"])
    start_date: str = Field(..., description="开始日期 YYYY-MM-DD", examples=["2025-12-01"])
    end_date: str = Field(..., description="结束日期 YYYY-MM-DD", examples=["2025-12-05"])


@router.post(
    "/daily-klines/download",
    summary="下载美股日线（新浪 qfq 前复权）",
    description="按完整标的 ID 下载 XNYS/XNAS 日线并幂等入库；qfq 含拆股/分红，近似总回报口径。",
    response_model=ApiResponse,
)
def download_us_daily_route(request: UsDailyDownloadRequest, db: Session = Depends(get_db)) -> ApiResponse:
    try:
        result = download_us_daily(db, request.instrument_id, request.start_date, request.end_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UsKlineFetchError as exc:
        # 上游数据源失败如实暴露为 502，不降级为“成功但无数据”
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ApiResponse(code=0, message="下载完成", data=result)
