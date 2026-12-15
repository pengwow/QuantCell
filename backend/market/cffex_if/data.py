"""CFFEX IF 批量回测数据准备。"""

from __future__ import annotations

from market.cffex_if import provider
from market.cffex_if.gate import prepare_cffex_if_data


def load_cffex_if_backtest_batch(
    db,
    instrument_ids: list[str],
    start: str,
    end: str,
) -> tuple[dict[str, dict], dict[str, dict]]:
    """同一批次共用一份交易所日历，逐合约独立执行有效期/数据门禁。"""
    # 日历网络失败直接终止整批，不能降级成“没有缺失日期”。
    calendar_dates = provider.fetch_trade_calendar()
    loaded: dict[str, dict] = {}
    metadata: dict[str, dict] = {}
    for instrument_id in instrument_ids:
        from market.cffex_if.share import cffex_if_spec

        spec = cffex_if_spec(instrument_id)
        frame, meta = prepare_cffex_if_data(db, spec, start, end, calendar_dates=calendar_dates)
        loaded[instrument_id] = {
            "data": frame,
            "features": None,
            "feature_dataframe": None,
            "data_type": "kline",
            "instrument_id": instrument_id,
            "raw_symbol": spec.raw_symbol,
            "market_metadata": meta,
        }
        metadata[instrument_id] = meta
    return loaded, metadata
