"""CFFEX IF 合约身份、静态规则与双表注册。

合约年月只做格式初筛；上市日/最后交易日保存在官方交易参数或审核样本中，
绝不通过“第三个周五”等规则就地推导，避免节假日和历史规则差异污染身份。
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from typing import Any

import sqlalchemy as sa

from collector.db.models import FuturesInstrument, InstrumentSpecRecord
from instrument_ids import InstrumentId
from market.base import FuturesSpec, register_spec, require_active_spec

CFFEX = "CFFEX"
MARKET = "cffex_if"
UNDERLYING = "IF"
SPEC_VERSION = "cffex_if.v1"
MULTIPLIER = Decimal(300)
PRICE_TICK = Decimal("0.2")
LOT_SIZE = 1
DATASET_SOURCE = "cffex_official"

_IF_RAW_RE = re.compile(r"^IF(\d{4})$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _iso_date(value: Any, field: str, instrument_id: str) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ValueError(f"{instrument_id} 的 {field} 必须为 YYYY-MM-DD，收到 {value!r}")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ValueError(f"{instrument_id} 的 {field} 不是合法日期: {value!r}") from exc


def cffex_if_raw_symbol(value: str, venue: str | None = None) -> str:
    """裸 IF 代码只有显式 CFFEX 才可补全；其他品种/连续合约一律拒绝。"""
    text = str(value or "").strip().upper()
    if "." in text:
        parsed = InstrumentId(text)
        if parsed.venue != CFFEX:
            raise ValueError(f"{text} 不是 CFFEX IF 合约：venue 必须为 CFFEX")
        raw = parsed.symbol
    else:
        if venue is None or str(venue).strip().upper() != CFFEX:
            raise ValueError(f"裸 IF 代码 {text!r} 必须显式指定 venue=CFFEX")
        raw = text
    if not _IF_RAW_RE.fullmatch(raw):
        raise ValueError(
            f"仅支持 IF{{YYMM}} 四位年月的 CFFEX 到期合约（如 IF2512），收到 {raw!r}；"
            "IH/IC/IM、IF0/IF888 连续合约及其他品种暂不支持"
        )
    return raw


def cffex_if_instrument_id(value: str, venue: str | None = None) -> str:
    raw = cffex_if_raw_symbol(value, venue=venue)
    if "." in str(value).strip().upper():
        return str(InstrumentId(value))
    return f"{raw}.{CFFEX}"


def cffex_if_spec(
    value: str,
    *,
    listed_at: str | date | None = None,
    last_trade_date: str | date | None = None,
    venue: str | None = None,
) -> FuturesSpec:
    """构造 IF 静态规格；生命周期日期缺失时保持 None，由注册/准入另行拒绝。"""
    instrument_id = cffex_if_instrument_id(value, venue=venue)
    raw = instrument_id.rsplit(".", 1)[0]
    listed = _iso_date(listed_at, "listed_at", instrument_id)
    expiry = _iso_date(last_trade_date, "last_trade_date", instrument_id)
    if listed and expiry and listed > expiry:
        raise ValueError(f"{instrument_id} 的上市日 {listed} 晚于最后交易日 {expiry}")
    return FuturesSpec(
        instrument_id=instrument_id,
        venue=CFFEX,
        raw_symbol=raw,
        market=MARKET,
        currency="CNY",
        settlement_currency="CNY",
        instrument_class="futures",
        multiplier=MULTIPLIER,
        lot_size=LOT_SIZE,
        price_tick=PRICE_TICK,
        t_plus_one=False,
        interval="1d",
        listed_at=listed,
        last_trade_date=expiry,
        cash_settlement=True,
        extra={"underlying": UNDERLYING, "spec_version": SPEC_VERSION},
    )


def _spec_lifecycle(record: InstrumentSpecRecord) -> tuple[str | None, str | None, dict[str, Any]]:
    try:
        payload = json.loads(record.spec_json or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{record.instrument_id} 的 spec_json 不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{record.instrument_id} 的 spec_json 必须为对象")
    listed = _iso_date(payload.get("listed_at"), "listed_at", record.instrument_id)
    expiry = _iso_date(payload.get("last_trade_date"), "last_trade_date", record.instrument_id)
    return listed, expiry, payload


def register_cffex_if_spec(db, spec: FuturesSpec) -> InstrumentSpecRecord:
    """同时更新统一规格与期货目录；不修改运营设置的 active/status。"""
    if spec.market != MARKET or spec.instrument_class != "futures":
        raise ValueError(f"{spec.instrument_id} 不是 cffex_if/futures 规格")
    if spec.multiplier != MULTIPLIER or spec.price_tick != PRICE_TICK or spec.lot_size != LOT_SIZE:
        raise ValueError(f"{spec.instrument_id} 的 IF 静态规则必须为 multiplier=300/tick=0.2/lot=1")
    record = register_spec(db, spec)
    future = db.scalar(sa.select(FuturesInstrument).where(FuturesInstrument.instrument_id == spec.instrument_id))
    if future is None:
        future = FuturesInstrument(
            instrument_id=spec.instrument_id,
            asset_class="futures",
            instrument_class="futures",
            venue=spec.venue,
            raw_symbol=spec.raw_symbol,
            name=f"沪深300股指期货 {spec.raw_symbol}",
            status="active",
        )
        db.add(future)
    future.underlying = UNDERLYING
    future.multiplier = MULTIPLIER
    future.tick_size = PRICE_TICK
    future.expiry = date.fromisoformat(spec.last_trade_date) if spec.last_trade_date else None
    future.listed_at = date.fromisoformat(spec.listed_at) if spec.listed_at else None
    # expiry 是计划最后交易日；delisted_at 记录实际下架，不能用未来到期日代替。
    # status/delisted_at 均由目录运营或后续同步维护，重复下载不覆盖。
    db.flush()
    return record


def require_active_cffex_if_spec(db, spec: FuturesSpec) -> InstrumentSpecRecord:
    """执行前核对注册表和期货目录，拒绝未知到期日或双表规格冲突。"""
    # 函数内 import：profile 负责通用数据/预检分派，反向引用本模块。
    from market.cffex_if.profile import CFFEX_IF_PROFILE

    record = require_active_spec(db, spec, CFFEX_IF_PROFILE)
    listed, expiry, _ = _spec_lifecycle(record)
    if not expiry:
        raise ValueError(f"{spec.instrument_id} 缺少官方最后交易日，不能用于回测；请重新下载 CFFEX 交易参数")
    if spec.last_trade_date and spec.last_trade_date != expiry:
        raise ValueError(f"{spec.instrument_id} 的最后交易日与注册规格不一致")
    if not listed:
        raise ValueError(f"{spec.instrument_id} 缺少官方上市日，无法完整校验合约有效期")

    future = db.scalar(sa.select(FuturesInstrument).where(FuturesInstrument.instrument_id == spec.instrument_id))
    if future is None:
        raise ValueError(f"{spec.instrument_id} 缺少 futures_instruments 目录记录")
    expected = {
        "venue": CFFEX,
        "raw_symbol": spec.raw_symbol,
        "underlying": UNDERLYING,
        "multiplier": MULTIPLIER,
        "tick_size": PRICE_TICK,
        "expiry": date.fromisoformat(expiry),
        "listed_at": date.fromisoformat(listed),
    }
    for field, wanted in expected.items():
        if getattr(future, field) != wanted:
            raise ValueError(f"{spec.instrument_id} 的期货目录字段 {field} 与统一规格不一致，拒绝回测")
    return record
