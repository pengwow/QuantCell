"""功能能力矩阵测试。"""

import json
from pathlib import Path

import pytest

from markets.capabilities import (
    FEATURE_MATRIX,
    FEATURES,
    _default_reason,
    ensure_supported,
    ensure_worker_trading_mode,
    get_feature_markets,
)
from markets.catalog import ASSET_CLASSES, MarketSelectionError


def _expected_market_count() -> int:
    return sum(len(spec.venues) * len(spec.instrument_classes) for spec in ASSET_CLASSES)


@pytest.mark.parametrize("feature", FEATURES)
def test_matrix_is_complete_cartesian_product(feature):
    entries = get_feature_markets(feature)
    assert len(entries) == _expected_market_count()
    keys = {(item["asset_class"], item["venue"], item["instrument_class"]) for item in entries}
    assert len(keys) == len(entries)


def test_ready_combo_counts():
    for feature, expected in (
        ("backtest", 14),  # crypto 4 + stock 4 + 六所期货 6
        ("worker", 2),  # BINANCE 永续 + OKX 永续（仅 Demo）
        ("research", 4),
        ("ensemble", 4),
        ("collection", 14),  # crypto 4 + stock 4 + 六所期货 6
        ("alert", 4),
    ):
        ready = [item for item in get_feature_markets(feature) if item["status"] == "ready"]
        assert len(ready) == expected, feature


def test_disabled_entries_have_reason():
    for feature in FEATURES:
        for item in get_feature_markets(feature):
            if item["status"] == "disabled":
                assert item.get("disabled_reason"), (feature, item)


def test_backtest_ready_metadata():
    entries = {
        (item["asset_class"], item["venue"], item["instrument_class"]): item for item in get_feature_markets("backtest")
    }
    crypto = entries[("crypto", "BINANCE", "spot")]
    assert crypto["capital_modes"] == ["per_symbol", "shared"]
    assert crypto["intervals"][-1] == "1d"
    stock = entries[("stock", "XSHG", "equity")]
    assert stock["capital_modes"] == ["per_symbol"]
    assert stock["intervals"] == ["1d"]


def test_intervals_exposed_for_non_backtest_features():
    # intervals 是合约类别属性，因子/提醒等也要按三元组取周期；capital_modes 仍只属回测
    research = {
        (item["asset_class"], item["venue"], item["instrument_class"]): item for item in get_feature_markets("research")
    }
    okx_swap = research[("crypto", "OKX", "swap")]
    assert "1h" in okx_swap["intervals"]
    assert "capital_modes" not in okx_swap
    assert "intervals" in next(iter(get_feature_markets("alert")))


def test_worker_ready_is_binance_and_okx_swap():
    ready = {
        (item["asset_class"], item["venue"], item["instrument_class"])
        for item in get_feature_markets("worker")
        if item["status"] == "ready"
    }
    assert ready == {("crypto", "BINANCE", "swap"), ("crypto", "OKX", "swap")}


def test_worker_spot_reason_is_specific():
    entries = {
        (item["asset_class"], item["venue"], item["instrument_class"]): item for item in get_feature_markets("worker")
    }
    assert entries[("crypto", "BINANCE", "spot")]["disabled_reason"] == "worker_spot_execution_not_ready"
    # OKX spot 的禁用原因是 venue 级（OKX 执行只放行永续），不挂到 spot 类别上
    assert entries[("crypto", "OKX", "spot")]["disabled_reason"] == "worker_venue_not_supported"
    assert entries[("stock", "XSHG", "equity")]["disabled_reason"] == "worker_asset_class_not_supported"


def test_ensure_supported_accepts_ready():
    ensure_supported("backtest", "crypto", "binance", "swap")
    ensure_supported("research", "crypto", "okx", "spot")
    ensure_supported("ensemble", "crypto", "BINANCE", "swap")
    ensure_supported("worker", "crypto", "binance", "swap")
    ensure_supported("worker", "crypto", "okx", "swap")
    ensure_supported("collection", "crypto", "okx", "swap")
    ensure_supported("backtest", "futures", "CFFEX", "futures")
    for venue in ("SHFE", "DCE", "CZCE", "INE", "GFEX"):
        ensure_supported("backtest", "futures", venue, "futures")
    ensure_supported("collection", "stock", "XSHG", "equity")
    ensure_supported("collection", "stock", "XNYS", "equity")
    ensure_supported("collection", "stock", "XNAS", "equity")
    ensure_supported("collection", "futures", "CFFEX", "futures")
    ensure_supported("alert", "crypto", "okx", "swap")


