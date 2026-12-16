"""CFFEX IF 下载编排：官方参数/日线 → 原子 parquet 合并 → dataset 绑定。"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date

import pandas as pd
from sqlalchemy import select

from collector.db.models import MarketDataDataset
from market.cffex_if import parquet_store, provider
from market.cffex_if.share import (
    DATASET_SOURCE,
    PRICE_TICK,
    cffex_if_spec,
    index_future_rules,
    register_cffex_if_spec,
)


def _calendar_days(start: str, end: str) -> list[str]:
    """下载按周一至周五请求官方端点；法定节假日空响应不写 bar。

    这是下载层的最小请求日历，不是回测完整性日历。回测 Task 4 会用交易所
    交易日历识别“应有 bar 却缺失”，因此这里不能把周末/节假日补成行情。
    """
    return [day for day in provider.natural_days(start, end) if date.fromisoformat(day).weekday() < 5]


def _bind_dataset(db, spec, start_ts: int, end_ts: int) -> MarketDataDataset:
    """幂等绑定 ``cffex_official/raw/1d`` 唯一数据集；回测门禁依赖这条记录。"""
    dataset = db.scalar(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.source == DATASET_SOURCE,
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
            source=DATASET_SOURCE,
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


def persist_cffex_bars(db, spec, bars: list, *, base_dir=None) -> dict:
    """单合约落盘：parquet 合并 → 双表注册 → dataset 绑定（全部成功后由调用方提交）。

    单合约下载与批量采集共用这一出口，保证两条链路的列、绑定和幂等口径一致。
    """
    frame = pd.DataFrame([asdict(bar) for bar in bars]).drop(columns=["trade_date"])
    # CFFEX 成交额是「万元」；amount 按 CNY 同列写入，避免全空列被质量检查
    # 判成缺失值（turnover 仍保留交易所原始万元口径）。
    frame["amount"] = pd.to_numeric(frame["turnover"], errors="coerce") * 10_000
    frame["source"] = DATASET_SOURCE
    # 先完成全部网络/解析再落盘；save_bars 按 timestamp 保留本次修正值。
    added = parquet_store.save_bars(spec.instrument_id, frame, base_dir=base_dir)
    register_cffex_if_spec(db, spec)
    _bind_dataset(db, spec, min(bar.timestamp for bar in bars), max(bar.timestamp for bar in bars))
    db.flush()
    return {
        "instrument_id": spec.instrument_id,
        "rows_fetched": len(bars),
        "rows_added": added,
        "first_trade_date": bars[0].trade_date,
        "last_trade_date_in_data": bars[-1].trade_date,
    }


def download_cffex_if_daily(
    db,
    instrument_id: str,
    start_date: str,
    end_date: str,
    *,
    base_dir=None,
    fetch_daily=provider.fetch_daily_bar,
    fetch_contract=provider.fetch_contract_dates,
) -> dict:
    start, end = provider.validate_natural_days(start_date, end_date)
    initial = cffex_if_spec(instrument_id)
    raw = initial.raw_symbol

    # 查询日必须在合约生命周期内；优先用请求起点，避免到期后查询参数为空。
    query_day = start
    listed, expiry = fetch_contract(raw, query_day)
    spec = cffex_if_spec(instrument_id, listed_at=listed, last_trade_date=expiry, expiry_source="official")
    if end > expiry:
        raise provider.CffexDataError(
            f"{instrument_id} 请求结束日 {end} 晚于官方最后交易日 {expiry}；下载区间不能包含到期后的不存在行情"
        )
    if start < listed:
        raise provider.CffexDataError(f"{instrument_id} 请求开始日 {start} 早于官方上市日 {listed}")

    bars = []
    missing_days = []
    for day in _calendar_days(start, end):
        bar = fetch_daily(raw, day)
        if bar is None:
            # 工作日空响应可能是法定假日，也可能是上游缺数据；记录下来，
            # 是否允许由回测日历完整性门禁决定，不在下载层伪造成功覆盖。
            missing_days.append(day)
            continue
        bars.append(bar)
    if not bars:
        raise provider.CffexDataError(f"{instrument_id} {start}~{end} 未取得任何官方日线；工作日空响应: {missing_days}")

    persisted = persist_cffex_bars(db, spec, bars, base_dir=base_dir)
    return {
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": raw,
        "source": DATASET_SOURCE,
        "provider": provider.PROVIDER,
        "provider_version": provider.PROVIDER_VERSION,
        "turnover_unit": provider.TURNOVER_UNIT,
        "data_type": "kline",
        "interval": "1d",
        "adjust": "raw",
        "currency": "CNY",
        "multiplier": int(index_future_rules(raw).multiplier),
        "price_tick": float(PRICE_TICK),
        "last_trade_date": expiry,
        "listed_at": listed,
        "requested_start": start,
        "requested_end": end,
        "rows_fetched": persisted["rows_fetched"],
        "rows_added": persisted["rows_added"],
        "empty_weekdays": missing_days,
        "first_trade_date": persisted["first_trade_date"],
        "last_trade_date_in_data": persisted["last_trade_date_in_data"],
    }
