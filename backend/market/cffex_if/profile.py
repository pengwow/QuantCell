"""CFFEX IF 对回测/预检暴露的市场 profile。

数据加载与预检的重依赖在函数内导入；Task 3/4 的 provider/data 模块只在
对应功能被调用时加载，避免身份注册链路被迫引入 AKShare/pandas。
"""

from __future__ import annotations

from market.base import MarketProfile, register_profile
from market.cffex_if.share import (
    DATASET_SOURCE,
    INDEX_FUTURE_RULES,
    MARKET,
    PRICE_TICK,
    SPEC_VERSION,
    cffex_if_spec,
)


def _validate_dates(start_time: str, end_time: str, **_kwargs) -> tuple[str, str]:
    # 与 A 股一致接受 ISO datetime（API 默认常带 00:00:00），不只接受日期串。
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
    # 函数内 import：数据层依赖 parquet/pandas，注册 profile 时无需加载。
    from market.cffex_if.data import load_cffex_if_backtest_batch

    return load_cffex_if_backtest_batch(db, instrument_ids, start, end)


def precheck_cffex_if(
    *,
    instrument_ids: list[str] | None,
    intervals: list[str],
    start_date: str | None,
    end_date: str | None,
    session_factory=None,
) -> dict:
    """轻量预检：逐合约执行与回测相同的完整门禁，不用 dataset 区间代替实际 bar。"""
    from market.cffex_if.data import load_cffex_if_backtest_batch
    from market.cffex_if.gate import CffexDataGateError
    from utils.db_session import get_db_session as default_session_factory

    if not instrument_ids:
        raise ValueError("CFFEX 股指期货预检必须提供完整 instrument_ids")
    if intervals != ["1d"]:
        raise ValueError("CFFEX 股指期货仅支持 interval=1d")
    if bool(start_date) != bool(end_date):
        raise ValueError("CFFEX 股指期货预检必须同时提供 start_date 和 end_date")
    if not start_date or not end_date:
        raise ValueError("CFFEX 股指期货预检必须提供 start_date/end_date，才能核对实际覆盖")
    if session_factory is None:
        session_factory = default_session_factory
    try:
        with session_factory() as db:
            _loaded, metadata = load_cffex_if_backtest_batch(db, instrument_ids, start_date, end_date)
    except CffexDataGateError as exc:
        raise ValueError(str(exc)) from exc
    available = [
        {
            "symbol": item["raw_symbol"],
            "instrument_id": instrument_id,
            "venue": "CFFEX",
            "interval": "1d",
            "effective_start": item["effective_start"],
            "effective_end": item["effective_end"],
            "row_count": item["row_count"],
        }
        for instrument_id, item in metadata.items()
    ]
    return {"all_available": True, "missing": [], "available": available}


def _precheck(**kwargs):
    return precheck_cffex_if(**kwargs)


def _fee_config(engine_config: dict) -> dict:
    # API/任务把六项假设冻结在 futures_account；不能从顶层读取后将非零配置
    # 错误披露为 0。直接服务调用若已展开字段，也允许从顶层读取。
    account = engine_config.get("futures_account") or engine_config
    if hasattr(account, "model_dump"):
        account = account.model_dump()
    # 品种乘数不是全局常量：保留 IF=300 作为历史顶层默认，同时输出完整
    # 品种表，避免 IC/IM 或混合组合把 200 误读成 300。
    multipliers = {underlying: int(rules.multiplier) for underlying, rules in INDEX_FUTURE_RULES.items()}
    return {
        "currency": "CNY",
        "margin_rate": float(account.get("margin_rate", 0.0) or 0.0),
        "maintenance_margin_rate": float(account.get("maintenance_margin_rate", 0.0) or 0.0),
        "open_fee_rate": float(account.get("open_fee_rate", 0.0) or 0.0),
        "close_fee_rate": float(account.get("close_fee_rate", 0.0) or 0.0),
        "close_today_fee_rate": float(account.get("close_today_fee_rate", 0.0) or 0.0),
        "delivery_fee_rate": float(account.get("delivery_fee_rate", 0.0) or 0.0),
        "multiplier": multipliers["IF"],
        "contract_multipliers": multipliers,
        "price_tick": float(PRICE_TICK),
        "lot_size": 1,
        "fee_calculation": "price_x_quantity_x_multiplier_x_rate_round_to_cny_cent",
        "close_today_allocation": "fifo_by_open_trade_date",
        "scope": "fixed_for_entire_backtest",
    }


CFFEX_IF_PROFILE = MarketProfile(
    market=MARKET,
    venues=frozenset({"CFFEX"}),
    currency="CNY",
    timezone="Asia/Shanghai",
    asset_dir="futures",
    dataset_source=DATASET_SOURCE,
    spec_version=SPEC_VERSION,
    allowed_intervals=("1d",),
    expected_currency="CNY",
    expected_lot_size=1,
    expected_t_plus_one=False,
    # 乘数随品种变化（IF/IH=300，IC/IM=200），由 require_active_cffex_if_spec
    # 按合约前缀核对，不能在这里用单一值拒绝 IC/IM。
    expected_multiplier=None,
    expected_price_tick=PRICE_TICK,
    parse=cffex_if_spec,
    validate_request_dates=_validate_dates,
    load_backtest_data=_load_batch,
    precheck=_precheck,
    fee_config=_fee_config,
    spec_not_registered_message=lambda spec: (
        f"{spec.instrument_id} 尚未注册完整 CFFEX 股指期货合约规格；请先下载官方日线/交易参数，"
        "未注册、缺少最后交易日或已停用的合约不能回测"
    ),
    spec_rules_mismatch_message=lambda spec: (
        f"{spec.instrument_id} 的 CNY/品种乘数/0.2 价位/1 手/T+0 规格与 CFFEX 股指期货回测要求不一致"
    ),
)

register_profile(CFFEX_IF_PROFILE)
