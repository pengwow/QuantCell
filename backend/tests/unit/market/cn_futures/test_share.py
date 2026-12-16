"""商品期货身份/映射/规格：郑商所三位年月、主力序列拒绝、profile 注册。"""

from __future__ import annotations

from datetime import date

import pytest

from market.cn_futures.share import (
    cn_futures_raw_symbol,
    cn_futures_spec,
    czce_to_four,
    czce_to_three,
    futures_spec,
    product_of_raw,
    provider_symbol,
    sina_symbol,
)


def test_czce_three_to_four_round_trip():
    assert czce_to_four("SR605", today=date(2026, 12, 16)) == "SR2605"
    assert czce_to_four("AP701", today=date(2026, 12, 16)) == "AP2701"
    assert czce_to_three("SR2605") == "SR605"
    assert czce_to_three("AP2701") == "AP701"
    # 非标准代码原样返回，不猜
    assert czce_to_four("RB2605") == "RB2605"
    assert czce_to_three("SR605") == "SR605"


def test_provider_and_sina_symbols():
    assert provider_symbol("CZCE", "SR2605") == "SR605"
    assert provider_symbol("CZCE", "SR605") == "SR605"
    assert provider_symbol("SHFE", "rb2605") == "RB2605"
    assert sina_symbol("CZCE", "SR605") == czce_to_four("SR605")
    assert sina_symbol("DCE", "m2605") == "M2605"


def test_product_of_raw():
    assert product_of_raw("rb2605") == "rb"
    assert product_of_raw("SR605") == "sr"
    with pytest.raises(ValueError):
        product_of_raw("rb")


def test_main_series_id_is_not_a_contract():
    with pytest.raises(ValueError):
        cn_futures_raw_symbol("rb.SHFE")
    with pytest.raises(ValueError):
        cn_futures_spec("rb.SHFE")
    raw, venue = cn_futures_raw_symbol("rb2605.SHFE")
    assert (raw, venue) == ("RB2605", "SHFE")


def test_commodity_venue_required():
    with pytest.raises(ValueError):
        cn_futures_raw_symbol("IF2512", venue="CFFEX")
    with pytest.raises(ValueError):
        cn_futures_raw_symbol("rb2605", venue="BINANCE")


def test_spec_dispatch_by_venue():
    commodity = futures_spec("rb2605.SHFE")
    assert commodity.market == "cn_futures" and commodity.venue == "SHFE"
    cffex = futures_spec("IF2512.CFFEX")
    assert cffex.market == "cffex_if" and cffex.venue == "CFFEX"


def test_cn_futures_profile_registered():
    from market.base import profile_for_venue
    from market.cn_futures.profile import CN_FUTURES_PROFILE

    assert profile_for_venue("SHFE").market == "cn_futures"
    assert profile_for_venue("DCE").market == "cn_futures"
