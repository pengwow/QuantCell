"""共享市场目录与功能能力矩阵。"""

from .capabilities import (
    FEATURES,
    Feature,
    ensure_supported,
    get_feature_markets,
)
from .catalog import (
    ASSET_CLASS_LABELS,
    ASSET_CLASSES,
    AssetClass,
    InstrumentClass,
    MarketSelectionError,
    asset_class_spec,
    get_asset_catalog,
    infer_asset_class,
    instrument_class_spec,
)
from .routes import build_catalog_payload, router
from .selection import (
    MarketSelection,
    default_selection,
    instrument_class_for,
    is_supported,
)

__all__ = [
    "ASSET_CLASSES",
    "ASSET_CLASS_LABELS",
    "FEATURES",
    "AssetClass",
    "Feature",
    "InstrumentClass",
    "MarketSelection",
    "MarketSelectionError",
    "asset_class_spec",
    "build_catalog_payload",
    "default_selection",
    "ensure_supported",
    "get_asset_catalog",
    "get_feature_markets",
    "infer_asset_class",
    "instrument_class_for",
    "instrument_class_spec",
    "is_supported",
    "router",
]
