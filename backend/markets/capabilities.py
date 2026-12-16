"""功能能力矩阵：哪个 feature 能用哪个市场三元组。

矩阵是代码常量，不是 DB 表，也不做运行时探测。完整穷举 asset class ×
venue × instrument class，未显式 ready 的组合一律 disabled，避免“缺省即
可用”的隐式放行。
"""

from __future__ import annotations

from typing import Any, Literal

from .catalog import (
    ASSET_CLASSES,
    AssetClass,
    InstrumentClass,
    MarketSelectionError,
    asset_class_spec,
    infer_asset_class,
    instrument_class_spec,
)

Feature = Literal["backtest", "worker", "research", "ensemble", "collection", "alert"]

FEATURES: tuple[Feature, ...] = ("backtest", "worker", "research", "ensemble", "collection", "alert")

FEATURE_LABELS: dict[Feature, str] = {
    "backtest": "回测",
    "worker": "Worker",
    "research": "研究",
    "ensemble": "Ensemble 回测",
    "collection": "数据采集",
    "alert": "指标提醒",
}

# 显式 ready 的三元组；其余组合由 _build_matrix 统一置为 disabled。
_READY: dict[Feature, set[tuple[str, str, str]]] = {
    "backtest": {
        *(("crypto", venue, instrument_class) for venue in ("BINANCE", "OKX") for instrument_class in ("spot", "swap")),
        *(("stock", venue, "equity") for venue in ("XSHG", "XSHE", "XNYS", "XNAS")),
        # 期货日线回测：CFFEX 股指 + 六所商品期货（主力连续 ID 仍由 profile.parse 拒绝）
        *(("futures", venue, "futures") for venue in ("CFFEX", "SHFE", "DCE", "CZCE", "INE", "GFEX")),
    },
    # 当前只放行 USDT 永续；OKX 仅 Demo（testnet）可在应用层启动，
    # 主网 Okx live 由 ensure_worker_trading_mode 单独拒绝。
    "worker": {
        ("crypto", "BINANCE", "swap"),
        ("crypto", "OKX", "swap"),
    },
    "research": {
        *(("crypto", venue, instrument_class) for venue in ("BINANCE", "OKX") for instrument_class in ("spot", "swap")),
    },
    "ensemble": {
        *(("crypto", venue, instrument_class) for venue in ("BINANCE", "OKX") for instrument_class in ("spot", "swap")),
    },
    "collection": {
        *(("crypto", venue, instrument_class) for venue in ("BINANCE", "OKX") for instrument_class in ("spot", "swap")),
        *(("stock", venue, "equity") for venue in ("XSHG", "XSHE", "XNYS", "XNAS")),
        # 期货日线采集：CFFEX 股指 + 六所商品期货（DCE 走新浪兜底）
        *(("futures", venue, "futures") for venue in ("CFFEX", "SHFE", "DCE", "CZCE", "INE", "GFEX")),
    },
    "alert": {
        *(("crypto", venue, instrument_class) for venue in ("BINANCE", "OKX") for instrument_class in ("spot", "swap")),
    },
}


def _default_reason(feature: Feature, asset_class: str) -> str:
    # reason code 必须与资产类别匹配：不同资产类别的禁用原因不同，
    # 不能把股票/加密的禁用一律标成期货文案（如 BJSE 未接入证券回测 profile
    # 却显示"期货回测尚未接入"，与真实原因不符）。
    if feature == "backtest":
        if asset_class == "stock":
            return "stock_backtest_not_ready"
        if asset_class == "crypto":
            # crypto 回测当前全量 ready，走不到这里；兜底给 crypto 专属 code，
            # 避免将来新增 crypto venue 时复现"错标成期货"的同类问题
            return "crypto_backtest_not_ready"
        return "futures_backtest_not_ready"
    if feature == "worker":
        return "worker_asset_class_not_supported" if asset_class != "crypto" else "worker_venue_not_supported"
    if feature == "research":
        return "research_asset_class_not_ready"
    if feature == "ensemble":
        return "ensemble_asset_class_not_ready"
    if feature == "alert":
        return "alert_asset_class_not_supported" if asset_class != "crypto" else "alert_market_not_ready"
    # collection：FEATURES 的兜底分支，同样按资产类别区分
    if asset_class == "stock":
        return "stock_collection_not_ready"
    if asset_class == "crypto":
        # 同上：crypto 采集当前全量 ready，此分支仅作兜底
        return "crypto_collection_not_ready"
    return "futures_collection_not_ready"


def _feature_fields(feature: Feature, asset_class: str, instrument_class: str) -> dict[str, Any]:
    """ready 组合的可用能力明细。

    ``intervals`` 是合约类别的固有属性（任何需要选周期的功能都用得到），
    所以对所有 feature 暴露；``capital_modes`` 只有回测有意义。
    """
    item = instrument_class_spec(asset_class, instrument_class)
    fields: dict[str, Any] = {"intervals": list(item.intervals)}
    if feature == "backtest":
        spec = asset_class_spec(asset_class)
        fields["capital_modes"] = ["per_symbol", "shared"] if spec.key == "crypto" else ["per_symbol"]
    return fields


