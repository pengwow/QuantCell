import pytest

from market.us.share import us_share_spec


def test_explicit_venue_ok():
    s = us_share_spec("AAPL.XNAS")
    assert s.venue == "XNAS" and s.currency == "USD" and s.lot_size == 1 and s.t_plus_one is False


def test_share_class_ticker():
    assert us_share_spec("BRK.B.XNYS").raw_symbol == "BRK.B"


def test_bare_ticker_rejected():
    with pytest.raises(ValueError, match=r"TICKER\.VENUE"):
        us_share_spec("AAPL")


def test_wrong_venue_rejected():
    with pytest.raises(ValueError, match="XNYS/XNAS"):
        us_share_spec("AAPL.XSHG")


def test_bad_ticker_rejected():
    with pytest.raises(ValueError, match="ticker"):
        us_share_spec("TOOLONG123.XNAS")
