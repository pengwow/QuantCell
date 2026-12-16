"""跨市场证券规格与回测 profile 注册表。

``MarketProfile`` 是不可变数据 + 函数引用的分派表：市场差异（身份解析、日期校验、
数据加载、预检、费用）由各市场自己的 profile 模块提供，base 不反向 import 具体市场。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """跨市场合约规格；市场专属扩展放 extra（写入 spec_json）。"""

    instrument_id: str
    venue: str
    raw_symbol: str
    market: str
    currency: str
    instrument_class: str = "equity"
    multiplier: Decimal = Decimal(1)
    lot_size: int = 1
    price_tick: Decimal = Decimal("0.01")
    t_plus_one: bool = False
    interval: str = "1d"
    extra: dict[str, Any] = field(default_factory=dict)


# 股票与既有调用方继续使用 EquitySpec 名称；通用注册/校验逻辑对所有类别一致。
EquitySpec = InstrumentSpec


@dataclass(frozen=True, slots=True)
class FuturesSpec(InstrumentSpec):
    """期货合约规格；最后交易日只能来自交易所参数或审核样本。"""

    instrument_class: str = "futures"
    t_plus_one: bool = False
    last_trade_date: str | None = None
    listed_at: str | None = None
    settlement_currency: str | None = None
    cash_settlement: bool = True


@dataclass(frozen=True, slots=True)
class MarketProfile:
    market: str
    venues: frozenset[str]
    currency: str
    timezone: str
    asset_dir: str
    dataset_source: str
    spec_version: str
    allowed_intervals: tuple[str, ...]
    # 回测准入时期望的规格值（require_active_spec 校验）
    expected_currency: str
    expected_lot_size: int
    expected_t_plus_one: bool
    parse: Callable[[str], InstrumentSpec]
    # 各市场可在实现中增加可选的文案关键字参数（如 reverse_message）。
    validate_request_dates: Callable[..., tuple[str, str]]
    load_backtest_data: Callable[[object, list[str], str, str], tuple[dict[str, dict], dict[str, dict]]]
    precheck: Callable[..., dict]
    fee_config: Callable[[dict], dict]
    # 可选：保留各市场既有错误文案；未提供时使用 base 的通用文案。
    spec_not_registered_message: Callable[[InstrumentSpec], str] | None = None
    spec_rules_mismatch_message: Callable[[InstrumentSpec], str] | None = None
    expected_multiplier: Decimal | None = None
    expected_price_tick: Decimal | None = None


MARKET_PROFILES: dict[str, MarketProfile] = {}
VENUE_TO_PROFILE: dict[str, MarketProfile] = {}


def register_profile(profile: MarketProfile) -> None:
    if profile.market in MARKET_PROFILES:
        raise ValueError(f"市场 profile 已注册: {profile.market}")
    for venue in profile.venues:
        if venue in VENUE_TO_PROFILE and VENUE_TO_PROFILE[venue].market != profile.market:
            raise ValueError(f"venue {venue} 已绑定市场 {VENUE_TO_PROFILE[venue].market}，不能重复绑定")
    MARKET_PROFILES[profile.market] = profile
    for venue in profile.venues:
        VENUE_TO_PROFILE[venue] = profile


def profile_for_venue(venue: str) -> MarketProfile:
    normalized = str(venue or "").strip().upper()
    profile = VENUE_TO_PROFILE.get(normalized)
    if profile is None:
        raise ValueError(f"市场 {normalized or '<空>'} 尚未接入证券回测；当前已接入: {sorted(VENUE_TO_PROFILE)}")
    return profile


def profile_for_instrument(instrument_id: str) -> MarketProfile:
    from instrument_ids import InstrumentId

    return profile_for_venue(InstrumentId(instrument_id).venue)


def register_spec(db, spec: InstrumentSpec):
    """幂等注册/更新；active 不被下载任务重新启用（沿用原 cn_a 语义）。"""
    # 函数内 import：collector/__init__ 会反向 import market 模块，顶层 import
    # 会让单独 import provider 时触发 share ↔ collector 循环导入。
    from collector.db.models import InstrumentSpecRecord

    record = db.scalar(select(InstrumentSpecRecord).where(InstrumentSpecRecord.instrument_id == spec.instrument_id))
    values = {
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "instrument_class": spec.instrument_class,
        "market": spec.market,
        "currency": spec.currency,
        "multiplier": spec.multiplier,
        "lot_size": spec.lot_size,
        "price_tick": spec.price_tick,
        "t_plus_one": spec.t_plus_one,
        "spec_json": json.dumps(asdict(spec), ensure_ascii=False, default=str),
        "active": True,
    }
    if record is None:
        record = InstrumentSpecRecord(instrument_id=spec.instrument_id, **values)
        db.add(record)
    else:
        # active 是运营/下架状态，下载任务不得擅自重新启用已停用标的。
        for key, value in values.items():
            if key != "active":
                setattr(record, key, value)
    db.flush()
    return record


def require_active_spec(db, spec: InstrumentSpec, profile: MarketProfile):
    """回测准入：存在 + active + 身份/市场一致 + profile 期望的交易规则。"""
    from collector.db.models import InstrumentSpecRecord

    record = db.scalar(select(InstrumentSpecRecord).where(InstrumentSpecRecord.instrument_id == spec.instrument_id))
    if record is None:
        if profile.spec_not_registered_message is not None:
            raise ValueError(profile.spec_not_registered_message(spec))
        raise ValueError(
            f"{spec.instrument_id} 尚未注册 {spec.market} 合约规格；请先下载该标的日线以完成注册，未注册/已下架标的不能回测"
        )
    if not record.active:
        raise ValueError(f"{spec.instrument_id} 的合约规格已停用（active=false），不能创建回测")
    if record.venue != spec.venue or record.raw_symbol != spec.raw_symbol:
        raise ValueError(f"{spec.instrument_id} 规格注册的 venue/raw 与身份不一致")
    if record.market != spec.market or record.instrument_class != spec.instrument_class:
        raise ValueError(f"{spec.instrument_id} 注册的不是 {spec.market}/{spec.instrument_class} 规格")
    rules_mismatch = (
        record.currency != profile.expected_currency
        or record.lot_size != profile.expected_lot_size
        or record.t_plus_one is not profile.expected_t_plus_one
    )
    if profile.expected_multiplier is not None:
        rules_mismatch = rules_mismatch or record.multiplier != profile.expected_multiplier
    if profile.expected_price_tick is not None:
        rules_mismatch = rules_mismatch or record.price_tick != profile.expected_price_tick
    if rules_mismatch:
        if profile.spec_rules_mismatch_message is not None:
            raise ValueError(profile.spec_rules_mismatch_message(spec))
        raise ValueError(
            f"{spec.instrument_id} 的 {profile.expected_currency}/"
            f"lot={profile.expected_lot_size}/T+1={profile.expected_t_plus_one} 规格与回测要求不一致"
        )
    return record


# 旧市场调用名保留为同一实现的别名，避免无意义改动 A 股/美股。
register_equity_spec = register_spec
require_active_equity_spec = require_active_spec
