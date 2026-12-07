"""A 股（沪深主板）能力绑定：身份解析、日期、数据加载、预检与费用。

本模块是 cn_a 对 backtest 层的唯一注册入口；具体门禁/公司行为/存储实现仍在
``gate`` / ``data`` / ``parquet_store``，这里只做分派与少量参数搬运。
"""

from __future__ import annotations

from market.base import EquitySpec, MarketProfile, register_profile
from market.cn_a.share import CN_A_SPEC_VERSION, cn_a_share_spec


def _validate_dates(
    start_time: str,
    end_time: str,
    *,
    reverse_message: str = "start_time {start_day} 不能晚于 end_time {end_day}",
) -> tuple[str, str]:
    """校验 A 股请求日期；默认文案与 backtest schema 保持一致。

    ``reverse_message`` 供 engine 保留其历史错误文案，模板可用
    ``{start}`` / ``{end}``（原始入参）与 ``{start_day}`` / ``{end_day}``。
    """
    # 函数内 import：gate 依赖交易日历/数据门禁实现，避免注册 profile 时拉起全部重依赖。
    from market.cn_a.gate import strict_cn_date

    start_day = strict_cn_date(start_time, field="回测开始日", raw_symbol="A 股")
    end_day = strict_cn_date(end_time, field="回测结束日", raw_symbol="A 股")
    if start_day > end_day:
        raise ValueError(
            reverse_message.format(
                start=start_time,
                end=end_time,
                start_day=start_day,
                end_day=end_day,
            )
        )
    return start_day, end_day


def cn_a_fee_model(engine_config: dict) -> dict:
    """本次回测实际传给内核的固定费率假设，随结果保存以便复现。"""
    commission = engine_config.get("commission_rate")
    if commission is None:
        commission = engine_config.get("commission", 0.001)
    transfer_fee = float(engine_config.get("transfer_fee_rate", 0.0) or 0.0)
    stamp_duty = float(engine_config.get("stamp_duty_rate", 0.0) or 0.0)
    return {
        "currency": "CNY",
        "commission_rate": float(commission),
        "commission_sides": "buy_and_sell",
        "stamp_duty_rate": stamp_duty,
        "stamp_duty_sides": "sell_only",
        "transfer_fee_rate": transfer_fee,
        "transfer_fee_sides": "buy_and_sell",
        "scope": "fixed_for_entire_backtest",
    }


def _fee_config(engine_config: dict) -> dict:
    transfer_fee = float(engine_config.get("transfer_fee_rate", 0.0) or 0.0)
    stamp_duty = float(engine_config.get("stamp_duty_rate", 0.0) or 0.0)
    return {
        "sell_extra": stamp_duty + transfer_fee,
        "buy_extra": transfer_fee,
        "assumptions": cn_a_fee_model(engine_config),
    }


