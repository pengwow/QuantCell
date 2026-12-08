import pandas as pd
import pytest

from collector.db.models import MarketDataDataset
from market.base import register_equity_spec
from market.us import parquet_store
from market.us.calendar import us_date_to_utc_ns
from market.us.data import UsDataGateError, load_us_backtest_data
from market.us.share import us_share_spec


def _seed(db, days):
    spec = us_share_spec("AAPL.XNAS")
    register_equity_spec(db, spec)
    ts = [us_date_to_utc_ns(d) for d in days]
    df = pd.DataFrame(
        [
            {
                "timestamp": t,
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "volume": 100.0,
                "source": "akshare_sina_us",
            }
            for t in ts
        ]
    )
    parquet_store.save_bars("AAPL.XNAS", df)
    db.add(
        MarketDataDataset(
            instrument_id="AAPL.XNAS",
            venue="XNAS",
            raw_symbol="AAPL",
            source="akshare_sina_us",
            data_type="kline",
            interval="1d",
            adjust="qfq",
            start_ts=ts[0],
            end_ts=ts[-1],
            provider_version="akshare_sina_us",
        )
    )
    db.flush()


def test_load_ok_and_qfq_disclosure(db_session):
    days = ["2025-12-01", "2025-12-02", "2025-12-03"]
    _seed(db_session, days)
    df, meta = load_us_backtest_data(db_session, "AAPL.XNAS", "2025-12-01", "2025-12-03")
    assert len(df) == 3
    assert meta["adjust"] == "qfq" and meta["currency"] == "USD" and meta["t_plus_one"] is False
    assert any("前复权" in s for s in meta["limitations"])


def test_missing_trade_day_blocks(db_session):
    _seed(db_session, ["2025-12-01", "2025-12-03"])  # 缺 12-02
    with pytest.raises(UsDataGateError, match="缺少交易日"):
        load_us_backtest_data(db_session, "AAPL.XNAS", "2025-12-01", "2025-12-03")


def test_unregistered_blocks(db_session):
    with pytest.raises(ValueError, match="尚未注册"):
        load_us_backtest_data(db_session, "AAPL.XNAS", "2025-12-01", "2025-12-03")
