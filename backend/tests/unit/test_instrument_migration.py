"""历史 instrument 配置/结果迁移的安全边界。"""

import json

import pytest

from instrument_migration import (
    MigrationResolutionError,
    migrate_backtest_config,
    migrate_backtest_result,
    migrate_backtest_task_file,
    migrate_trading_config,
    resolve_legacy_symbol,
)


def test_worker_config_uses_its_own_exchange_and_market_type() -> None:
    config = {
        "exchange": "okx",
        "market_type": "futures",
        "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
        "params_by_symbol": {"BTC/USDT": {"n": 1}},
        "strategy_params_by_symbol": {"BTC/USDT": {"fast": 3}},
    }
    migrated = migrate_trading_config(config, location="worker:1")
    assert migrated["instruments_config"]["instrument_ids"] == ["BTCUSDT-PERP.OKX"]
    assert migrated["params_by_instrument"] == {"BTCUSDT-PERP.OKX": {"n": 1}}
    assert migrated["strategy_params_by_instrument"] == {"BTCUSDT-PERP.OKX": {"fast": 3}}
    assert "strategy_params_by_symbol" not in migrated
    assert "symbols_config" not in migrated
    # 原始来源字段保留，供适配器反查 raw symbol。
    assert migrated["exchange"] == "okx"
    assert migrated["market_type"] == "futures"
    assert config["symbols_config"]["symbols"] == ["BTCUSDT"]


def test_paper_historical_spot_default_migrates_to_perp_but_live_spot_stays_spot() -> None:
    paper = migrate_trading_config(
        {
            "exchange": "binance",
            "market_type": "spot",
            "trading_mode": "paper",
            "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
        },
        location="worker:paper",
    )
    assert paper["instruments_config"]["instrument_ids"] == ["BTCUSDT-PERP.BINANCE"]

    live = migrate_trading_config(
        {
            "exchange": "binance",
            "market_type": "spot",
            "trading_mode": "live",
            "symbols_config": {"type": "symbols", "symbols": ["BTCUSDT"]},
        },
        location="worker:live",
    )
    assert live["instruments_config"]["instrument_ids"] == ["BTCUSDT.BINANCE"]


def test_backtest_requires_explicit_venue_when_config_has_none() -> None:
    with pytest.raises(MigrationResolutionError, match="default-venue"):
        migrate_backtest_config(
            {"symbols": ["BTCUSDT"], "trading_mode": "spot"},
            location="task:1",
        )
    migrated = migrate_backtest_config(
        {"symbols": ["BTCUSDT"], "trading_mode": "spot"},
        location="task:1",
        default_venue="BINANCE",
    )
    assert migrated["instrument_ids"] == ["BTCUSDT.BINANCE"]


def test_legacy_swap_suffix_is_not_part_of_raw_symbol() -> None:
    assert (
        resolve_legacy_symbol(
            "BTC/USDT:SWAP",
            venue="BINANCE",
            instrument_class="spot",
            location="result:1",
        )
        == "BTCUSDT-PERP.BINANCE"
    )


@pytest.mark.parametrize("legacy", ["BTCUSDT-PERP", "BTCUSDT-SWAP", "BTC/USDT:SWAP"])
def test_legacy_derivative_suffix_is_not_duplicated(legacy: str) -> None:
    assert (
        resolve_legacy_symbol(
            legacy,
            venue="BINANCE",
            instrument_class="spot",
            location="result:1",
        )
        == "BTCUSDT-PERP.BINANCE"
    )


