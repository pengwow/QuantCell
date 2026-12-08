"""美股回测数据读取与门禁：qfq parquet + 日历完整性（无公司行为检测，qfq 已含）。"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import select

from collector.db.models import MarketDataDataset
from instrument_ids import to_raw_symbol
from market.base import require_active_equity_spec
from market.us import parquet_store
from market.us.calendar import us_trade_days_between, us_trading_date
from market.us.provider import UsKlineFetchError, _validate_ohlcv
from market.us.share import US_SPEC_VERSION, us_share_spec


class UsDataGateError(ValueError):
    """美股回测数据门禁失败。"""


def load_us_backtest_data(db, instrument_id: str, start: str, end: str) -> tuple[pd.DataFrame, dict]:
    spec = us_share_spec(instrument_id)
    # 函数内 import：避免 share↔profile 循环（profile 注册时反向引用 data 层）。
    from market.us.profile import US_PROFILE

    require_active_equity_spec(db, spec, US_PROFILE)
    start, end = str(start)[:10], str(end)[:10]

    frame = parquet_store.read_bars(spec.instrument_id)
    if frame.empty:
        raise UsDataGateError(f"{spec.instrument_id} 无可用美股日线（请先下载）")
    frame = frame.assign(trading_date=frame["timestamp"].map(parquet_store.trading_date))
    in_range = frame[(frame["trading_date"] >= start) & (frame["trading_date"] <= end)]
    if in_range.empty:
        raise UsDataGateError(f"{spec.instrument_id} 在 {start}~{end} 无可用美股日线")
    for row in in_range.itertuples(index=False):
        try:
            _validate_ohlcv(row.open, row.high, row.low, row.close, row.volume)
        except UsKlineFetchError as exc:
            raise UsDataGateError(f"{spec.instrument_id} {row.trading_date} OHLCV 非法: {exc}") from exc

    observed = list(in_range["trading_date"])
    _check_completeness(start, end, observed)

    datasets = db.scalars(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.source == "akshare_sina_us",
            MarketDataDataset.data_type == "kline",
            MarketDataDataset.interval == "1d",
            MarketDataDataset.adjust == "qfq",
        )
    ).all()
    if len(datasets) != 1:
        raise UsDataGateError(
            f"{spec.instrument_id} 的 akshare_sina_us/qfq/1d 数据集绑定必须唯一，实际 {len(datasets)} 条"
        )
    dataset = datasets[0]
    if dataset.venue != spec.venue or dataset.raw_symbol != spec.raw_symbol:
        raise UsDataGateError(f"{spec.instrument_id} 数据集 venue/raw 与规格不一致")
    if dataset.start_ts is None or dataset.end_ts is None:
        raise UsDataGateError(f"{spec.instrument_id} 数据集缺已下载区间")
    required = us_trade_days_between(start, end)
    if not required:
        raise UsDataGateError(f"{start}~{end} 内无 NYSE 交易日")
    if us_trading_date(dataset.start_ts) > required[0] or us_trading_date(dataset.end_ts) < required[-1]:
        raise UsDataGateError(
            f"{spec.instrument_id} 数据集区间未覆盖请求交易日 {required[0]}~{required[-1]}，请先完整下载"
        )

    df = pd.DataFrame(
        [
            {
                "timestamp": int(r.timestamp),
                "open": float(r.open),
                "high": float(r.high),
                "low": float(r.low),
                "close": float(r.close),
                "volume": float(r.volume),
            }
            for r in in_range.itertuples(index=False)
        ]
    )

    metadata = {
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "currency": spec.currency,
        "market": spec.market,
        "instrument_class": spec.instrument_class,
        "spec_version": US_SPEC_VERSION,
        "multiplier": str(spec.multiplier),
        "lot_size": spec.lot_size,
        "price_tick": str(spec.price_tick),
        "t_plus_one": spec.t_plus_one,
        "source": "akshare_sina_us",
        "adjust": "qfq",
        "interval": "1d",
        "row_count": len(df),
        "start_date": observed[0],
        "end_date": observed[-1],
        "provider_version": dataset.provider_version,
        "limitations": [
            "前复权（qfq）含拆股与分红，近似总回报口径，非历史可成交价",
            "qfq 随下载时点重算；本快照冻结于 provider_version + fetched_at，重下会整体平移",
            "未含逐股 FINRA TAF；监管费按卖出名义价值近似",
            "仅日线，未模拟盘前盘后/碎股/PDT",
        ],
    }
    return df, metadata


def _check_completeness(start: str, end: str, observed: list[str]) -> None:
    if start > end:
        raise UsDataGateError(f"回测开始日 {start} 不能晚于结束日 {end}")
    expected = us_trade_days_between(start, end)
    if not expected:
        raise UsDataGateError(f"{start}~{end} 内无 NYSE 交易日")
    obs = [str(d)[:10] for d in observed]
    if len(obs) != len(set(obs)):
        raise UsDataGateError("同一交易日存在重复 bar")
    obs_set = set(obs)
    extra = [d for d in obs if not (start <= d <= end) or d not in set(expected)]
    if extra:
        raise UsDataGateError(f"存在区间外或非交易日 bar: {', '.join(sorted(set(extra))[:20])}")
    missing = [d for d in expected if d not in obs_set]
    if missing:
        raise UsDataGateError(
            f"缺少交易日数据: {', '.join(missing[:20])}" + (f" 等 {len(missing)} 个" if len(missing) > 20 else "")
        )


def load_us_backtest_batch(
    db, instrument_ids: list[str], start: str, end: str
) -> tuple[dict[str, dict], dict[str, dict]]:
    """批量准备美股回测数据。模块属性调用 load_us_backtest_data 保留 monkeypatch 点。"""
    loaded: dict[str, dict] = {}
    metadata: dict[str, dict] = {}
    for instrument_id in instrument_ids:
        raw_symbol = to_raw_symbol(instrument_id)
        df, meta = load_us_backtest_data(db, instrument_id, start, end)
        loaded[instrument_id] = {
            "data": df,
            "features": None,
            "feature_dataframe": None,
            "data_type": "kline",
            "instrument_id": instrument_id,
            "raw_symbol": raw_symbol,
            "market_metadata": meta,
        }
        metadata[instrument_id] = meta
    return loaded, metadata
