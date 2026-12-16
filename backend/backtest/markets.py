"""回测市场适配层。

市场事实与功能能力矩阵已移到 ``backend/markets/``；本模块只保留回测特有的
标的级校验（Venue 一致性、股票 main-board spec、pool 展开后的推导），并
为旧调用方保留 ``get_capabilities`` / ``infer_asset_class`` 兼容入口。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from markets.capabilities import ensure_supported, get_feature_markets
from markets.catalog import (
    CRYPTO_VENUES,
    FUTURES_VENUES,
    STOCK_VENUES,
    AssetClass,
    InstrumentClass,
    MarketSelectionError,
    asset_class_spec,
    get_asset_catalog,
    infer_asset_class,
)

__all__ = [
    "CRYPTO_VENUES",
    "FUTURES_VENUES",
    "STOCK_VENUES",
    "AssetClass",
    "InstrumentClass",
    "MarketSelectionError",
    "ResolvedSelection",
    "get_capabilities",
    "infer_asset_class",
    "resolve_selection",
]


@dataclass(frozen=True, slots=True)
class ResolvedSelection:
    asset_class: AssetClass
    venue: str
    instrument_class: InstrumentClass
    instrument_ids: tuple[str, ...]
    currency: str
    settle: str | None = None
    market: str | None = None


def _is_crypto_swap(instrument_id: str) -> bool:
    return instrument_id.upper().rsplit(".", 1)[0].endswith("-PERP")


def _stock_instrument_classes() -> list[dict[str, Any]]:
    """股票按市场拆成 cn_a / us 两个 equity entry（venue/币种不同）。

    共享 catalog 只声明单一 equity 事实；回测描述符按已注册 MarketProfile 展开
     per-market entry，供前端按市场渲染。venue 顺序沿用 STOCK_VENUES。
    """
    # 函数内 import：触发两市场 profile 注册，避免模块加载时拉起 market 重依赖。
    from market.base import MARKET_PROFILES
    from market.cn_a.profile import CN_A_PROFILE  # 触发注册
    from market.us.profile import US_PROFILE  # 触发注册

    entries: list[dict[str, Any]] = []
    for market_key in ("cn_a", "us"):
        profile = MARKET_PROFILES[market_key]
        entries.append(
            {
                "key": "equity",
                "market": market_key,
                "venues": [venue for venue in STOCK_VENUES if venue in profile.venues],
                "intervals": list(profile.allowed_intervals),
                "capital_modes": ["per_symbol"],
                "currency": profile.currency,
                "supports_margin": False,
                "requires_active_spec": True,
            }
        )
    return entries


def _futures_instrument_classes() -> list[dict[str, Any]]:
    """期货按市场拆成 cffex_if / cn_futures 两个 entry（与 stock 的 per-market 展开一致）。

    CFFEX 在前：前端按 key 取第一个 ``futures`` entry 时仍看到股指期货，
    商品期货由后端能力矩阵与 ``resolve_selection`` 放行。
    """
    from market.base import MARKET_PROFILES
    from market.cffex_if.profile import CFFEX_IF_PROFILE
    from market.cn_futures.profile import CN_FUTURES_PROFILE

    entries: list[dict[str, Any]] = []
    for market_key in ("cffex_if", "cn_futures"):
        profile = MARKET_PROFILES[market_key]
        entries.append(
            {
                "key": "futures",
                "market": market_key,
                "venues": [venue for venue in FUTURES_VENUES if venue in profile.venues],
                "intervals": list(profile.allowed_intervals),
                "capital_modes": ["per_symbol"],
                "currency": profile.currency,
                "supports_margin": False,
                "requires_active_spec": True,
                "requires_daily_settlement": True,
            }
        )
    return entries


def get_capabilities() -> dict[str, Any]:
    """回测专用旧描述符；由共享目录 + backtest 能力矩阵重建。"""
    feature_entries = get_feature_markets("backtest")
    markets = {(item["asset_class"], item["venue"], item["instrument_class"]): item for item in feature_entries}
    asset_classes: list[dict[str, Any]] = []
    for catalog_asset in get_asset_catalog():
        asset_key = catalog_asset["key"]
        asset_entries = [item for item in feature_entries if item["asset_class"] == asset_key]
        ready = any(item["status"] == "ready" for item in asset_entries)
        disabled_reason = None
        if not ready:
            disabled_reason = next(
                (item["disabled_reason"] for item in asset_entries if item.get("disabled_reason")),
                None,
            )
        instrument_classes: list[dict[str, Any]] = []
        for item in catalog_asset["instrument_classes"]:
            # 同一 class 在不同 venue 的可用性不同；期货描述符取唯一 ready 的 CFFEX。
            market = next(
                (
                    entry
                    for (asset, _venue, class_name), entry in markets.items()
                    if asset == asset_key and class_name == item["key"] and entry["status"] == "ready"
                ),
                None,
            )
            payload: dict[str, Any] = {
                "key": item["key"],
                "intervals": list(market.get("intervals", item["intervals"])) if market else list(item["intervals"]),
                "capital_modes": list(market.get("capital_modes", ["per_symbol"])) if market else ["per_symbol"],
                "currency": item["currency"],
                "supports_margin": item["supports_margin"],
            }
            if item.get("settle"):
                payload["settle"] = item["settle"]
            if item.get("requires_active_spec"):
                payload["requires_active_spec"] = True
            if item.get("requires_daily_settlement"):
                payload["requires_daily_settlement"] = True
            instrument_classes.append(payload)
        if asset_key == "stock":
            instrument_classes = _stock_instrument_classes()
        if asset_key == "futures" and ready:
            instrument_classes = _futures_instrument_classes()
        entry: dict[str, Any] = {
            "key": asset_key,
            "label": catalog_asset["label"],
            "status": "ready" if ready else "disabled",
            "venues": [venue["key"] for venue in catalog_asset["venues"]],
            "instrument_classes": instrument_classes,
        }
        if disabled_reason and not (asset_key == "futures" and ready):
            entry["disabled_reason"] = disabled_reason
        asset_classes.append(entry)
    return {"asset_classes": asset_classes}


def resolve_selection(
    asset_class: str,
    venue: str,
    instrument_ids: list[str] | tuple[str, ...],
) -> ResolvedSelection:
    """校验并推导资产类别/合约类别/币种；不查行情是否存在。

    - 共享矩阵负责“这个功能能不能用这个市场”；
    - 本函数负责同一批标的必须同 Venue、同合约类别；
    - 股票 main-board / 代码段由 ``cn_a_share_spec`` 统一校验。
    """
    from instrument_ids import InstrumentId

    asset = str(asset_class or "").strip().lower()
    spec = asset_class_spec(asset)
    normalized_venue = str(venue or "").strip().upper()
    if not normalized_venue:
        raise MarketSelectionError("unknown_venue", "venue 不能为空")
    venues = {item.key for item in spec.venues}
    # stock 的未知证券 venue 由 profile 注册表判定（为后续市场接入留扩展点）；
    # crypto/futures 以及明确属于其他资产类别的 venue 保留固定白名单与原文案。
    known_other_venue = asset == "stock" and normalized_venue in (set(CRYPTO_VENUES) | set(FUTURES_VENUES))
    if normalized_venue not in venues and (asset != "stock" or known_other_venue):
        raise MarketSelectionError(
            "unknown_venue",
            f"{asset} 不支持 venue={normalized_venue}，可选 {', '.join(sorted(venues))}",
        )
    if not instrument_ids:
        raise MarketSelectionError("instrument_ids_required", "instrument_ids 不能为空")

    parsed = [InstrumentId(value) for value in instrument_ids]
    wrong_venue = [str(item) for item in parsed if item.venue != normalized_venue]
    if wrong_venue:
        raise MarketSelectionError(
            "venue_mismatch",
            f"标的 {wrong_venue} 的 venue 与请求 venue={normalized_venue} 不一致",
        )

    if asset == "futures":
        ensure_supported("backtest", "futures", normalized_venue, "futures")
        # 期货规格按 venue 分派：CFFEX 股指走 cffex_if，商品期货走 cn_futures。
        from market.cn_futures.share import is_main_series

        if normalized_venue == "CFFEX":
            from market.cffex_if.profile import CFFEX_IF_PROFILE

            profile = CFFEX_IF_PROFILE
        else:
            from market.cn_futures.profile import CN_FUTURES_PROFILE

            profile = CN_FUTURES_PROFILE

        for item in parsed:
            try:
                profile.parse(str(item))
            except ValueError as exc:
                # 主力连续（rb.SHFE）不是可回测合约：给专属 code，前端据此提示
                if is_main_series(str(item)):
                    raise MarketSelectionError(
                        "main_series_not_backtestable",
                        f"{item} 是主力连续序列，不是可回测的具体合约；请选择带年月的合约（如 RB2705.SHFE）",
                    ) from exc
                raise MarketSelectionError("invalid_futures_spec", str(exc)) from exc
        return ResolvedSelection(
            asset_class="futures",
            venue=normalized_venue,
            instrument_class="futures",
            instrument_ids=tuple(str(item) for item in parsed),
            currency="CNY",
            market=profile.market,
        )

    if asset == "crypto":
        classes = {"swap" if _is_crypto_swap(str(item)) else "spot" for item in parsed}
        if len(classes) != 1:
            raise MarketSelectionError(
                "mixed_instrument_class",
                "同一批加密标的不允许混合现货与永续，请分两次回测",
            )
        instrument_class = classes.pop()
        ensure_supported("backtest", "crypto", normalized_venue, instrument_class)
        return ResolvedSelection(
            asset_class="crypto",
            venue=normalized_venue,
            instrument_class=instrument_class,  # type: ignore[arg-type]
            instrument_ids=tuple(str(item) for item in parsed),
            currency="USDT",
            settle="usd_margin" if instrument_class == "swap" else None,
        )

    # stock：venue → profile（cn_a / 未来 us）；注册用函数内 import 避免冷启动重依赖。
    from market.base import profile_for_venue
    from market.cn_a.profile import CN_A_PROFILE  # 触发注册
    from market.us.profile import US_PROFILE  # 触发注册

    try:
        profile = profile_for_venue(normalized_venue)
    except ValueError as exc:
        raise MarketSelectionError("unknown_venue", str(exc)) from exc
    ensure_supported("backtest", "stock", normalized_venue, "equity")
    for item in parsed:
        try:
            profile.parse(str(item))
        except ValueError as exc:
            raise MarketSelectionError("invalid_stock_spec", str(exc)) from exc
    return ResolvedSelection(
        asset_class="stock",
        venue=normalized_venue,
        instrument_class="equity",
        instrument_ids=tuple(str(item) for item in parsed),
        currency=profile.currency,
        market=profile.market,
    )