def test_backtest_result_migrates_real_results_wrapper_and_nested_rows() -> None:
    raw = {
        "status": "success",
        "results": {
            "is_multi_symbol": True,
            "skipped_symbols": ["ETHUSDT"],
            "results_by_symbol": {
                "BTCUSDT": {
                    "symbol": "BTCUSDT",
                    "timeframe": "1h",
                    "trades": [{"symbol": "BTCUSDT", "price": 100}],
                }
            },
        },
    }
    migrated = migrate_backtest_result(
        raw,
        instrument_ids=["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"],
        location="result:wrapper",
    )
    body = migrated["results"]
    assert body["is_multi_instrument"] is True
    assert body["skipped_instrument_ids"] == ["ETHUSDT.BINANCE"]
    entry = body["results_by_instrument"]["BTCUSDT.BINANCE"]
    assert entry["instrument_id"] == "BTCUSDT.BINANCE"
    assert entry["trades"][0]["instrument_id"] == "BTCUSDT.BINANCE"
    assert "symbol" not in entry["trades"][0]
    assert "results_by_symbol" not in body

    # 迁移必须可重复执行：第二次不得把完整 ID 当 raw，也不得改变结果。
    remigrated = migrate_backtest_result(
        migrated,
        instrument_ids=["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"],
        location="result:wrapper-again",
    )
    assert remigrated == migrated


def test_backtest_result_container_conflict_and_row_conflict_are_rejected() -> None:
    with pytest.raises(MigrationResolutionError, match="不一致，拒绝覆盖"):
        migrate_backtest_result(
            {
                "results_by_symbol": {"BTCUSDT": {"source": "old"}},
                "results_by_instrument": {
                    "BTCUSDT.BINANCE": {"source": "new"},
                },
            },
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:container-conflict",
        )
    with pytest.raises(MigrationResolutionError, match="拒绝覆盖"):
        migrate_backtest_result(
            {
                "results": {
                    "BTCUSDT.BINANCE_1h": {
                        "instrument_id": "BTCUSDT.BINANCE",
                        "trades": [
                            {
                                "symbol": "BTCUSDT",
                                "instrument_id": "ETHUSDT.BINANCE",
                            }
                        ],
                    }
                }
            },
            instrument_ids=["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"],
            location="result:row-conflict",
        )


def test_backtest_result_normalizes_legacy_swap_symbol() -> None:
    migrated = migrate_backtest_result(
        {"results": {"BTCUSDT_1h": {"symbol": "BTC/USDT:SWAP", "timeframe": "1h"}}},
        instrument_ids=["BTCUSDT-PERP.BINANCE"],
        location="result:swap",
    )
    row = migrated["results"]["BTCUSDT-PERP.BINANCE_1h"]
    assert row["instrument_id"] == "BTCUSDT-PERP.BINANCE"


@pytest.mark.parametrize(
    "instrument_ids",
    [
        ["BTCUSDT.BINANCE", "BTCUSDT-PERP.BINANCE"],
        ["BTCUSDT-PERP.BINANCE", "BTCUSDT.BINANCE"],
    ],
)
def test_backtest_result_derivative_suffix_disambiguates_spot_and_perp(instrument_ids) -> None:
    migrated = migrate_backtest_result(
        {"successful_currencies": ["BTC/USDT:SWAP"]},
        instrument_ids=instrument_ids,
        location="result:swap",
    )
    assert migrated["successful_currencies"] == ["BTCUSDT-PERP.BINANCE"]


def test_backtest_result_rejects_derivative_suffix_conflicting_with_spot_candidate() -> None:
    with pytest.raises(MigrationResolutionError, match=r"类别与唯一候选.*冲突"):
        migrate_backtest_result(
            {"successful_currencies": ["BTCUSDT-PERP"]},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:conflict",
        )


@pytest.mark.parametrize(
    "instrument_ids",
    [
        ["BTCUSDT.BINANCE", "BTCUSDT-PERP.BINANCE"],
        ["BTCUSDT-PERP.BINANCE", "BTCUSDT.BINANCE"],
    ],
)
def test_backtest_result_rejects_ambiguous_same_raw_mapping(instrument_ids) -> None:
    with pytest.raises(MigrationResolutionError, match="对应多个 instrument_ids"):
        migrate_backtest_result(
            {"successful_currencies": ["BTCUSDT"]},
            instrument_ids=instrument_ids,
            location="result:ambiguous",
        )


