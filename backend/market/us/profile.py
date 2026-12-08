"""美股能力绑定：身份/日期/批量加载/预检/费用。backtest 层唯一注册入口。"""

from __future__ import annotations

from datetime import datetime

from market.base import EquitySpec, MarketProfile, register_profile
from market.us.share import US_SPEC_VERSION, us_share_spec


def _validate_dates(
    start_time: str,
    end_time: str,
    *,
    reverse_message: str = "start_time {start_day} 不能晚于 end_time {end_day}",
) -> tuple[str, str]:
    start_day, end_day = str(start_time)[:10], str(end_time)[:10]
    for v, field in ((start_day, "回测开始日"), (end_day, "回测结束日")):
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"{field}必须为 YYYY-MM-DD: {v!r}") from exc
    if start_day > end_day:
        raise ValueError(reverse_message.format(start=start_time, end=end_time, start_day=start_day, end_day=end_day))
    return start_day, end_day


def us_fee_model(engine_config: dict) -> dict:
    """本次回测实际传给内核的固定费率假设（USD，佣金/监管费默认 0，可配）。"""
    commission = engine_config.get("commission_rate")
    if commission is None:
        commission = engine_config.get("commission", 0.0)
    regulatory = float(engine_config.get("regulatory_fee_rate", 0.0) or 0.0)
    return {
        "currency": "USD",
        "commission_rate": float(commission),
        "commission_sides": "buy_and_sell",
        "regulatory_fee_rate": regulatory,
        "regulatory_fee_sides": "sell_only",
        "scope": "fixed_for_entire_backtest",
    }


def _fee_config(engine_config: dict) -> dict:
    regulatory = float(engine_config.get("regulatory_fee_rate", 0.0) or 0.0)
    return {"sell_extra": regulatory, "buy_extra": 0.0, "assumptions": us_fee_model(engine_config)}


def precheck_us(*, instrument_ids, intervals, start_date, end_date, session_factory=None) -> dict:
    # 函数内 import：预检分支才进入；calendar 依赖 pandas，避免注册 profile 时拉起重依赖。
    from collector.db.models import MarketDataDataset
    from market.us.calendar import us_trade_days_between, us_trading_date
    from utils.db_session import get_db_session as default_factory

    if session_factory is None:
        session_factory = default_factory
    if not instrument_ids:
        raise ValueError("美股预检必须提供完整 instrument_ids")
    required = None
    if start_date or end_date:
        if not start_date or not end_date:
            raise ValueError("美股预检必须同时提供 start_date 和 end_date")
        s, e = _validate_dates(start_date, end_date)
        required = us_trade_days_between(s, e)
        if not required:
            raise ValueError(f"请求区间 {s}~{e} 内无 NYSE 交易日")
    available, missing = [], []
    with session_factory() as db:
        for iid in instrument_ids:
            spec = us_share_spec(iid)
            datasets = (
                db.query(MarketDataDataset)
                .filter_by(
                    instrument_id=spec.instrument_id,
                    source="akshare_sina_us",
                    data_type="kline",
                    interval="1d",
                    adjust="qfq",
                )
                .all()
            )
            dataset = datasets[0] if len(datasets) == 1 else None
            item = {"symbol": spec.raw_symbol, "venue": spec.venue, "interval": "1d"}
            covered = dataset is not None
            if covered and required is not None:
                if dataset.start_ts is None or dataset.end_ts is None:
                    covered = False
                else:
                    covered = (
                        us_trading_date(dataset.start_ts) <= required[0]
                        and us_trading_date(dataset.end_ts) >= required[-1]
                    )
                if not covered:
                    item["requested_start"], item["requested_end"] = required[0], required[-1]
            (available if covered else missing).append(item)
    return {
        "all_available": not missing,
        "missing": [
            {**i, "expected_path": f"stock/{i.get('venue', '')}/klines/1d/{i['symbol']}.parquet"} for i in missing
        ],
        "available": available,
    }


def _spec_not_registered_message(spec: EquitySpec) -> str:
    return f"{spec.instrument_id} 尚未注册美股合约规格；请先下载该标的日线以完成注册，未注册/已下架标的不能回测"


def _spec_rules_mismatch_message(spec: EquitySpec) -> str:
    return f"{spec.instrument_id} 的 USD/整数股/T+0 规格与美股回测要求不一致"


def _load_batch(db, instrument_ids, start, end):
    # 函数内 import：避免注册 profile 时拉起数据层（pandas/SQLAlchemy）。
    from market.us.data import load_us_backtest_batch

    return load_us_backtest_batch(db, instrument_ids, start, end)


US_PROFILE = MarketProfile(
    market="us",
    venues=frozenset({"XNYS", "XNAS"}),
    currency="USD",
    timezone="America/New_York",
    asset_dir="stock",
    dataset_source="akshare_sina_us",
    spec_version=US_SPEC_VERSION,
    allowed_intervals=("1d",),
    expected_currency="USD",
    expected_lot_size=1,
    expected_t_plus_one=False,
    parse=us_share_spec,
    validate_request_dates=_validate_dates,
    load_backtest_data=_load_batch,
    precheck=precheck_us,
    fee_config=_fee_config,
    spec_not_registered_message=_spec_not_registered_message,
    spec_rules_mismatch_message=_spec_rules_mismatch_message,
)
register_profile(US_PROFILE)
