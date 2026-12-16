"""商品期货对回测层暴露的市场 profile（注册表分派，不抢 CFFEX 的 venue）。"""

from __future__ import annotations

from market.base import MarketProfile, register_profile

from .share import CN_FUTURES_VENUES, DATASET_SOURCE, MARKET, SPEC_VERSION, cn_futures_spec


def _validate_dates(start_time: str, end_time: str, **_kwargs) -> tuple[str, str]:
    from market.cffex_if.gate import CffexDataGateError, strict_request_day

    try:
        start = strict_request_day(start_time, field="回测开始日")
        end = strict_request_day(end_time, field="回测结束日")
    except CffexDataGateError as exc:
        raise ValueError(str(exc)) from exc
    if start > end:
        raise ValueError(f"回测开始日 {start} 不能晚于结束日 {end}")
    return start, end


def _load_batch(db, instrument_ids: list[str], start: str, end: str):
    from .service import load_cn_futures_backtest_batch

    return load_cn_futures_backtest_batch(db, instrument_ids, start, end)


def precheck_cn_futures(
    *,
    instrument_ids: list[str] | None,
    intervals: list[str],
    start_date: str | None,
    end_date: str | None,
    session_factory=None,
) -> dict:
    """轻量预检：逐合约执行与回测相同的数据门禁。"""
    from utils.db_session import get_db_session as default_session_factory

    if not instrument_ids:
        raise ValueError("商品期货预检必须提供完整 instrument_ids")
    if intervals != ["1d"]:
        raise ValueError("商品期货仅支持 interval=1d")
    if not start_date or not end_date:
        raise ValueError("商品期货预检必须提供 start_date/end_date")
    factory = session_factory or default_session_factory
    with factory() as db:
        _loaded, metadata = _load_batch(db, instrument_ids, start_date, end_date)
    available = [
        {
            "symbol": item["raw_symbol"],
            "instrument_id": instrument_id,
            "venue": item["venue"],
            "interval": "1d",
            "effective_start": item["effective_start"],
            "effective_end": item["effective_end"],
            "row_count": item["row_count"],
        }
        for instrument_id, item in metadata.items()
    ]
    return {"all_available": True, "missing": [], "available": available}


def _precheck(**kwargs):
    return precheck_cn_futures(**kwargs)


def _fee_config(engine_config: dict) -> dict:
    account = engine_config.get("futures_account") or engine_config
    if hasattr(account, "model_dump"):
        account = account.model_dump()
    return {
        "currency": "CNY",
        "margin_rate": float(account.get("margin_rate", 0.0) or 0.0),
        "maintenance_margin_rate": float(account.get("maintenance_margin_rate", 0.0) or 0.0),
        "open_fee_rate": float(account.get("open_fee_rate", 0.0) or 0.0),
        "close_fee_rate": float(account.get("close_fee_rate", 0.0) or 0.0),
        "close_today_fee_rate": float(account.get("close_today_fee_rate", 0.0) or 0.0),
        "delivery_fee_rate": float(account.get("delivery_fee_rate", 0.0) or 0.0),
        "multiplier": float(account.get("multiplier", 1.0) or 1.0),
        "price_tick": float(account.get("price_tick", 0.01) or 0.01),
        "lot_size": 1,
        "fee_calculation": "price_x_quantity_x_multiplier_x_rate_round_to_cny_cent",
        "close_today_allocation": "fifo_by_open_trade_date",
        "scope": "fixed_for_entire_backtest",
    }


CN_FUTURES_PROFILE = MarketProfile(
    market=MARKET,
    venues=frozenset(CN_FUTURES_VENUES),
    currency="CNY",
    timezone="Asia/Shanghai",
    asset_dir="futures",
    dataset_source=DATASET_SOURCE,
    spec_version=SPEC_VERSION,
    allowed_intervals=("1d",),
    expected_currency="CNY",
    expected_lot_size=1,
    expected_t_plus_one=False,
    # 乘数/最小跳动逐品种不同，由目录逐合约核对，不用单一常量拒绝其他品种。
    expected_multiplier=None,
    expected_price_tick=None,
    parse=cn_futures_spec,
    validate_request_dates=_validate_dates,
    load_backtest_data=_load_batch,
    precheck=_precheck,
    fee_config=_fee_config,
    spec_not_registered_message=lambda spec: (
        f"{spec.instrument_id} 尚未注册商品期货合约规格；请先采集该合约日线/同步标的目录"
    ),
    spec_rules_mismatch_message=lambda spec: f"{spec.instrument_id} 的 CNY/1 手/T+0 规格与商品期货回测要求不一致",
)

register_profile(CN_FUTURES_PROFILE)