def test_simulated_execution_venue_is_not_data_venue() -> None:
    with pytest.raises(MigrationResolutionError, match="venue"):
        migrate_backtest_config(
            {"symbols": ["BTCUSDT"], "venue": "SIM"},
            location="task:sim",
        )
    migrated = migrate_backtest_config(
        {"symbols": ["BTCUSDT"], "venue": "SIM", "exchange": "BINANCE"},
        location="task:sim",
    )
    assert migrated["instrument_ids"] == ["BTCUSDT.BINANCE"]


def test_explicit_override_can_distinguish_spot_and_future() -> None:
    assert (
        resolve_legacy_symbol(
            "IFOOL",
            venue=None,
            location="task:1",
            overrides={"IFOOL": "IF2512.CFFEX"},
        )
        == "IF2512.CFFEX"
    )


def test_backtest_result_maps_by_task_ids_not_position_order() -> None:
    result = {
        "skipped_symbols": {"ETHUSDT_1h": "no data"},
        "results": {
            "BTCUSDT_1h": {
                "symbol": "BTCUSDT",
                "timeframe": "1h",
                "trades": [{"symbol": "BTCUSDT", "price": 1}],
                "klines": [{"symbol": "BTCUSDT", "close": 1}],
            }
        },
    }
    migrated = migrate_backtest_result(
        result,
        instrument_ids=["ETHUSDT.BINANCE", "BTCUSDT.BINANCE"],
        location="result:1",
    )
    assert "BTCUSDT.BINANCE_1h" in migrated["results"]
    row = migrated["results"]["BTCUSDT.BINANCE_1h"]
    assert row["instrument_id"] == "BTCUSDT.BINANCE"
    assert row["trades"][0]["instrument_id"] == "BTCUSDT.BINANCE"
    # Klines 是原始行情，不递归改名。
    assert row["klines"][0]["symbol"] == "BTCUSDT"
    assert migrated["skipped_instrument_ids"] == {"ETHUSDT.BINANCE": "no data"}


def test_backtest_result_migrates_aggregate_and_nested_identity_fields() -> None:
    result = {
        "successful_currencies": ["BTCUSDT"],
        "failed_currencies": [],
        "is_multi_symbol": True,
        "_meta": {"symbols": ["BTCUSDT"]},
        "results_by_symbol": {
            "BTCUSDT": {
                "positions": [{"symbol": "BTCUSDT", "quantity": 1}],
                "liquidation_events": [{"symbol": "BTCUSDT", "price": 100}],
                "margin_specs_effective": [{"symbol": "BTCUSDT", "leverage": 3}],
            }
        },
        "per_symbol_results": {"BTCUSDT": {"trades": [{"symbol": "BTCUSDT"}]}},
    }
    migrated = migrate_backtest_result(result, instrument_ids=["BTCUSDT-PERP.BINANCE"], location="result:1")
    assert migrated["successful_currencies"] == ["BTCUSDT-PERP.BINANCE"]
    assert migrated["failed_currencies"] == []
    assert migrated["is_multi_instrument"] is True
    assert migrated["_meta"]["instrument_ids"] == ["BTCUSDT-PERP.BINANCE"]
    assert "symbols" not in migrated["_meta"]
    assert migrated["results_by_instrument"]["BTCUSDT-PERP.BINANCE"]["positions"][0]["instrument_id"]
    assert migrated["per_instrument_results"]["BTCUSDT-PERP.BINANCE"]["trades"][0]["instrument_id"]
    assert "results_by_symbol" not in migrated
    assert "per_symbol_results" not in migrated


def test_backtest_result_rejects_missing_mapping() -> None:
    with pytest.raises(MigrationResolutionError, match="找不到"):
        migrate_backtest_result(
            {"results": {"UNKNOWN_1h": {"symbol": "UNKNOWN", "timeframe": "1h"}}},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:1",
        )


@pytest.mark.parametrize("reverse", [False, True])
def test_backtest_result_rejects_mixed_old_and_new_duplicate_keys(reverse) -> None:
    old_value = {"symbol": "BTCUSDT", "timeframe": "1h", "source": "old"}
    new_value = {"instrument_id": "BTCUSDT.BINANCE", "timeframe": "1h", "source": "new"}
    items = [("BTCUSDT_1h", old_value), ("BTCUSDT.BINANCE_1h", new_value)]
    if reverse:
        items.reverse()
    with pytest.raises(MigrationResolutionError, match="冲突，拒绝覆盖"):
        migrate_backtest_result(
            {"results": dict(items)},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:mixed",
        )