@pytest.mark.parametrize(
    ("feature", "asset_class", "venue", "instrument_class", "code"),
    [
        ("backtest", "stock", "BJSE", "equity", "stock_backtest_not_ready"),
        ("worker", "crypto", "BINANCE", "spot", "worker_spot_execution_not_ready"),
        ("worker", "crypto", "OKX", "spot", "worker_venue_not_supported"),
        ("worker", "stock", "XSHG", "equity", "worker_asset_class_not_supported"),
        ("research", "stock", "XSHG", "equity", "research_asset_class_not_ready"),
        ("ensemble", "futures", "CFFEX", "futures", "ensemble_asset_class_not_ready"),
        ("collection", "stock", "BJSE", "equity", "stock_collection_not_ready"),
        ("alert", "stock", "XSHG", "equity", "alert_asset_class_not_supported"),
        ("alert", "futures", "CFFEX", "futures", "alert_asset_class_not_supported"),
    ],
)
def test_ensure_supported_rejects_disabled(feature, asset_class, venue, instrument_class, code):
    with pytest.raises(MarketSelectionError) as exc:
        ensure_supported(feature, asset_class, venue, instrument_class)
    assert exc.value.code == code


def test_stock_backtest_reason_is_stock_semantic():
    # BJSE 未接入证券回测 profile，disabled_reason 必须是股票语义的 code，
    # 不能落成 futures_backtest_not_ready（会显示"期货回测尚未接入"）
    entries = {
        (item["asset_class"], item["venue"], item["instrument_class"]): item for item in get_feature_markets("backtest")
    }
    assert entries[("stock", "BJSE", "equity")]["disabled_reason"] == "stock_backtest_not_ready"


def test_default_reason_branches_by_asset_class():
    # backtest / collection 的默认 reason 按资产类别给 code；futures 保持既有 code，
    # stock 给股票语义 code，crypto 当前虽全量 ready 也不得错标成期货
    assert _default_reason("backtest", "futures") == "futures_backtest_not_ready"
    assert _default_reason("backtest", "stock") == "stock_backtest_not_ready"
    assert _default_reason("backtest", "crypto") == "crypto_backtest_not_ready"
    assert _default_reason("collection", "futures") == "futures_collection_not_ready"
    assert _default_reason("collection", "stock") == "stock_collection_not_ready"
    assert _default_reason("collection", "crypto") == "crypto_collection_not_ready"


def test_ensure_supported_rejects_unknown_feature():
    with pytest.raises(MarketSelectionError) as exc:
        ensure_supported("unknown", "crypto", "BINANCE", "spot")
    assert exc.value.code == "unknown_feature"


def test_ensure_supported_rejects_unknown_venue():
    with pytest.raises(MarketSelectionError) as exc:
        ensure_supported("backtest", "crypto", "SIM", "spot")
    assert exc.value.code == "unknown_venue"


def test_okx_live_is_rejected_but_demo_passes():
    """矩阵放行 OKX swap 不等于放行主网：live 必须给 okx_live_not_ready。"""
    ensure_worker_trading_mode("OKX", "testnet")
    ensure_worker_trading_mode("BINANCE", "live")
    with pytest.raises(MarketSelectionError) as exc:
        ensure_worker_trading_mode("okx", "live")
    assert exc.value.code == "okx_live_not_ready"


def test_all_features_cover_the_same_market_keys():
    backtest = {
        (item["asset_class"], item["venue"], item["instrument_class"]) for item in FEATURE_MATRIX["backtest"].values()
    }
    worker = {
        (item["asset_class"], item["venue"], item["instrument_class"]) for item in FEATURE_MATRIX["worker"].values()
    }
    assert backtest == worker


def test_disabled_reason_codes_have_bilingual_i18n_keys():
    """能力矩阵/默认分支可能给出的每个 reason code，前端都必须有中英 market_reason_* 词条。"""
    repo_root = Path(__file__).resolve().parents[4]
    zh = json.loads((repo_root / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
    en = json.loads((repo_root / "i18n" / "en-US.json").read_text(encoding="utf-8"))
    codes = {
        str(entry["disabled_reason"])
        for markets in FEATURE_MATRIX.values()
        for entry in markets.values()
        if entry.get("status") != "ready" and entry.get("disabled_reason")
    }
    # crypto/futures 当前全量 ready，但默认分支仍可能在新增市场后吐出这些 code。
    codes.update(
        _default_reason(feature, asset_class) for feature in FEATURES for asset_class in ("crypto", "stock", "futures")
    )
    codes.add("worker_spot_execution_not_ready")
    keys = sorted(f"market_reason_{code}" for code in codes)
    missing_zh = [key for key in keys if not str(zh.get(key, "")).strip()]
    missing_en = [key for key in keys if not str(en.get(key, "")).strip()]
    assert missing_zh == [], f"zh-CN 缺市场禁用原因词条: {missing_zh}"
    assert missing_en == [], f"en-US 缺市场禁用原因词条: {missing_en}"