def _build_matrix() -> dict[Feature, dict[tuple[str, str, str], dict[str, Any]]]:
    matrix: dict[Feature, dict[tuple[str, str, str], dict[str, Any]]] = {}
    for feature in FEATURES:
        entries: dict[tuple[str, str, str], dict[str, Any]] = {}
        for asset in ASSET_CLASSES:
            for venue in asset.venues:
                for item in asset.instrument_classes:
                    key = (asset.key, venue.key, item.key)
                    ready = key in _READY[feature]
                    entry: dict[str, Any] = {
                        "asset_class": asset.key,
                        "venue": venue.key,
                        "instrument_class": item.key,
                        "status": "ready" if ready else "disabled",
                    }
                    if ready:
                        entry.update(_feature_fields(feature, asset.key, item.key))
                    else:
                        # OKX spot 的禁用原因是 venue 级（OKX 执行只放行永续），
                        # 不能挂到"合约类别 spot 未就绪"上；BINANCE spot 仍用类别级文案。
                        if (
                            feature == "worker"
                            and asset.key == "crypto"
                            and item.key == "spot"
                            and venue.key == "BINANCE"
                        ):
                            reason = "worker_spot_execution_not_ready"
                        else:
                            reason = _default_reason(feature, asset.key)
                        entry["disabled_reason"] = reason
                    entries[key] = entry
        matrix[feature] = entries
    return matrix


FEATURE_MATRIX = _build_matrix()


def get_feature_markets(feature: Feature) -> list[dict[str, Any]]:
    if feature not in FEATURE_MATRIX:
        raise MarketSelectionError("unknown_feature", f"未知 feature: {feature!r}")
    return list(FEATURE_MATRIX[feature].values())


def _normalize(feature: str, asset_class: str, venue: str, instrument_class: str) -> tuple[str, str, str, str]:
    normalized_feature = str(feature or "").strip().lower()
    if normalized_feature not in FEATURE_MATRIX:
        raise MarketSelectionError("unknown_feature", f"未知 feature: {feature!r}")
    asset = str(asset_class or "").strip().lower()
    asset_spec = asset_class_spec(asset)
    normalized_venue = str(venue or "").strip().upper()
    if not normalized_venue:
        raise MarketSelectionError("unknown_venue", "venue 不能为空")
    if normalized_venue not in {item.key for item in asset_spec.venues}:
        raise MarketSelectionError(
            "unknown_venue",
            f"{asset} 不支持 venue={normalized_venue}，可选 {', '.join(item.key for item in asset_spec.venues)}",
        )
    item = instrument_class_spec(asset, instrument_class)
    return normalized_feature, asset, normalized_venue, item.key


def ensure_supported(
    feature: Feature,
    asset_class: str,
    venue: str,
    instrument_class: str,
) -> None:
    """不支持的组合抛 ``MarketSelectionError(code, message)``。"""
    normalized_feature, asset, normalized_venue, normalized_class = _normalize(
        feature, asset_class, venue, instrument_class
    )
    entry = FEATURE_MATRIX[normalized_feature].get((asset, normalized_venue, normalized_class))
    if entry is None:
        raise MarketSelectionError("market_not_ready", "市场组合不在能力矩阵中")
    if entry["status"] != "ready":
        reason = str(entry.get("disabled_reason") or "market_not_ready")
        raise MarketSelectionError(
            reason,
            _reason_message(reason, normalized_feature, asset, normalized_venue, normalized_class),
        )


def _reason_message(
    reason: str,
    feature: str,
    asset_class: str,
    venue: str,
    instrument_class: str,
) -> str:
    labels = {
        "futures_backtest_not_ready": "期货回测尚未接入：缺期货 K 线与每日盯市，暂不能发起回测",
        "stock_backtest_not_ready": "股票回测尚未接入：该证券交易所未接入回测 profile，暂不能发起回测",
        "crypto_backtest_not_ready": "加密回测尚未接入：该交易所暂未放行回测",
        "worker_spot_execution_not_ready": "Worker 当前仅支持永续合约，现货/杠杆暂不可用",
        "worker_venue_not_supported": "Worker 当前仅支持 BINANCE / OKX 的 USDT 永续",
        "worker_asset_class_not_supported": "Worker 当前仅支持加密市场",
        "research_asset_class_not_ready": "研究工作台当前仅支持加密市场",
        "ensemble_asset_class_not_ready": "Ensemble 回测当前仅支持加密市场",
        "futures_collection_not_ready": "期货采集尚未接入：缺少期货数据适配器",
        "stock_collection_not_ready": "股票采集尚未接入：该证券交易所未接入数据采集",
        "crypto_collection_not_ready": "加密采集尚未接入：该交易所暂未放行采集",
    }
    base = labels.get(reason, f"市场组合不可用: {feature}/{asset_class}/{venue}/{instrument_class}")
    return f"{base}（{asset_class}/{venue}/{instrument_class}）"


def ensure_worker_trading_mode(venue: str, trading_mode: str) -> None:
    """Worker 执行档位闸门：矩阵只描述市场三元组，档位在这里单独收口。

    OKX 当前只开放 Demo（trading_mode=testnet）；主网 live 必须显式拒绝，
    不能因为 worker 矩阵放行了 OKX swap 就顺带打开 OKX live。
    """
    if str(venue or "").strip().upper() == "OKX" and str(trading_mode or "").strip().lower() == "live":
        raise MarketSelectionError(
            "okx_live_not_ready",
            "OKX 主网实盘尚未开放：当前仅支持 OKX Demo（trading_mode=testnet）的 USDT 永续",
        )


def infer_feature_asset_class(feature: Feature, venue: str) -> AssetClass:
    """按 Venue 推导资产类别；供 research/Ensemble 从 instrument_id 反解。"""
    if feature not in FEATURE_MATRIX:
        raise MarketSelectionError("unknown_feature", f"未知 feature: {feature!r}")
    return infer_asset_class(venue)
