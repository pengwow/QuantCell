"""商品期货日线落盘与回测数据准备。

单合约下载与批量采集共用 ``persist_bars``，保证列、dataset 绑定和幂等口径一致。
"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import select

from collector.db.models import MarketDataDataset

from . import parquet_store, provider
from .share import (
    CnFuturesIdentityError,
    register_cn_futures_spec,
    spec_from_directory,
)


def _bind_dataset(db, spec, source: str, start_ts: int, end_ts: int) -> MarketDataDataset:
    dataset = db.scalar(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.source == source,
            MarketDataDataset.data_type == "kline",
            MarketDataDataset.interval == "1d",
            MarketDataDataset.adjust == "raw",
        )
    )
    if dataset is None:
        dataset = MarketDataDataset(
            instrument_id=spec.instrument_id,
            venue=spec.venue,
            raw_symbol=spec.raw_symbol,
            source=source,
            data_type="kline",
            interval="1d",
            adjust="raw",
            start_ts=start_ts,
            end_ts=end_ts,
            provider_version=provider.PROVIDER_VERSION,
        )
        db.add(dataset)
    else:
        dataset.start_ts = min(dataset.start_ts or start_ts, start_ts)
        dataset.end_ts = max(dataset.end_ts or end_ts, end_ts)
        dataset.provider_version = provider.PROVIDER_VERSION
    return dataset


def persist_bars(db, spec, frame: pd.DataFrame, *, source: str, base_dir=None) -> dict:
    """单合约落盘 + 双表注册 + dataset 绑定（调用方提交）。"""
    incoming = frame.drop(columns=[column for column in ("_product", "trading_date") if column in frame.columns])
    incoming = incoming.copy()
    incoming["source"] = source
    added = parquet_store.save_bars(spec.instrument_id, incoming, base_dir=base_dir)
    register_cn_futures_spec(db, spec)
    _bind_dataset(db, spec, source, int(incoming["timestamp"].min()), int(incoming["timestamp"].max()))
    db.flush()
    return {
        "instrument_id": spec.instrument_id,
        "rows_fetched": len(incoming),
        "rows_added": added,
    }


def download_cn_futures_daily(
    db,
    instrument_id: str,
    start_date: str,
    end_date: str,
    *,
    base_dir=None,
) -> dict:
    """单合约日线下载（诊断/脚本入口）；区间必须落在目录生命周期内。"""
    start, end = _validate_natural_days(start_date, end_date)
    spec = spec_from_directory(db, instrument_id)
    _validate_window(spec, start, end)
    frame, source = provider.contract_daily_frame(spec.venue, spec.raw_symbol, start, end)
    if frame.empty:
        raise provider.CnFuturesDataError(f"{spec.instrument_id} {start}~{end} 未取得任何日线")
    persisted = persist_bars(db, spec, frame, source=source, base_dir=base_dir)
    return {
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "source": source,
        "provider": provider.PROVIDER,
        "provider_version": provider.PROVIDER_VERSION,
        "requested_start": start,
        "requested_end": end,
        **persisted,
    }


def _validate_natural_days(start_date: str, end_date: str) -> tuple[str, str]:
    from datetime import date

    try:
        start = date.fromisoformat(str(start_date)[:10])
        end = date.fromisoformat(str(end_date)[:10])
    except (TypeError, ValueError) as exc:
        raise provider.CnFuturesDataError(f"日期必须为 YYYY-MM-DD: {start_date!r}~{end_date!r}") from exc
    if start > end:
        raise provider.CnFuturesDataError(f"结束日期 {end} 早于开始日期 {start}")
    return start.isoformat(), end.isoformat()


def _validate_window(spec, start: str, end: str) -> None:
    if spec.last_trade_date and end > spec.last_trade_date:
        raise provider.CnFuturesDataError(
            f"{spec.instrument_id} 请求结束日 {end} 晚于最后交易日 {spec.last_trade_date}；不能采集到期后行情"
        )
    if spec.listed_at and start < spec.listed_at:
        raise provider.CnFuturesDataError(f"{spec.instrument_id} 请求开始日 {start} 早于上市日 {spec.listed_at}")


def fetch_symbol_frames(
    symbols: list[str], start: str, end: str
) -> tuple[dict[str, pd.DataFrame], dict[str, str], dict[str, str]]:
    """按交易所批量取日线：官方接口每所一次，DCE 逐合约走新浪。"""
    from instrument_ids import InstrumentId

    frames: dict[str, pd.DataFrame] = {}
    sources: dict[str, str] = {}
    errors: dict[str, str] = {}
    groups: dict[str, list[str]] = {}
    for instrument_id in symbols:
        try:
            venue = InstrumentId(instrument_id).venue
        except ValueError as exc:
            errors[instrument_id] = str(exc)
            continue
        groups.setdefault(venue, []).append(instrument_id)

    for venue, instrument_ids in groups.items():
        source = provider.source_for(venue)
        if venue == "DCE":
            for instrument_id in instrument_ids:
                try:
                    raw = instrument_id.rsplit(".", 1)[0]
                    raw_frame = provider._normalize_sina(
                        provider.fetch_sina_daily(venue, raw), provider.provider_symbol(venue, raw)
                    )
                    frames[instrument_id] = provider.normalize_frame(
                        raw_frame,
                        instrument_id=instrument_id,
                        venue=venue,
                        source=source,
                        start=start,
                        end=end,
                    )
                    sources[instrument_id] = source
                except Exception as exc:  # 单合约失败不影响其他合约
                    errors[instrument_id] = str(exc)
            continue

        try:
            raw_frame = provider.fetch_daily_frame(venue, start, end)
        except Exception as exc:
            for instrument_id in instrument_ids:
                errors[instrument_id] = str(exc)
            continue
        for instrument_id in instrument_ids:
            try:
                frames[instrument_id] = provider.normalize_frame(
                    raw_frame,
                    instrument_id=instrument_id,
                    venue=venue,
                    source=source,
                    start=start,
                    end=end,
                )
                sources[instrument_id] = source
            except Exception as exc:
                errors[instrument_id] = str(exc)
    return frames, sources, errors


# =================== 回测数据准备 ===================


def prepare_cn_futures_data(
    db,
    spec,
    start: str,
    end: str,
    *,
    calendar_dates: list[str] | set[str] | tuple[str, ...],
    base_dir=None,
):
    """校验单合约并返回有效区间 standard frame + 追溯 metadata。"""
    from market.cffex_if.gate import CffexCalendar, effective_window, validate_frame

    directory = spec_from_directory(db, spec.instrument_id)
    listed = directory.listed_at.isoformat() if directory.listed_at else None
    expiry = directory.expiry.isoformat() if directory.expiry else None
    if not expiry:
        raise CnFuturesIdentityError(f"{spec.instrument_id} 缺少最后交易日，不能回测；先同步/采集得到精确到期日")
    window = effective_window(start, end, listed or start, expiry)
    effective_start, effective_end = window["effective_start"], window["effective_end"]

    calendar = CffexCalendar.build(calendar_dates)
    if not calendar.covers(effective_start, effective_end):
        raise ValueError(
            f"{spec.instrument_id} 交易日历未覆盖 {effective_start}~{effective_end}"
            f"（来源覆盖 {calendar.first}~{calendar.last}），无法证明数据完整"
        )
    expected_days = calendar.between(effective_start, effective_end)
    if not expected_days:
        raise ValueError(f"{spec.instrument_id} 有效区间 {effective_start}~{effective_end} 没有交易日")

    datasets = db.scalars(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.data_type == "kline",
            MarketDataDataset.interval == "1d",
            MarketDataDataset.adjust == "raw",
        )
    ).all()
    if len(datasets) != 1:
        raise ValueError(f"{spec.instrument_id} 的 raw/1d 唯一数据集绑定要求失败：实际 {len(datasets)} 条")
    dataset = datasets[0]
    frame = parquet_store.read_bars(spec.instrument_id, base_dir=base_dir)
    if frame.empty:
        raise ValueError(f"{spec.instrument_id} 绑定存在但 Parquet 无数据，请重新下载")
    frame = frame.copy()
    frame["_trade_date"] = [parquet_store.ns_to_trade_date(int(ts)) for ts in frame["timestamp"]]
    frame = frame[(frame["_trade_date"] >= effective_start) & (frame["_trade_date"] <= effective_end)].drop(
        columns=["_trade_date"]
    )
    frame = frame.sort_values("timestamp").reset_index(drop=True)
    validate_frame(frame, spec.instrument_id, expected_days)

    standard = pd.DataFrame(
        {
            "timestamp": frame["timestamp"].astype("int64"),
            "open": frame["open"].astype(float),
            "high": frame["high"].astype(float),
            "low": frame["low"].astype(float),
            "close": frame["close"].astype(float),
            "volume": frame["volume"].astype(float),
            "amount": frame["amount"].astype(float) if "amount" in frame else 0.0,
            "open_interest": frame["open_interest"].astype(float),
            "settle": frame["settle"].astype(float),
            "pre_settle": frame["pre_settle"].astype(float),
            "turnover": frame["turnover"].astype(float),
        }
    )
    metadata = {
        **window,
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "market": spec.market,
        "instrument_class": spec.instrument_class,
        "listed_at": listed,
        "last_trade_date": expiry,
        "currency": "CNY",
        "settlement_currency": "CNY",
        "multiplier": str(spec.multiplier),
        "lot_size": spec.lot_size,
        "price_tick": str(spec.price_tick),
        "source": dataset.source,
        "provider_version": dataset.provider_version,
        "adjust": "raw",
        "interval": "1d",
        "row_count": len(standard),
        "first_trade_date": expected_days[0],
        "last_trade_date_in_data": expected_days[-1],
        "turnover_unit": provider.TURNOVER_UNIT,
        "daily_settlement": True,
        "cash_settlement": False,
    }
    return standard, metadata


def load_cn_futures_backtest_batch(db, instrument_ids: list[str], start: str, end: str):
    """批量准备商品期货回测数据；交易日历复用国内期货（与 CFFEX 同源）。"""
    from market.cffex_if import provider as cffex_provider

    calendar_dates = cffex_provider.fetch_trade_calendar()
    loaded: dict[str, dict] = {}
    metadata: dict[str, dict] = {}
    for instrument_id in instrument_ids:
        spec = spec_from_directory(db, instrument_id)
        standard, item = prepare_cn_futures_data(db, spec, start, end, calendar_dates=calendar_dates)
        loaded[instrument_id] = {
            "data": standard,
            "features": None,
            "feature_dataframe": None,
            "data_type": "kline",
            "instrument_id": instrument_id,
            "raw_symbol": spec.raw_symbol,
            "market_metadata": item,
        }
        metadata[instrument_id] = item
    return loaded, metadata
