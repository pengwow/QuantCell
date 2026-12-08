"""美股日线下载服务：校验→注册规格→qfq fetch→幂等落库→登记 dataset。"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
from sqlalchemy import select

from collector.db.models import MarketDataDataset
from market.base import register_equity_spec
from market.us import parquet_store
from market.us.provider import PROVIDER_VERSION, fetch_us_daily
from market.us.share import us_share_spec


def _validate_range(start_date: str, end_date: str) -> tuple[str, str]:
    try:
        s = datetime.strptime(start_date, "%Y-%m-%d")
        e = datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"日期必须为 YYYY-MM-DD: {start_date!r}~{end_date!r}") from exc
    if s > e:
        raise ValueError(f"结束日期 {end_date} 早于开始日期 {start_date}")
    return start_date, end_date


def download_us_daily(db, instrument_id: str, start_date: str, end_date: str) -> dict:
    spec = us_share_spec(instrument_id)
    register_equity_spec(db, spec)
    start, end = _validate_range(start_date, end_date)
    bars = fetch_us_daily(spec.raw_symbol, start, end)
    frame = pd.DataFrame(
        [
            {
                "timestamp": b.timestamp,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "amount": None,
                "source": PROVIDER_VERSION,
            }
            for b in bars
        ]
    )
    added = parquet_store.save_bars(spec.instrument_id, frame)
    # 登记/更新 dataset 区间（幂等）：同一标的同源同周期同复权只保留一条绑定。
    ds = db.scalar(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.source == PROVIDER_VERSION,
            MarketDataDataset.data_type == "kline",
            MarketDataDataset.interval == "1d",
            MarketDataDataset.adjust == "qfq",
        )
    )
    start_ts, end_ts = bars[0].timestamp, bars[-1].timestamp
    if ds is None:
        db.add(
            MarketDataDataset(
                instrument_id=spec.instrument_id,
                venue=spec.venue,
                raw_symbol=spec.raw_symbol,
                source=PROVIDER_VERSION,
                data_type="kline",
                interval="1d",
                adjust="qfq",
                start_ts=start_ts,
                end_ts=end_ts,
                provider_version=PROVIDER_VERSION,
            )
        )
    else:
        ds.start_ts = min(ds.start_ts or start_ts, start_ts)
        ds.end_ts = max(ds.end_ts or end_ts, end_ts)
        ds.provider_version = PROVIDER_VERSION
    db.flush()
    return {
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "source": PROVIDER_VERSION,
        "data_type": "kline",
        "interval": "1d",
        "adjust": "qfq",
        "currency": spec.currency,
        "start_date": start,
        "end_date": end,
        "rows_fetched": len(bars),
        "rows_added": added,
    }
