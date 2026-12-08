from market.us.calendar import us_date_to_utc_ns, us_trade_days_between, us_trading_date


def test_weekends_excluded():
    days = us_trade_days_between("2025-12-01", "2025-12-07")
    assert "2025-12-06" not in days and "2025-12-07" not in days  # 周六日
    assert "2025-12-05" in days  # 周五


def test_christmas_holiday():
    days = us_trade_days_between("2025-12-24", "2025-12-26")
    assert "2025-12-25" not in days


def test_good_friday_2025():
    # 2025 耶稣受难日 = 4/18
    days = us_trade_days_between("2025-04-17", "2025-04-21")
    assert "2025-04-18" not in days


def test_juneteenth():
    days = us_trade_days_between("2025-06-18", "2025-06-20")
    assert "2025-06-19" not in days


def test_dst_timestamp_roundtrip():
    # 夏令时 6月 与 冬令时 12月，00:00 ET 的 UTC 偏移不同
    summer = us_date_to_utc_ns("2025-06-02")
    winter = us_date_to_utc_ns("2025-12-01")
    assert us_trading_date(summer) == "2025-06-02"
    assert us_trading_date(winter) == "2025-12-01"
    assert (summer % 86_400_000_000_000) != (winter % 86_400_000_000_000)  # UTC 时刻不同