def test_worker_symbols_section_conflict_and_idempotent_coexistence() -> None:
    legacy = {"type": "symbols", "symbols": ["BTCUSDT"]}
    current = {"type": "instruments", "instrument_ids": ["BTCUSDT-PERP.BINANCE"]}
    with pytest.raises(MigrationResolutionError, match="内容不一致"):
        migrate_trading_config(
            {
                "exchange": "binance",
                "market_type": "futures",
                "symbols_config": legacy,
                "instruments_config": {
                    "type": "instruments",
                    "instrument_ids": ["ETHUSDT-PERP.BINANCE"],
                },
            },
            location="worker:conflict",
        )

    migrated = migrate_trading_config(
        {
            "exchange": "binance",
            "market_type": "futures",
            "symbols_config": legacy,
            "instruments_config": current,
        },
        location="worker:idempotent",
    )
    assert migrated["instruments_config"] == current
    assert "symbols_config" not in migrated


def test_params_migration_rejects_duplicate_normalized_legacy_keys() -> None:
    with pytest.raises(MigrationResolutionError, match="多个旧参数键归一为"):
        migrate_trading_config(
            {
                "exchange": "binance",
                "market_type": "futures",
                "params_by_symbol": {
                    "BTCUSDT": {"leverage": 2},
                    "BTCUSDT-PERP": {"leverage": 3},
                },
            },
            location="worker:params",
        )


def test_params_migration_rejects_conflicting_new_and_legacy_values() -> None:
    with pytest.raises(MigrationResolutionError, match="参数值冲突"):
        migrate_backtest_config(
            {
                "trading_mode": "futures",
                "strategy_params_by_symbol": {"BTCUSDT": {"fast": 10}},
                "strategy_params_by_instrument": {
                    "BTCUSDT-PERP.BINANCE": {"fast": 30},
                },
            },
            location="task:params",
            default_venue="BINANCE",
        )


def test_params_migration_identical_new_and_legacy_values_are_idempotent() -> None:
    migrated = migrate_backtest_config(
        {
            "trading_mode": "futures",
            "strategy_params_by_symbol": {"BTCUSDT": {"fast": 10}},
            "strategy_params_by_instrument": {
                "BTCUSDT-PERP.BINANCE": {"fast": 10},
            },
        },
        location="task:params",
        default_venue="BINANCE",
    )
    assert migrated["strategy_params_by_instrument"] == {"BTCUSDT-PERP.BINANCE": {"fast": 10}}
    assert "strategy_params_by_symbol" not in migrated


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ETHUSDT.BINANCE_1h", {"symbol": "BTCUSDT", "timeframe": "1h"}),
        ("BTCUSDT_1h", {"instrument_id": "ETHUSDT.BINANCE", "timeframe": "1h"}),
    ],
)
def test_result_key_and_row_identity_mismatch_is_rejected(key, value) -> None:
    with pytest.raises(MigrationResolutionError, match=r"键指向|身份为"):
        migrate_backtest_result(
            {"results": {key: value}},
            instrument_ids=["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"],
            location="result:key-mismatch",
        )


def test_legacy_structured_instrument_and_inherited_fill_identity() -> None:
    migrated = migrate_backtest_result(
        {
            "results": {
                "BTCUSDT_1h": {
                    "symbol": "BTCUSDT",
                    "timeframe": "1h",
                    "fills_detail": [
                        {"instrument": ["spot", "BTC", "USDT"], "price": 100},
                        {"fill_id": "no-identity", "price": 101},
                    ],
                },
                "portfolio": {
                    "positions": [{"position_id": "aggregate", "quantity": 1}],
                },
            }
        },
        instrument_ids=["BTCUSDT.BINANCE"],
        location="result:instrument-array",
    )
    entry = migrated["results"]["BTCUSDT.BINANCE_1h"]
    fills = entry["fills_detail"]
    assert [row["instrument_id"] for row in fills] == ["BTCUSDT.BINANCE", "BTCUSDT.BINANCE"]
    assert "instrument" not in fills[0]
    # 组合级汇总行没有任何品种身份，不能由迁移器猜一个外层 ID。
    assert "instrument_id" not in migrated["results"]["portfolio"]["positions"][0]


