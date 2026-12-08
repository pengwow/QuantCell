import pytest

from market.us import service
from market.us.calendar import us_date_to_utc_ns
from market.us.provider import UsDailyBar, UsKlineFetchError


def _bars(days):
    return [UsDailyBar(us_date_to_utc_ns(d), 10.0, 11.0, 9.0, 10.5, 100.0) for d in days]


def test_download_contract(db_session, monkeypatch):
    monkeypatch.setattr(service, "fetch_us_daily", lambda raw, s, e: _bars(["2025-12-01", "2025-12-02"]))
    out = service.download_us_daily(db_session, "AAPL.XNAS", "2025-12-01", "2025-12-02")
    assert out["adjust"] == "qfq" and out["currency"] == "USD" and out["rows_fetched"] == 2


def test_invalid_venue_400(db_session):
    with pytest.raises(ValueError):
        service.download_us_daily(db_session, "AAPL.XSHG", "2025-12-01", "2025-12-02")


def test_fetch_failure_propagates(db_session, monkeypatch):
    def boom(*a):
        raise UsKlineFetchError("network")

    monkeypatch.setattr(service, "fetch_us_daily", boom)
    with pytest.raises(UsKlineFetchError):
        service.download_us_daily(db_session, "AAPL.XNAS", "2025-12-01", "2025-12-02")
