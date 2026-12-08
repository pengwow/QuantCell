import pandas as pd

from market.us import parquet_store
from market.us.calendar import us_date_to_utc_ns


def test_save_read_roundtrip():
    ts = us_date_to_utc_ns("2025-12-01")
    df = pd.DataFrame(
        [
            {
                "timestamp": ts,
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "volume": 100.0,
                "amount": None,
                "source": "akshare_sina_us",
            }
        ]
    )
    added = parquet_store.save_bars("AAPL.XNAS", df)
    assert added == 1
    out = parquet_store.read_bars("AAPL.XNAS")
    assert len(out) == 1 and out.iloc[0]["close"] == 10.5
    assert parquet_store.trading_date(int(out.iloc[0]["timestamp"])) == "2025-12-01"


def test_dedup_keeps_last():
    ts = us_date_to_utc_ns("2025-12-01")
    df1 = pd.DataFrame([{"timestamp": ts, "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 100.0}])
    df2 = pd.DataFrame([{"timestamp": ts, "open": 10.0, "high": 12.0, "low": 9.0, "close": 11.5, "volume": 200.0}])
    parquet_store.save_bars("AAPL.XNAS", df1)
    parquet_store.save_bars("AAPL.XNAS", df2)
    out = parquet_store.read_bars("AAPL.XNAS")
    assert len(out) == 1 and out.iloc[0]["close"] == 11.5


def test_share_class_ticker_path():
    # BRK.B 内部含点：_split 须用 rpartition，venue=XNYS、raw=BRK.B，
    # 否则 partition 会误拆成 venue=B.XNYS/raw=BRK 存错路径。
    ts = us_date_to_utc_ns("2025-12-01")
    df = pd.DataFrame([{"timestamp": ts, "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 100.0}])
    parquet_store.save_bars("BRK.B.XNYS", df)
    path = parquet_store.instrument_path("BRK.B.XNYS")
    assert path.parent.parent.parent.name == "XNYS"  # stock/XNYS/klines/1d
    assert path.stem == "BRK.B"
    out = parquet_store.read_bars("BRK.B.XNYS")
    assert len(out) == 1 and out.iloc[0]["close"] == 10.5
