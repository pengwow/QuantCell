"""美股标的身份与规格。

与 A 股关键差异：ticker 无法推导 venue（AAPL 看不出是 NASDAQ），必须显式
XNYS/XNAS。不做代码段猜测；裸 ticker（无 venue）明确拒绝。
"""

from __future__ import annotations

import re
from decimal import Decimal

from market.base import EquitySpec

US_VENUES: frozenset[str] = frozenset({"XNYS", "XNAS"})
US_SPEC_VERSION = "us_equity.v1"

# ticker：1-5 位大写字母，允许 .B/-B 份额类后缀（BRK.B、BF.B）
_TICKER_RE = re.compile(r"^[A-Z]{1,5}([.-][A-Z]{1,2})?$")


def us_share_spec(value: str) -> EquitySpec:
    """从完整 ID ``TICKER.VENUE`` 构造美股规格；venue 必须显式且 ∈ {XNYS,XNAS}。"""
    text = str(value or "").strip().upper()
    if "." not in text:
        raise ValueError(f"美股标的必须为 TICKER.VENUE（显式 XNYS/XNAS），收到: {value!r}")
    # 用最后一个 . 分隔 venue（ticker 内部可能含 .，如 BRK.B）
    raw, _, venue = text.rpartition(".")
    if venue not in US_VENUES:
        raise ValueError(f"{value!r} 不是美股 venue（需 XNYS/XNAS），收到 {venue!r}")
    if not _TICKER_RE.match(raw):
        raise ValueError(f"美股 ticker 格式非法: {raw!r}（1-5 位字母，可带 .B/-B 份额类）")
    return EquitySpec(
        instrument_id=f"{raw}.{venue}",
        venue=venue,
        raw_symbol=raw,
        market="us",
        currency="USD",
        instrument_class="equity",
        multiplier=Decimal(1),
        lot_size=1,
        price_tick=Decimal("0.01"),
        t_plus_one=False,
        interval="1d",
    )
