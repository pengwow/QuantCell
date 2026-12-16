"""商品期货数据门禁：直接复用 CFFEX 的交易日完整性/有效期实现。

期货合约的有效期与结算价口径一致，不按市场复制一套校验逻辑。
"""

from __future__ import annotations

from market.cffex_if.gate import (
    CffexCalendar,
    CffexDataGateError,
    effective_window,
    strict_request_day,
    validate_frame,
)

CnFuturesGateError = CffexDataGateError

__all__ = [
    "CffexCalendar",
    "CnFuturesGateError",
    "effective_window",
    "strict_request_day",
    "validate_frame",
]
