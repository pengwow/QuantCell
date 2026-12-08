import pytest

from market.base import MARKET_PROFILES, VENUE_TO_PROFILE, profile_for_instrument, profile_for_venue


def test_cn_a_profile_registered_for_both_venues():
    from market.cn_a.profile import CN_A_PROFILE

    assert profile_for_venue("XSHG").market == "cn_a"
    assert profile_for_venue("XSHE").currency == "CNY"
    assert profile_for_instrument("600000.XSHG").market == "cn_a"


def test_unknown_venue_is_rejected_explicitly():
    from market.cn_a.profile import CN_A_PROFILE  # 触发注册
    from market.us.profile import US_PROFILE  # 触发注册

    # XNYS/XNAS 已接入美股；真正未接入的 venue 仍须明确拒绝，不默认 crypto。
    assert profile_for_venue("XNYS").market == "us"
    with pytest.raises(ValueError, match="尚未接入"):
        profile_for_venue("XBER")
    with pytest.raises(ValueError, match="尚未接入"):
        profile_for_instrument("AAPL.XBER")


def test_duplicate_market_registration_rejected():
    from market.base import register_profile
    from market.cn_a.profile import CN_A_PROFILE

    with pytest.raises(ValueError, match="已注册"):
        register_profile(CN_A_PROFILE)
