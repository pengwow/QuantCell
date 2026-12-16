"""市场选择默认值与纯函数测试。"""

from markets.selection import MarketSelection, default_selection, is_supported


def test_worker_crypto_has_two_ready_venues_so_no_default():
    # BINANCE / OKX 永续同时 ready 后不再替用户猜交易所
    assert default_selection("worker", "crypto") is None


def test_worker_crypto_okx_swap_is_supported():
    assert is_supported("worker", MarketSelection("crypto", "OKX", "swap")) is True


def test_backtest_crypto_has_multiple_candidates_so_no_default():
    assert default_selection("backtest", "crypto") is None


def test_backtest_stock_has_two_venues_so_no_default():
    assert default_selection("backtest", "stock") is None


def test_worker_stock_has_no_ready_market():
    assert default_selection("worker", "stock") is None


def test_is_supported_wraps_matrix():
    assert is_supported("research", MarketSelection("crypto", "OKX", "spot")) is True
    assert is_supported("worker", MarketSelection("crypto", "OKX", "swap")) is True
    assert is_supported("worker", MarketSelection("crypto", "OKX", "spot")) is False
