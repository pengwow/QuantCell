"""A 股（沪深主板）标的身份与规格映射测试。

覆盖 AC-1：主板代码精确映射、不支持板块显式拒绝、venue 一致性校验，
以及 Equity 规格（CNY / 股数 / lot=100 / T+1 / multiplier=1）的构造。
规则只适用于沪深主板普通 A 股，不泛化为全市场代码猜测。
"""

from decimal import Decimal

import pytest

from market.cn_a.share import (
    EquityInstrumentSpec,
    cn_a_share_instrument_id,
    cn_a_share_spec,
)


@pytest.mark.parametrize(
    ("raw_code", "expected_venue"),
    [
        ("600000", "XSHG"),  # 浦发银行
        ("601398", "XSHG"),  # 工商银行
        ("603259", "XSHG"),  # 药明康德
        ("605001", "XSHG"),  # 威奥股份（605 新代码段）
        ("000001", "XSHE"),  # 平安银行
        ("002594", "XSHE"),  # 比亚迪（深主板）
        ("003001", "XSHE"),  # 中岩大地（003 新代码段）
    ],
)
def test_main_board_codes_map_to_expected_venue(raw_code: str, expected_venue: str) -> None:
    parsed = cn_a_share_instrument_id(raw_code)
    assert parsed.venue == expected_venue
    assert str(parsed) == f"{raw_code}.{expected_venue}"
    assert parsed.symbol == raw_code


@pytest.mark.parametrize(
    "unsupported_code",
    [
        "688001",  # 科创板（华兴源创）
        "689009",  # 科创板 CDR 段
        "300750",  # 创业板（宁德时代）
        "301236",  # 创业板注册制段
        "430047",  # 北交所/新三板
        "830799",  # 北交所
        "900901",  # 沪市 B 股
        "200002",  # 深市 B 股
    ],
)
def test_unsupported_boards_are_rejected(unsupported_code: str) -> None:
    with pytest.raises(ValueError, match="不支持"):
        cn_a_share_instrument_id(unsupported_code)


@pytest.mark.parametrize("bad_code", ["60000", "6000000", "ABCDEF", "60000A", "", "600 00"])
def test_non_six_digit_codes_are_rejected(bad_code: str) -> None:
    with pytest.raises(ValueError):
        cn_a_share_instrument_id(bad_code)


def test_explicit_venue_must_match_code_prefix() -> None:
    # venue 与代码段推导一致时通过
    assert str(cn_a_share_instrument_id("600000", venue="XSHG")) == "600000.XSHG"
    assert str(cn_a_share_instrument_id("000001", venue="XSHE")) == "000001.XSHE"
    # venue 冲突必须拒绝，不能按调用方参数静默改写市场归属
    with pytest.raises(ValueError, match="不一致"):
        cn_a_share_instrument_id("600000", venue="XSHE")
    with pytest.raises(ValueError, match="不一致"):
        cn_a_share_instrument_id("000001", venue="XSHG")
    # 非 A 股 venue 直接拒绝
    with pytest.raises(ValueError):
        cn_a_share_instrument_id("600000", venue="BINANCE")


def test_equity_spec_fields_for_cn_main_board() -> None:
    spec = cn_a_share_spec("600000.XSHG")
    assert isinstance(spec, EquityInstrumentSpec)
    assert spec.instrument_id == "600000.XSHG"
    assert spec.raw_symbol == "600000"
    assert spec.venue == "XSHG"
    assert spec.instrument_class == "equity"
    assert spec.market == "cn_a"
    assert spec.currency == "CNY"
    assert spec.multiplier == Decimal(1)
    assert spec.lot_size == 100
    assert spec.price_tick == Decimal("0.01")
    assert spec.t_plus_one is True
    assert spec.interval == "1d"


def test_spec_rejects_non_cn_equity_ids() -> None:
    with pytest.raises(ValueError):
        cn_a_share_spec("BTCUSDT.BINANCE")
    # 六位代码在 A 股边界内按代码段推导 venue 是明确规则，可成功构造
    assert cn_a_share_spec("600000").instrument_id == "600000.XSHG"
    with pytest.raises(ValueError, match="不支持"):
        cn_a_share_spec("688001.XSHG")
