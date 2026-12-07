"""A 股市场数据 API：日线下载入口。

路由层只做参数接收与 service 调用；业务校验在 service，错误映射为
可读的 HTTP 状态（非法标的/区间 400，上游数据源失败 502）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from collector.db.database import get_db
from common.schemas import ApiResponse
from market.cn_a.akshare_provider import CnAKlineFetchError
from market.cn_a.service import download_cn_a_daily

router = APIRouter(prefix="/api/v1/market/cn-a", tags=["cn-a-market"])


class CnADailyDownloadRequest(BaseModel):
    """A 股日线下载请求（只接受完整标的 ID 与 YYYY-MM-DD 区间）。"""

    instrument_id: str = Field(..., description="完整标的 ID，如 600000.XSHG（仅沪深主板）", examples=["600000.XSHG"])
    start_date: str = Field(..., description="开始日期 YYYY-MM-DD（含）", examples=["2025-12-01"])
    end_date: str = Field(..., description="结束日期 YYYY-MM-DD（含）", examples=["2025-12-05"])


@router.post(
    "/daily-klines/download",
    summary="下载 A 股日线（AKShare 腾讯源，raw 不复权）",
    description="按完整标的 ID 下载沪深主板日线并幂等入库；支持科创板/创业板/北交所之外的普通 A 股。"
    "重复下载同一区间不产生重复行，不同来源/场所的数据互不覆盖。",
    response_model=ApiResponse,
)
def download_cn_a_daily_route(request: CnADailyDownloadRequest, db: Session = Depends(get_db)) -> ApiResponse:
    try:
        result = download_cn_a_daily(db, request.instrument_id, request.start_date, request.end_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CnAKlineFetchError as exc:
        # 上游数据源失败如实暴露为 502，不降级为“成功但无数据”
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ApiResponse(code=0, message="下载完成", data=result)
