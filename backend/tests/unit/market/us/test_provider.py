import json
from pathlib import Path

import pandas as pd
import pytest

from market.us import provider

FIX = Path(__file__).resolve().parents[3] / "fixtures" / "akshare_us"


def _sample_df():
    payload = json.loads((FIX / "stock_us_hist_sina_AAPL_qfq.json").read_text())
    return pd.DataFrame(payload["rows"], columns=payload["columns"])


def test_normalize_filters_and_validates():
    df = _sample_df()
    days = [str(d)[:10] for d in df["date"]]
    bars = provider.normalize_us_daily(df, days[0], days[-1])
    assert len(bars) == len(df)
    assert all(b.timestamp > 0 and b.close > 0 for b in bars)


def test_fetch_monkeypatched(monkeypatch):
    df = _sample_df()
    import akshare as ak

    monkeypatch.setattr(ak, "stock_us_hist_sina", lambda **kw: df)
    days = [str(d)[:10] for d in df["date"]]
    bars = provider.fetch_us_daily("AAPL", days[0], days[-1])
    assert bars


def test_missing_column_rejected():
    df = _sample_df().drop(columns=["volume"])
    with pytest.raises(provider.UsKlineFetchError, match="缺列"):
        provider.normalize_us_daily(df, "2025-01-01", "2025-12-31")


def test_empty_rejected():
    with pytest.raises(provider.UsKlineFetchError):
        provider.normalize_us_daily(
            pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"]),
            "2025-01-01",
            "2025-12-31",
        )