def precheck_cn_a(
    *,
    instrument_ids: list[str] | None,
    intervals: list[str],
    start_date: str | None,
    end_date: str | None,
    session_factory=None,
) -> dict:
    """A 股预检：查 MarketDataDataset + 交易日历覆盖；逻辑与原 _check_cn_a 一致。

    不查加密 Parquet：即使存在同名 600000 文件，也不是本轮授权的数据集。
    传入日期时必须核对下载区间是否覆盖本次请求，否则“曾下载过一小段”
    会被误报为 all_available=true。
    """
    # 函数内 import：该分支仅 A 股预检进入；market 层依赖 pandas/akshare
    # 重依赖，避免 service 模块加载时就拉起。
    from collector.db.models import MarketDataDataset
    from market.cn_a.akshare_provider import fetch_cn_trading_calendar
    from market.cn_a.data import ns_to_cn_date
    from market.cn_a.gate import CnDataGateError, load_cn_trading_calendar, strict_cn_date
    from utils.db_session import get_db_session as default_session_factory

    if session_factory is None:
        session_factory = default_session_factory

    if not instrument_ids:
        raise ValueError("A 股预检必须提供完整 instrument_ids")

    required_days: list[str] | None = None
    if start_date or end_date:
        try:
            if not start_date or not end_date:
                raise CnDataGateError("A 股预检必须同时提供 start_date 和 end_date")
            start_day = strict_cn_date(start_date, field="预检开始日", raw_symbol="A 股")
            end_day = strict_cn_date(end_date, field="预检结束日", raw_symbol="A 股")
            if start_day > end_day:
                raise CnDataGateError(f"预检开始日 {start_day} 不能晚于结束日 {end_day}")
        except CnDataGateError as exc:
            raise ValueError(str(exc)) from exc

        calendar = load_cn_trading_calendar(fetch_cn_trading_calendar())
        if not calendar.covers(start_day, end_day):
            raise ValueError(
                f"交易日历未覆盖请求区间 {start_day} ~ {end_day}（可用范围 {calendar.first} ~ {calendar.last}）"
            )
        required_days = calendar.trade_days_between(start_day, end_day)
        if not required_days:
            raise ValueError(f"请求区间 {start_day} ~ {end_day} 内没有交易日")

    available: list[dict] = []
    missing: list[dict] = []
    with session_factory() as db:
        for instrument_id in instrument_ids:
            spec = cn_a_share_spec(instrument_id)
            datasets = (
                db.query(MarketDataDataset)
                .filter_by(
                    instrument_id=spec.instrument_id,
                    source="akshare_tx",
                    data_type="kline",
                    interval="1d",
                    adjust="raw",
                )
                .all()
            )
            dataset = datasets[0] if len(datasets) == 1 else None
            item = {"symbol": spec.raw_symbol, "venue": spec.venue, "interval": "1d"}
            # 零条或重复绑定都不算可用；重复绑定留给引擎门禁明确拒绝。
            covered = dataset is not None
            if covered and required_days is not None:
                if dataset.start_ts is None or dataset.end_ts is None:
                    covered = False
                else:
                    covered = (
                        ns_to_cn_date(dataset.start_ts) <= required_days[0]
                        and ns_to_cn_date(dataset.end_ts) >= required_days[-1]
                    )
                if not covered:
                    item["requested_start"] = required_days[0]
                    item["requested_end"] = required_days[-1]
            (available if covered else missing).append(item)

    return {
        "all_available": not missing,
        "missing": [
            {**item, "expected_path": f"stock/{item.get('venue', '')}/klines/1d/{item['symbol']}.parquet"}
            for item in missing
        ],
        "available": available,
    }


def _spec_not_registered_message(spec: EquitySpec) -> str:
    return f"{spec.instrument_id} 尚未注册 A 股合约规格；请先下载该标的日线以完成注册，未注册/已下架标的不能回测"


def _spec_rules_mismatch_message(spec: EquitySpec) -> str:
    return f"{spec.instrument_id} 的 CNY/整手/T+1 规格与 A 股回测要求不一致"


def _load_batch(db, instrument_ids: list[str], start: str, end: str) -> tuple[dict[str, dict], dict[str, dict]]:
    # 函数内 import：data 依赖 pandas/SQLAlchemy，注册 profile 本身不应拉起数据层。
    from market.cn_a.data import load_cn_a_backtest_batch

    return load_cn_a_backtest_batch(db, instrument_ids, start, end)


CN_A_PROFILE = MarketProfile(
    market="cn_a",
    venues=frozenset({"XSHG", "XSHE"}),
    currency="CNY",
    timezone="Asia/Shanghai",
    asset_dir="stock",
    dataset_source="akshare_tx",
    spec_version=CN_A_SPEC_VERSION,
    allowed_intervals=("1d",),
    expected_currency="CNY",
    expected_lot_size=100,
    expected_t_plus_one=True,
    parse=cn_a_share_spec,
    validate_request_dates=_validate_dates,
    load_backtest_data=_load_batch,
    precheck=precheck_cn_a,
    fee_config=_fee_config,
    spec_not_registered_message=_spec_not_registered_message,
    spec_rules_mismatch_message=_spec_rules_mismatch_message,
)


register_profile(CN_A_PROFILE)
