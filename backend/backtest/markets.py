"""回测市场能力与资产类别推导（单一真相）。

前端通过 `GET /api/v1/backtest/capabilities` 读取这里的常量渲染表单；
schema / routes / engine 用 `resolve_selection()` 推导并校验
`asset_class + venue + instrument_ids`。禁止在业务层再写
`trading_mode=futures` 之类的资产类别分支。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

AssetClass = Literal["crypto", "stock", "futures"]
InstrumentClass = Literal["spot", "swap", "equity", "futures"]

CRYPTO_VENUES: tuple[str, ...] = ("BINANCE", "OKX")
STOCK_VENUES: tuple[str, ...] = ("XSHG", "XSHE")
FUTURES_VENUES: tuple[str, ...] = ("CFFEX", "SHFE", "DCE", "CZCE", "INE")

CRYPTO_INTERVALS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")
STOCK_INTERVALS: tuple[str, ...] = ("1d",)

ASSET_CLASS_LABELS = {
    "crypto": "加密",
    "stock": "股票",
    "futures": "期货",
}


class MarketSelectionError(ValueError):
    """资产类别 / Venue / 标的组合不合法；路由层转 400。"""


@dataclass(frozen=True, slots=True)
class ResolvedSelection:
    asset_class: AssetClass
    venue: str
    instrument_class: InstrumentClass
    instrument_ids: tuple[str, ...]
    currency: str
    settle: str | None = None


def get_capabilities() -> dict[str, Any]:
    """返回回测发起能力描述符；FU 明确 disabled，不伪造已接入。"""
    return {
        "asset_classes": [
            {
                "key": "crypto",
                "label": ASSET_CLASS_LABELS["crypto"],
                "status": "ready",
                "venues": list(CRYPTO_VENUES),
                "instrument_classes": [
                    {
                        "key": "spot",
                        "intervals": list(CRYPTO_INTERVALS),
                        "capital_modes": ["per_symbol", "shared"],
                        "currency": "USDT",
                        "supports_margin": False,
                    },
                    {
                        "key": "swap",
                        "intervals": list(CRYPTO_INTERVALS),
                        "capital_modes": ["per_symbol", "shared"],
                        "currency": "USDT",
                        "supports_margin": True,
                        "settle": "usd_margin",
                    },
                ],
            },
            {
                "key": "stock",
                "label": ASSET_CLASS_LABELS["stock"],
                "status": "ready",
                "venues": list(STOCK_VENUES),
                "instrument_classes": [
                    {
                        "key": "equity",
                        "intervals": list(STOCK_INTERVALS),
                        "capital_modes": ["per_symbol"],
                        "currency": "CNY",
                        "supports_margin": False,
                        "requires_active_spec": True,
                    }
                ],
            },
            {
                "key": "futures",
                "label": ASSET_CLASS_LABELS["futures"],
                "status": "disabled",
                "disabled_reason": "futures_backtest_not_ready",
                "venues": list(FUTURES_VENUES),
                "instrument_classes": [
                    {
                        "key": "futures",
                        "intervals": ["1d"],
                        "capital_modes": ["per_symbol"],
                        "currency": "CNY",
                        "supports_margin": True,
                        "requires_daily_settlement": True,
                    }
                ],
            },
        ]
    }


def _is_crypto_swap(instrument_id: str) -> bool:
    return instrument_id.upper().rsplit(".", 1)[0].endswith("-PERP")


def infer_asset_class(venue: str) -> AssetClass:
    """按 Venue 推导资产类别；未知 Venue 明确拒绝，不默认 crypto。"""
    normalized = str(venue or "").strip().upper()
    if normalized in STOCK_VENUES:
        return "stock"
    if normalized in FUTURES_VENUES:
        return "futures"
    if normalized in CRYPTO_VENUES:
        return "crypto"
    raise MarketSelectionError(f"无法从 venue={venue!r} 推导资产类别")


def resolve_selection(
    asset_class: str,
    venue: str,
    instrument_ids: list[str] | tuple[str, ...],
) -> ResolvedSelection:
    """校验并推导资产类别/合约类别/币种；不查行情是否存在。

    - 只做静态市场边界校验；股票 active 规格由 route 层再查 DB。
    - 同一批标的必须同 Venue、同合约类别。
    """
    from instrument_ids import InstrumentId

    asset = str(asset_class or "").strip().lower()
    normalized_venue = str(venue or "").strip().upper()
    if asset not in {"crypto", "stock", "futures"}:
        raise MarketSelectionError(f"不支持的资产类别: {asset_class!r}，可选 crypto/stock/futures")
    if not normalized_venue:
        raise MarketSelectionError("venue 不能为空")
    if asset == "futures":
        raise MarketSelectionError("期货回测尚未接入：缺期货 K 线与每日盯市，暂不能发起回测")

    venues = CRYPTO_VENUES if asset == "crypto" else STOCK_VENUES
    if normalized_venue not in venues:
        raise MarketSelectionError(f"{asset} 不支持 venue={normalized_venue}，可选 {', '.join(venues)}")
    if not instrument_ids:
        raise MarketSelectionError("instrument_ids 不能为空")

    parsed = [InstrumentId(value) for value in instrument_ids]
    wrong_venue = [str(item) for item in parsed if item.venue != normalized_venue]
    if wrong_venue:
        raise MarketSelectionError(f"标的 {wrong_venue} 的 venue 与请求 venue={normalized_venue} 不一致")

    if asset == "crypto":
        classes = {"swap" if _is_crypto_swap(str(item)) else "spot" for item in parsed}
        if len(classes) != 1:
            raise MarketSelectionError("同一批加密标的不允许混合现货与永续，请分两次回测")
        instrument_class = classes.pop()
        return ResolvedSelection(
            asset_class="crypto",
            venue=normalized_venue,
            instrument_class=instrument_class,  # type: ignore[arg-type]
            instrument_ids=tuple(str(item) for item in parsed),
            currency="USDT",
            settle="usd_margin" if instrument_class == "swap" else None,
        )

    # stock：main board / venue / 代码段由 cn_a_share_spec 统一校验
    from market.cn_a.share import cn_a_share_spec

    for item in parsed:
        try:
            cn_a_share_spec(str(item))
        except ValueError as exc:
            raise MarketSelectionError(str(exc)) from exc
    return ResolvedSelection(
        asset_class="stock",
        venue=normalized_venue,
        instrument_class="equity",
        instrument_ids=tuple(str(item) for item in parsed),
        currency="CNY",
    )