def test_duplicate_metadata_keys_with_different_reasons_are_rejected() -> None:
    with pytest.raises(MigrationResolutionError, match="原因不同"):
        migrate_backtest_result(
            {"skipped_symbols": {"BTCUSDT_1h": "no data", "BTC/USDT_4h": "timeout"}},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:skipped",
        )


def test_task_top_level_and_config_symbols_mismatch_is_rejected() -> None:
    task = {
        "symbols": ["ETHUSDT"],
        "config": {
            "exchange": "binance",
            "trading_mode": "spot",
            "symbols": ["BTCUSDT"],
        },
    }
    with pytest.raises(MigrationResolutionError, match="不一致"):
        migrate_backtest_task_file(task, location="task:top-config", default_venue=None, overrides=None)


def test_unknown_result_key_cannot_be_renamed_from_row_identity() -> None:
    with pytest.raises(MigrationResolutionError, match="无法从结果键解析"):
        migrate_backtest_result(
            {"results": {"ETHUSDT_1h": {"instrument_id": "BTCUSDT.BINANCE"}}},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:unknown-key",
        )


def test_derivative_result_key_is_recognized_for_type_validation() -> None:
    with pytest.raises(MigrationResolutionError, match=r"类别与唯一候选.*冲突"):
        migrate_backtest_result(
            {"results": {"BTCUSDT-PERP_1h": {"symbol": "BTCUSDT-PERP"}}},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:perp-key",
        )


def test_default_venue_cannot_override_recorded_exchange() -> None:
    with pytest.raises(MigrationResolutionError, match="冲突"):
        migrate_backtest_config(
            {"exchange": "okx", "symbols": ["BTCUSDT"]},
            location="config:venue",
            default_venue="BINANCE",
        )
    with pytest.raises(MigrationResolutionError, match="冲突"):
        migrate_backtest_config(
            {"venue": "OKX", "symbols": ["BTCUSDT"]},
            location="config:execution-venue",
            default_venue="BINANCE",
        )
    # SIM 是回测执行场所，不是行情来源，不能阻止使用显式数据 venue。
    migrated = migrate_backtest_config(
        {"venue": "SIM", "symbols": ["BTCUSDT"]},
        location="config:sim",
        default_venue="BINANCE",
    )
    assert migrated["instrument_ids"] == ["BTCUSDT.BINANCE"]


def test_two_task_configs_with_different_instrument_ids_are_rejected() -> None:
    task = {
        "config": {"exchange": "binance", "instrument_ids": ["BTCUSDT.BINANCE"]},
        "backtest_config": {"exchange": "binance", "instrument_ids": ["ETHUSDT.BINANCE"]},
    }
    with pytest.raises(MigrationResolutionError, match="backtest_config 中不一致"):
        migrate_backtest_task_file(task, location="task:two-configs", default_venue=None, overrides=None)


def test_task_top_level_venue_and_mode_are_checked_even_without_top_symbols() -> None:
    with pytest.raises(MigrationResolutionError, match="venue 不一致"):
        migrate_backtest_task_file(
            {
                "exchange": "okx",
                "instrument_ids": ["BTCUSDT.BINANCE"],
                "config": {"exchange": "binance", "instrument_ids": ["BTCUSDT.BINANCE"]},
            },
            location="task:top-venue",
            default_venue=None,
            overrides=None,
        )
    with pytest.raises(MigrationResolutionError, match="trading_mode 不一致"):
        migrate_backtest_task_file(
            {
                "config": {"trading_mode": "spot", "instrument_ids": ["BTCUSDT.BINANCE"]},
                "backtest_config": {
                    "trading_mode": "futures",
                    "instrument_ids": ["BTCUSDT.BINANCE"],
                },
            },
            location="task:top-mode",
            default_venue=None,
            overrides=None,
        )


