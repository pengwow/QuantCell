"""CFFEX IF 官方日线下载 API；路由只做参数校验与 HTTP 错误映射。"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from collector.db.database import get_db
from common.schemas import ApiResponse
from market.cffex_if.provider import CffexDataError
from market.cffex_if.service import download_cffex_if_daily

router = APIRouter(prefix="/api/v1/market/cffex-if", tags=["cffex-if-market"])


class CffexIfDailyDownloadRequest(BaseModel):
    instrument_id: str = Field(..., examples=["IF2512.CFFEX"], description="完整 IF 合约 ID")
    start_date: str = Field(..., examples=["2025-12-01"], description="自然日开始日期 YYYY-MM-DD")
    end_date: str = Field(..., examples=["2025-12-01"], description="自然日结束日期 YYYY-MM-DD")

    @model_validator(mode="after")
    def validate_range(self):
        try:
            start = date.fromisoformat(self.start_date)
            end = date.fromisoformat(self.end_date)
        except ValueError as exc:
            raise ValueError("start_date/end_date 必须为 YYYY-MM-DD") from exc
        if start > end:
            raise ValueError("结束日期不能早于开始日期")
        return self


@router.post(
    "/daily-klines/download",
    response_model=ApiResponse,
    summary="下载 CFFEX IF 官方日线",
    description=(
        "按交易日获取 CFFEX 官方 OHLC、结算价、前结算价、持仓量、成交量和成交额；"
        "成交额单位为万元。重复下载按交易日幂等合并，修正值可覆盖。"
    ),
)
def download_cffex_if_daily_route(
    request: CffexIfDailyDownloadRequest,
    db: Session = Depends(get_db),
) -> ApiResponse:
    try:
        result = download_cffex_if_daily(db, request.instrument_id, request.start_date, request.end_date)
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CffexDataError as exc:
        db.rollback()
        # 上游/解析失败统一 502；身份、日期和生命周期错误在上面的 ValueError 分支为 400。
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise
    return ApiResponse(code=0, message="下载完成", data=result)
