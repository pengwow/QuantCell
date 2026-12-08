"""A 股回测配置校验测试（AC-5：非法组合在入口拒绝）。"""

import pytest
from pydantic import ValidationError

from backtest.schemas import BacktestConfig


def _cn_config(**overrides):
    base = dict(
        asset_class="stock",
        venue="XSHG",
        instrument_ids=["600000.XSHG"],
        start_time="2025-12-01",
        end_time="2025-12-05",
        interval="1d",
        capital_mode="per_symbol",
    )
    base.update(overrides)
    return BacktestConfig(**base)


def test_valid_cn_a_config():
    cfg = _cn_config(commission_rate=0.00025, stamp_duty_rate=0.0005, transfer_fee_rate=0.00001)
    assert cfg.asset_class == "stock"
    assert cfg.venue == "XSHG"
    assert cfg.commission_rate == 0.00025


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"venue": "XSHE"}, "venue"),
        ({"interval": "1h"}, "仅支持 interval=1d"),
        ({"capital_mode": "shared"}, "per_symbol"),
        ({"instrument_ids": ["688001.XSHG"]}, "不支持"),
        ({"instrument_ids": ["BTCUSDT.BINANCE"]}, "A 股市场标的"),
        ({"runner": "python"}, "runner=kernel"),
        ({"runner": "legacy"}, "runner=kernel"),
        (
            {"instrument_ids": ["600000.XSHG", "000001.XSHE"]},
            "同 venue",
        ),
    ],
)
def test_invalid_cn_a_combinations_rejected(overrides, match):
    with pytest.raises(ValidationError, match=match):
        _cn_config(**overrides)


def test_cn_a_rejects_margin_specs():
    from backtest.schemas import InstrumentMarginSpec

    with pytest.raises(ValidationError):
        _cn_config(margin_specs=[InstrumentMarginSpec(instrument_id="600000.XSHG", leverage=2.0, margin_mode="cross")])


def test_cn_a_allows_multiple_symbols_on_same_venue():
    cfg = _cn_config(instrument_ids=["600000.XSHG", "601318.XSHG"])
    assert len(cfg.instrument_ids) == 2


def test_crypto_requires_asset_class_and_venue():
    cfg = BacktestConfig(
        asset_class="crypto",
        venue="BINANCE",
        instrument_ids=["BTCUSDT.BINANCE"],
        start_time="2025-01-01",
        end_time="2025-01-02",
    )
    assert cfg.asset_class == "crypto"
    assert cfg.venue == "BINANCE"


@pytest.mark.parametrize("legacy", [{"trading_mode": "spot"}, {"market": "cn_a"}, {"base_currency": "USDT"}])
def test_legacy_backtest_fields_are_rejected(legacy):
    with pytest.raises(ValidationError, match="Extra inputs"):
        BacktestConfig(
            instrument_ids=["BTCUSDT.BINANCE"],
            start_time="2025-01-01",
            end_time="2025-01-02",
            **legacy,
        )