def test_result_explicit_id_must_belong_to_task() -> None:
    with pytest.raises(MigrationResolutionError, match="不在任务"):
        migrate_backtest_result(
            {"results": {"ETHUSDT.BINANCE_1h": {"timeframe": "1h"}}},
            instrument_ids=["BTCUSDT.BINANCE"],
            location="result:foreign-id",
        )


def test_underscore_raw_symbol_is_not_cut_at_first_underscore() -> None:
    migrated = migrate_backtest_result(
        {"results": {"BTC_USDT": {"symbol": "BTC_USDT"}}},
        instrument_ids=["BTCUSDT.BINANCE"],
        location="result:underscore",
    )
    assert "BTCUSDT.BINANCE" in migrated["results"]


def test_existing_nested_and_metadata_ids_must_belong_to_task() -> None:
    base = {
        "results": {
            "portfolio": {"positions": [{"instrument_id": "ETHUSDT.BINANCE"}]},
            "_meta": {"instrument_ids": ["ETHUSDT.BINANCE"]},
            "skipped_instrument_ids": {"ETHUSDT.BINANCE": "no data"},
        }
    }
    for location in ("position", "meta", "skipped"):
        data = json.loads(json.dumps(base))
        if location == "position":
            data["results"]["_meta"] = {}
            data["results"]["skipped_instrument_ids"] = {}
        elif location == "meta":
            data["results"]["portfolio"]["positions"] = []
            data["results"]["skipped_instrument_ids"] = {}
        else:
            data["results"]["portfolio"]["positions"] = []
            data["results"]["_meta"] = {}
        with pytest.raises(MigrationResolutionError, match="不在任务"):
            migrate_backtest_result(data, instrument_ids=["BTCUSDT.BINANCE"], location=f"result:foreign-{location}")


def test_task_top_level_futures_inherited_by_child_config() -> None:
    task = {
        "trading_mode": "futures",
        "config": {"exchange": "binance", "symbols": ["BTCUSDT"]},
    }
    migrated, ids = migrate_backtest_task_file(task, location="task:inherit-mode", default_venue=None, overrides=None)
    assert ids == ["BTCUSDT-PERP.BINANCE"]
    assert migrated["config"]["instrument_ids"] == ids


def test_task_existing_cn_equity_id_passes_mode_validation() -> None:
    task = {
        "trading_mode": "equity",
        "instrument_ids": ["600000.XSHG"],
        "config": {
            "trading_mode": "equity",
            "market": "cn_a",
            "instrument_ids": ["600000.XSHG"],
        },
    }
    migrated, ids = migrate_backtest_task_file(task, location="task:cn-a", default_venue=None, overrides=None)
    assert ids == ["600000.XSHG"]
    assert migrated["config"]["instrument_ids"] == ids


def test_task_existing_id_venue_must_match_recorded_exchange() -> None:
    task = {
        "exchange": "okx",
        "instrument_ids": ["BTCUSDT.BINANCE"],
        "config": {"instrument_ids": ["BTCUSDT.BINANCE"]},
    }
    with pytest.raises(MigrationResolutionError, match="venue 与任务记录|venue 与请求"):
        migrate_backtest_task_file(task, location="task:id-venue", default_venue=None, overrides=None)


def test_result_body_symbols_are_migrated_and_checked() -> None:
    migrated = migrate_backtest_result(
        {"results": {"symbols": ["BTC/USDT"], "instrument_ids": ["BTCUSDT.BINANCE"]}},
        instrument_ids=["BTCUSDT.BINANCE"],
        location="result:symbols",
    )
    body = migrated["results"]
    assert "symbols" not in body
    assert body["instrument_ids"] == ["BTCUSDT.BINANCE"]
    # 二次迁移保持相同结果。
    assert migrate_backtest_result(migrated, instrument_ids=["BTCUSDT.BINANCE"], location="result:symbols") == migrated
