"""A 股市场数据服务：参数校验 → 在线获取 → 幂等写 parquet。路由只做参数接收与本层调用。"""

from __future__ import annotations

from datetime import datetime

from market.cn_a.akshare_provider import fetch_tx_daily, save_daily_bars
from market.cn_a.share import cn_a_share_spec, register_cn_a_spec


def _validate_date_range(start_date: str, end_date: str) -> tuple[str, str]:
    """校验 YYYY-MM-DD 格式与区间顺序，返回规范化后的起止日期。"""
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d")
        end = datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"日期必须为 YYYY-MM-DD 格式: {start_date!r} ~ {end_date!r}") from exc
    if start > end:
        raise ValueError(f"结束日期 {end_date} 早于开始日期 {start_date}")
    return start_date, end_date


def download_cn_a_daily(db, instrument_id: str, start_date: str, end_date: str) -> dict:
    """下载 A 股日线（AKShare 腾讯源，raw 不复权）并幂等写入 parquet。

    Raises:
        ValueError: 非法/不支持板块的标的或非法日期区间。
        CnAKlineFetchError: 上游数据获取/标准化失败（如实上抛，由路由映射 HTTP 状态）。
    """
    spec = cn_a_share_spec(instrument_id)  # 主板代码/venue 一致性在此显式拒绝
    register_cn_a_spec(db, spec)
    start, end = _validate_date_range(start_date, end_date)
    bars = fetch_tx_daily(spec.raw_symbol, start, end)
    added = save_daily_bars(db, bars)
    return {
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "source": "akshare_tx",
        "data_type": "kline",
        "interval": spec.interval,
        "adjust": "raw",
        "currency": spec.currency,
        "start_date": start,
        "end_date": end,
        "rows_fetched": len(bars),
        "rows_added": added,
    }
