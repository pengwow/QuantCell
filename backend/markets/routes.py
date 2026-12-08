"""共享市场目录 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from common.schemas import ApiResponse

from .capabilities import FEATURE_LABELS, FEATURES, get_feature_markets
from .catalog import get_asset_catalog

router = APIRouter(
    prefix="/api/v1/markets",
    tags=["markets"],
    responses={500: {"description": "内部服务器错误"}},
)

CATALOG_VERSION = 1


def build_catalog_payload() -> dict[str, Any]:
    return {
        "version": CATALOG_VERSION,
        "asset_classes": get_asset_catalog(),
        "features": {
            feature: {
                "label": FEATURE_LABELS[feature],
                "markets": get_feature_markets(feature),
            }
            for feature in FEATURES
        },
    }


@router.get(
    "/catalog",
    response_model=ApiResponse,
    summary="市场目录与功能能力",
    description="一次返回资产类别/Venue/instrument class 事实，以及回测、Worker、研究、Ensemble 的能力矩阵。",
)
def get_market_catalog() -> ApiResponse:
    return ApiResponse(code=0, message="获取市场目录成功", data=build_catalog_payload())
