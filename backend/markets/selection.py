"""市场选择的纯函数与默认值推导。"""

from __future__ import annotations

from dataclasses import dataclass

from .capabilities import Feature, ensure_supported, get_feature_markets
from .catalog import AssetClass, InstrumentClass, MarketSelectionError


@dataclass(frozen=True, slots=True)
class MarketSelection:
    asset_class: AssetClass
    venue: str
    instrument_class: InstrumentClass


def instrument_class_for(asset_class: str, candle_type: str | None = None) -> InstrumentClass:
    """把资产类别/行情口径映射到 canonical instrument class。"""
    asset = str(asset_class or "").strip().lower()
    if asset == "stock":
        return "equity"
    if asset == "futures":
        return "futures"
    return "swap" if str(candle_type or "").strip().lower() == "future" else "spot"


def is_supported(feature: Feature, selection: MarketSelection) -> bool:
    try:
        ensure_supported(
            feature,
            selection.asset_class,
            selection.venue,
            selection.instrument_class,
        )
    except MarketSelectionError:
        return False
    return True


def default_selection(feature: Feature, asset_class: str) -> MarketSelection | None:
    """该资产类别下只有一个 ready Venue 且只有一个 ready class 时返回它。

    多个候选时不猜；页面应要求用户显式选择。
    """
    normalized = str(asset_class or "").strip().lower()
    ready = [
        item for item in get_feature_markets(feature) if item["asset_class"] == normalized and item["status"] == "ready"
    ]
    if not ready:
        return None
    venues = {item["venue"] for item in ready}
    classes = {item["instrument_class"] for item in ready}
    if len(venues) != 1 or len(classes) != 1:
        return None
    return MarketSelection(
        asset_class=normalized,  # type: ignore[arg-type]
        venue=venues.pop(),
        instrument_class=classes.pop(),  # type: ignore[arg-type]
    )
