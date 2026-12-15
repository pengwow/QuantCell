"""市场目录：资产类别、Venue、instrument class 的单一事实来源。

这里只描述市场本身（币种、结算、周期、是否要求 active spec），不描述某个
功能是否可用；功能可用性见 ``markets.capabilities``。

``instrument_id`` 的第一段是 instrument code，不是新的统一身份名。交易所
原始代码统一叫 ``raw_symbol``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

AssetClass = Literal["crypto", "stock", "futures"]
InstrumentClass = Literal["spot", "swap", "equity", "futures"]

ASSET_CLASS_LABELS: dict[str, str] = {
    "crypto": "加密",
    "stock": "股票",
    "futures": "期货",
}

CRYPTO_VENUES: tuple[str, ...] = ("BINANCE", "OKX")
STOCK_VENUES: tuple[str, ...] = ("XSHG", "XSHE", "BJSE", "XNYS", "XNAS")
FUTURES_VENUES: tuple[str, ...] = ("CFFEX", "SHFE", "DCE", "CZCE", "INE", "GFEX")

VENUE_LABELS: dict[str, str] = {
    "BINANCE": "Binance",
    "OKX": "OKX",
    "XSHG": "上海证券交易所",
    "XSHE": "深圳证券交易所",
    "BJSE": "北京证券交易所",
    "XNYS": "纽约证券交易所",
    "XNAS": "纳斯达克",
    "CFFEX": "中国金融期货交易所",
    "SHFE": "上海期货交易所",
    "DCE": "大连商品交易所",
    "CZCE": "郑州商品交易所",
    "INE": "上海国际能源交易中心",
    "GFEX": "广州期货交易所",
}

CRYPTO_INTERVALS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")
STOCK_INTERVALS: tuple[str, ...] = ("1d",)
FUTURES_INTERVALS: tuple[str, ...] = ("1d",)


class MarketSelectionError(ValueError):
    """市场组合不合法；路由层转 400。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class VenueSpec:
    key: str
    label: str


@dataclass(frozen=True, slots=True)
class InstrumentClassSpec:
    key: InstrumentClass
    label: str
    currency: str
    intervals: tuple[str, ...]
    supports_margin: bool = False
    settle: str | None = None
    requires_active_spec: bool = False
    requires_daily_settlement: bool = False


@dataclass(frozen=True, slots=True)
class AssetClassSpec:
    key: AssetClass
    label: str
    venues: tuple[VenueSpec, ...]
    instrument_classes: tuple[InstrumentClassSpec, ...]


def _venues(keys: tuple[str, ...]) -> tuple[VenueSpec, ...]:
    return tuple(VenueSpec(key=key, label=VENUE_LABELS[key]) for key in keys)


ASSET_CLASSES: tuple[AssetClassSpec, ...] = (
    AssetClassSpec(
        key="crypto",
        label=ASSET_CLASS_LABELS["crypto"],
        venues=_venues(CRYPTO_VENUES),
        instrument_classes=(
            InstrumentClassSpec(
                key="spot",
                label="现货",
                currency="USDT",
                intervals=CRYPTO_INTERVALS,
            ),
            InstrumentClassSpec(
                key="swap",
                label="永续",
                currency="USDT",
                intervals=CRYPTO_INTERVALS,
                supports_margin=True,
                settle="usd_margin",
            ),
        ),
    ),
    AssetClassSpec(
        key="stock",
        label=ASSET_CLASS_LABELS["stock"],
        venues=_venues(STOCK_VENUES),
        instrument_classes=(
            InstrumentClassSpec(
                key="equity",
                label="股票",
                currency="CNY",
                intervals=STOCK_INTERVALS,
                requires_active_spec=True,
            ),
        ),
    ),
    AssetClassSpec(
        key="futures",
        label=ASSET_CLASS_LABELS["futures"],
        venues=_venues(FUTURES_VENUES),
        instrument_classes=(
            InstrumentClassSpec(
                key="futures",
                label="期货",
                currency="CNY",
                intervals=FUTURES_INTERVALS,
                supports_margin=True,
                requires_daily_settlement=True,
            ),
        ),
    ),
)

#: venue 计价币种覆盖：stock 的 instrument_class 默认 CNY，美股两所是 USD
VENUE_CURRENCY: dict[str, str] = {"XNYS": "USD", "XNAS": "USD"}

_ASSET_BY_KEY: dict[str, AssetClassSpec] = {spec.key: spec for spec in ASSET_CLASSES}

ALL_VENUES: dict[str, AssetClass] = {venue.key: spec.key for spec in ASSET_CLASSES for venue in spec.venues}


def asset_class_spec(asset_class: str) -> AssetClassSpec:
    spec = _ASSET_BY_KEY.get(str(asset_class or "").strip().lower())
    if spec is None:
        raise MarketSelectionError(
            "unknown_asset_class",
            f"不支持的资产类别: {asset_class!r}，可选 {', '.join(_ASSET_BY_KEY)}",
        )
    return spec


def instrument_class_spec(asset_class: str, instrument_class: str) -> InstrumentClassSpec:
    spec = asset_class_spec(asset_class)
    wanted = str(instrument_class or "").strip().lower()
    for item in spec.instrument_classes:
        if item.key == wanted:
            return item
    raise MarketSelectionError(
        "unknown_instrument_class",
        f"{spec.key} 不支持 instrument_class={instrument_class!r}，可选 "
        f"{', '.join(item.key for item in spec.instrument_classes)}",
    )


def infer_asset_class(venue: str) -> AssetClass:
    """按 Venue 推导资产类别；未知 Venue 明确拒绝，不默认 crypto。"""
    normalized = str(venue or "").strip().upper()
    asset = ALL_VENUES.get(normalized)
    if asset is None:
        raise MarketSelectionError(
            "unknown_venue",
            f"无法从 venue={venue!r} 推导资产类别",
        )
    return asset


def get_asset_catalog() -> list[dict[str, Any]]:
    """全局市场事实；不含 feature 状态。

    venue 项带 `currency`：资产级单值时取 instrument_class 的币种，
    美股两所等例外由 VENUE_CURRENCY 覆盖（前端展示用，不影响能力矩阵）。
    """
    return [
        {
            "key": spec.key,
            "label": spec.label,
            "venues": [
                {
                    "key": venue.key,
                    "label": venue.label,
                    "currency": VENUE_CURRENCY.get(venue.key, spec.instrument_classes[0].currency),
                }
                for venue in spec.venues
            ],
            "instrument_classes": [
                {
                    "key": item.key,
                    "label": item.label,
                    "currency": item.currency,
                    "intervals": list(item.intervals),
                    "supports_margin": item.supports_margin,
                    **({"settle": item.settle} if item.settle else {}),
                    **({"requires_active_spec": True} if item.requires_active_spec else {}),
                    **({"requires_daily_settlement": True} if item.requires_daily_settlement else {}),
                }
                for item in spec.instrument_classes
            ],
        }
        for spec in ASSET_CLASSES
    ]
