"""A 股回测数据读取与门禁编排。

行情从 parquet 读取（`stock/{venue}/klines/1d/{code}.parquet`，raw 不复权），
`MarketDataDataset` 只用于登记「已下载区间」与来源；在交易执行前完成日历完整性与
公司行为校验，返回引擎所需 DataFrame 与可写入结果的数据来源元数据。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select

from collector.db.models import MarketDataDataset
from instrument_ids import to_raw_symbol
from market.cn_a import akshare_provider, parquet_store
from market.cn_a.akshare_provider import _validate_ohlcv
from market.cn_a.gate import (
    SHARE_CHANGE_COVERAGE_START,
    CnDataGateError,
    check_corporate_actions,
    check_trading_day_completeness,
    load_cn_trading_calendar,
)
from market.cn_a.share import CN_A_SPEC_VERSION, cn_a_share_spec, require_active_cn_a_spec

# 日线时间戳是交易日 00:00 Asia/Shanghai 的 UTC 纳秒；反解交易日时按 +8h 还原。
_CN_TZ = timezone(timedelta(hours=8))


def _ns_to_cn_date(timestamp_ns: int) -> str:
    dt = datetime.fromtimestamp(timestamp_ns / 1_000_000_000, tz=UTC)
    return dt.astimezone(_CN_TZ).strftime("%Y-%m-%d")


def ns_to_cn_date(timestamp_ns: int) -> str:
    """公开 API：UTC 纳秒 → Asia/Shanghai 交易日（供预检等外部模块复用）。"""
    return _ns_to_cn_date(timestamp_ns)


def load_cn_a_backtest_data(
    db,
    instrument_id: str,
    start: str,
    end: str,
    *,
    calendar_dates: list[str] | set[str],
    corporate_actions: pd.DataFrame,
    rights_issue_actions: pd.DataFrame,
    share_change_actions: pd.DataFrame | None = None,
    queried_through: str | None = None,
) -> tuple[pd.DataFrame, dict]:
    """加载并校验 A 股日线，返回 ``(df, metadata)``。

    df 列与加密回测对齐：timestamp（纳秒 int）/ open/high/low/close/volume。
    metadata 记录 source、区间、复权口径与公司行为验证状态，供结果 JSON 追溯。
    """
    spec = cn_a_share_spec(instrument_id)
    require_active_cn_a_spec(db, spec)
    start = str(start)[:10]
    end = str(end)[:10]
    calendar = load_cn_trading_calendar(calendar_dates)

    frame = parquet_store.read_bars(spec.instrument_id)
    if frame.empty:
        raise CnDataGateError(
            f"{spec.instrument_id} 无可用 A 股日线数据（请先下载；旧 stock_klines 未绑定 venue 不参与回测）"
        )

    frame = frame.assign(trading_date=frame["timestamp"].map(parquet_store.trading_date))
    in_range = frame[(frame["trading_date"] >= start) & (frame["trading_date"] <= end)]
    if in_range.empty:
        raise CnDataGateError(f"{spec.instrument_id} 在 {start} ~ {end} 无可用 A 股日线数据")
    for row in in_range.itertuples(index=False):
        try:
            _validate_ohlcv(row.open, row.high, row.low, row.close, row.volume, row.amount)
        except Exception as exc:
            raise CnDataGateError(f"{spec.instrument_id} {row.trading_date} 行情 OHLCV 非法: {exc}") from exc

    observed = list(in_range["trading_date"])
    check_trading_day_completeness(calendar, start, end, observed)

    # 数据集绑定是回测前置条件，而不是结果里的可选装饰：必须存在唯一、
    # raw/来源/周期/复权一致的登记，且声明区间覆盖本次请求。
    datasets = db.scalars(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.source == "akshare_tx",
            MarketDataDataset.data_type == "kline",
            MarketDataDataset.interval == "1d",
            MarketDataDataset.adjust == "raw",
        )
    ).all()
    if len(datasets) != 1:
        raise CnDataGateError(
            f"{spec.instrument_id} 的 akshare_tx/raw/1d 数据集绑定必须唯一，实际找到 {len(datasets)} 条"
        )
    dataset = datasets[0]
    if dataset.venue != spec.venue or dataset.raw_symbol != spec.raw_symbol:
        raise CnDataGateError(f"{spec.instrument_id} 数据集绑定的 venue/raw 与合约规格不一致")
    if dataset.start_ts is None or dataset.end_ts is None:
        raise CnDataGateError(f"{spec.instrument_id} 数据集缺少已下载区间，无法证明覆盖 {start} ~ {end}")
    # 请求端点可能是周末/节假日；数据集只登记实际交易日。用区间内首末
    # 交易日比较，避免“周六请求、周一日线已下载”被自然日比较误拒。
    required_days = calendar.trade_days_between(start, end)
    required_start = required_days[0]
    required_end = required_days[-1]
    if _ns_to_cn_date(dataset.start_ts) > required_start or _ns_to_cn_date(dataset.end_ts) < required_end:
        raise CnDataGateError(
            f"{spec.instrument_id} 数据集登记区间 "
            f"{_ns_to_cn_date(dataset.start_ts)} ~ {_ns_to_cn_date(dataset.end_ts)} "
            f"未覆盖请求交易日 {required_start} ~ {required_end}（请求 {start} ~ {end}），请先完整下载"
        )

    action_check = check_corporate_actions(
        corporate_actions,
        spec.raw_symbol,
        start,
        end,
        rights_issue_records=rights_issue_actions,
        share_change_records=share_change_actions,
        queried_through=queried_through,
    )

    df = pd.DataFrame(
        [
            {
                "timestamp": int(row.timestamp),
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
            }
            for row in in_range.itertuples(index=False)
        ]
    )

    metadata = {
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "currency": spec.currency,
        "market": spec.market,
        "instrument_class": spec.instrument_class,
        "spec_version": CN_A_SPEC_VERSION,
        "multiplier": str(spec.multiplier),
        "lot_size": spec.lot_size,
        "price_tick": str(spec.price_tick),
        "t_plus_one": spec.t_plus_one,
        "source": "akshare_tx",
        "adjust": "raw",
        "interval": "1d",
        "row_count": len(df),
        "start_date": observed[0],
        "end_date": observed[-1],
        "provider_version": dataset.provider_version,
        "corporate_actions": {
            "status": action_check.status,
            "source": action_check.source,
            "share_change_source": "akshare_stock_share_change_cninfo",
            "share_change_query_start": SHARE_CHANGE_COVERAGE_START,
            "share_change_query_end": end,
            "coverage_start": action_check.coverage_start,
            "coverage_end": action_check.coverage_end,
        },
        "limitations": [
            "仅沪深主板普通 A 股日线，不含科创板/创业板/北交所/ST 专门规则",
            "未模拟历史涨跌停、停牌撮合与零股卖出",
            "公司行为（含分红、送转、配股、股本变动）采用检测到或无法验证即拒绝策略，未做自动入账；none_detected 仅代表本次查询未发现事件，不等于完整处理公司行为",
            "费率为整段固定配置，未按历史费率调整日期分段",
        ],
    }
    return df, metadata


def load_cn_a_backtest_batch(
    db,
    instrument_ids: list[str],
    start: str,
    end: str,
) -> tuple[dict[str, dict], dict[str, dict]]:
    """批量准备 A 股回测数据（日历 + 公司行为 + 逐标的门禁）。

    返回 (loaded_by_id, metadata_by_id)：
    - loaded_by_id[iid] = 统一 payload（data/features/.../market_metadata）
    - metadata_by_id[iid] = cn_meta（与 payload["market_metadata"] 同一对象）

    通过 ``akshare_provider`` / 本模块的模块属性调用外部依赖，保留测试对
    ``market.cn_a.akshare_provider.fetch_*`` 与 ``load_cn_a_backtest_data``
    的 monkeypatch 点。
    """
    # 日历和公司行为是回测数据准备的外部依赖；先取日历，再逐标的查询公司行为。
    # 任何失败都直接终止，不能降级成“无事件”。
    calendar_dates = akshare_provider.fetch_cn_trading_calendar()
    # 公司行为接口返回的是截至查询时刻的完整历史；覆盖终点不能取最后一条公告日，
    # 否则长期未分红会被误判为未覆盖。
    queried_through = datetime.now(UTC).astimezone(_CN_TZ).strftime("%Y-%m-%d")
    loaded: dict[str, dict] = {}
    metadata: dict[str, dict] = {}
    for instrument_id in instrument_ids:
        raw_symbol = to_raw_symbol(instrument_id)
        actions, rights_actions = akshare_provider.fetch_cn_corporate_actions(raw_symbol)
        share_changes = akshare_provider.fetch_cn_share_changes(raw_symbol, start, end)
        # 关键：模块属性调用，保证测试 patch market.cn_a.data.load_cn_a_backtest_data 生效。
        df_cn, cn_meta = load_cn_a_backtest_data(
            db,
            instrument_id,
            start,
            end,
            calendar_dates=calendar_dates,
            corporate_actions=actions,
            rights_issue_actions=rights_actions,
            share_change_actions=share_changes,
            queried_through=queried_through,
        )
        loaded[instrument_id] = {
            "data": df_cn,
            "features": None,
            "feature_dataframe": None,
            "data_type": "kline",
            "instrument_id": instrument_id,
            "raw_symbol": raw_symbol,
            "market_metadata": cn_meta,
        }
        metadata[instrument_id] = cn_meta
    return loaded, metadata
