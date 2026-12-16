"""商品期货（SHFE/DCE/CZCE/INE/GFEX）身份、品种代码与规格注册。

与 ``market.cffex_if.share`` 的分工一致：这里只做身份/静态规则/双表注册，
网络抓取在 ``provider``，落盘在 ``service``，回测分派在 ``profile``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import sqlalchemy as sa

from instrument_ids import InstrumentId
from market.base import FuturesSpec, register_spec

CN_FUTURES_VENUES: tuple[str, ...] = ("SHFE", "DCE", "CZCE", "INE", "GFEX")
ALL_FUTURES_VENUES: tuple[str, ...] = ("CFFEX", *CN_FUTURES_VENUES)
MARKET = "cn_futures"
SPEC_VERSION = "cn_futures.v1"
#: 交易所官方日线（SHFE/INE/CZCE/GFEX）
DATASET_SOURCE = "exchange_official"
#: 大商所官方被 412 反爬，日线改走新浪
SINA_DATASET_SOURCE = "sina"
DEFAULT_PRICE_TICK = Decimal("0.01")
DEFAULT_MULTIPLIER = Decimal(1)

_RAW_RE = re.compile(r"^(?P<prefix>[A-Za-z]{1,2})(?P<digits>\d{3,4})$")


class CnFuturesIdentityError(ValueError):
    """商品期货代码/规格不合法。"""


@dataclass(frozen=True, slots=True)
class CnFuturesProduct:
    """品种级事实；合约生命周期仍逐合约来自目录/交易所。"""

    underlying: str
    venue: str


def is_cn_futures_venue(venue: Any) -> bool:
    return str(venue or "").strip().upper() in CN_FUTURES_VENUES


def product_of_raw(raw_symbol: str) -> str:
    """``rb2605`` → ``rb``；``SR605`` → ``sr``（统一小写做目录分组）。"""
    matched = _RAW_RE.fullmatch(str(raw_symbol or "").strip())
    if matched is None:
        raise CnFuturesIdentityError(f"无法从 {raw_symbol!r} 提取商品期货品种代码")
    return matched.group("prefix").lower()


def czce_to_four(raw_symbol: str, *, today: date | None = None) -> str:
    """郑商所三位年月 → 四位（``SR605`` → ``SR2605``）。

    ponytail: 三位代码只含年份个位，按「离当前年份最近的十年」推年；2030 年后
    仍成立，但跨十年边界的合约（如 2029 年底挂 2030 合约）需要以交易所目录为准。
    """
    matched = _RAW_RE.fullmatch(str(raw_symbol or "").strip())
    if matched is None or len(matched.group("digits")) != 3:
        return str(raw_symbol or "").strip().upper()
    year_digit = int(matched.group("digits")[0])
    month = int(matched.group("digits")[1:])
    current = today or date.today()
    year = (current.year // 10) * 10 + year_digit
    if year < current.year - 5:
        year += 10
    return f"{matched.group('prefix').upper()}{year % 100:02d}{month:02d}"


def czce_to_three(raw_symbol: str) -> str:
    """四位年月 → 郑商所三位（``SR2605`` → ``SR605``）。"""
    matched = _RAW_RE.fullmatch(str(raw_symbol or "").strip())
    if matched is None or len(matched.group("digits")) != 4:
        return str(raw_symbol or "").strip().upper()
    digits = matched.group("digits")
    return f"{matched.group('prefix').upper()}{int(digits[:2]) % 10}{digits[2:]}"


def provider_symbol(venue: str, raw_symbol: str) -> str:
    """官方日线接口里的合约代码：郑商所保持三位，其余四位大写。"""
    normalized_venue = str(venue or "").strip().upper()
    raw = str(raw_symbol or "").strip().upper()
    if normalized_venue == "CZCE":
        return czce_to_three(raw) if len(_digits(raw)) == 4 else raw
    return raw


def sina_symbol(venue: str, raw_symbol: str) -> str:
    """新浪接口里的合约代码：郑商所必须四位（``SR605`` → ``SR2701`` 形态）。"""
    normalized_venue = str(venue or "").strip().upper()
    raw = str(raw_symbol or "").strip().upper()
    if normalized_venue == "CZCE" and len(_digits(raw)) == 3:
        return czce_to_four(raw)
    return raw


def _digits(raw_symbol: str) -> str:
    matched = _RAW_RE.fullmatch(str(raw_symbol or "").strip())
    return matched.group("digits") if matched else ""


def is_main_series(value: str) -> bool:
    """``rb`` / ``rb.SHFE`` 这类无年月的品种代码是主力连续 ID，不是可回测合约。"""
    text = str(value or "").strip().upper()
    raw = text.rsplit(".", 1)[0] if "." in text else text
    return bool(re.fullmatch(r"[A-Z]{1,2}", raw))


def cn_futures_raw_symbol(value: str, venue: str | None = None) -> tuple[str, str]:
    """解析完整 ID / 裸代码，返回 ``(raw, venue)``；拒绝品种主力等非合约代码。"""
    text = str(value or "").strip().upper()
    if not text:
        raise CnFuturesIdentityError("商品期货合约代码不能为空")
    if "." in text:
        parsed = InstrumentId(text)
        resolved_venue = parsed.venue
        raw = parsed.symbol
    else:
        resolved_venue = str(venue or "").strip().upper()
        raw = text
    if not is_cn_futures_venue(resolved_venue):
        raise CnFuturesIdentityError(f"{value!r} 不是商品期货合约：venue 必须为 {', '.join(CN_FUTURES_VENUES)}")
    matched = _RAW_RE.fullmatch(raw)
    if matched is None:
        raise CnFuturesIdentityError(
            f"仅支持「品种代码 + 年月」的商品期货合约（如 rb2605、SR605、lc2607），"
            f"收到 {value!r}；主力连续/品种代码不是可回测合约"
        )
    digits = matched.group("digits")
    if resolved_venue == "CZCE":
        if len(digits) not in (3, 4):
            raise CnFuturesIdentityError(f"郑商所合约年月应为三位或四位，收到 {raw!r}")
    elif len(digits) != 4:
        raise CnFuturesIdentityError(f"{resolved_venue} 合约年月应为四位（如 rb2605），收到 {raw!r}")
    return raw, resolved_venue


def cn_futures_instrument_id(value: str, venue: str | None = None) -> str:
    raw, resolved_venue = cn_futures_raw_symbol(value, venue=venue)
    return str(InstrumentId.from_parts(raw, resolved_venue))


def cn_futures_spec(
    value: str,
    *,
    venue: str | None = None,
    listed_at: str | date | None = None,
    last_trade_date: str | date | None = None,
    multiplier: Decimal | float | str | None = None,
    price_tick: Decimal | float | str | None = None,
    underlying: str | None = None,
) -> FuturesSpec:
    """构造商品期货静态规格；生命周期/乘数由目录或抓取结果回填。"""
    instrument_id = cn_futures_instrument_id(value, venue=venue)
    raw = instrument_id.rsplit(".", 1)[0]
    resolved_venue = instrument_id.rsplit(".", 1)[1]
    listed = _iso_date(listed_at, "listed_at", instrument_id)
    expiry = _iso_date(last_trade_date, "last_trade_date", instrument_id)
    if listed and expiry and listed > expiry:
        raise CnFuturesIdentityError(f"{instrument_id} 的上市日 {listed} 晚于最后交易日 {expiry}")
    product = underlying or product_of_raw(raw)
    return FuturesSpec(
        instrument_id=instrument_id,
        venue=resolved_venue,
        raw_symbol=raw,
        market=MARKET,
        currency="CNY",
        settlement_currency="CNY",
        instrument_class="futures",
        multiplier=_decimal(multiplier, DEFAULT_MULTIPLIER),
        lot_size=1,
        price_tick=_decimal(price_tick, DEFAULT_PRICE_TICK),
        t_plus_one=False,
        interval="1d",
        listed_at=listed,
        last_trade_date=expiry,
        cash_settlement=False,
        extra={"underlying": str(product).lower(), "spec_version": SPEC_VERSION},
    )


def _decimal(value: Any, default: Decimal) -> Decimal:
    if value in (None, ""):
        return default
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise CnFuturesIdentityError(f"商品期货乘数/最小跳动不是数值: {value!r}") from exc
    return result if result.is_finite() else default


def _iso_date(value: Any, field: str, instrument_id: str) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError as exc:
        raise CnFuturesIdentityError(f"{instrument_id} 的 {field} 不是合法日期: {value!r}") from exc


def register_cn_futures_spec(db, spec: FuturesSpec) -> None:
    """统一规格 + futures_instruments 双写；不覆盖目录运营状态。"""
    # 函数内 import：collector/__init__ 会反向 import 本模块（routes→archive→main_series），
    # 顶层 import 会形成 share ↔ collector 的循环导入，只有单独 import provider 时才暴露。
    from collector.db.models import FuturesInstrument

    if spec.market != MARKET or spec.instrument_class != "futures":
        raise CnFuturesIdentityError(f"{spec.instrument_id} 不是 {MARKET}/futures 规格")
    register_spec(db, spec)
    future = db.scalar(sa.select(FuturesInstrument).where(FuturesInstrument.instrument_id == spec.instrument_id))
    if future is None:
        future = FuturesInstrument(
            instrument_id=spec.instrument_id,
            asset_class="futures",
            instrument_class="futures",
            venue=spec.venue,
            raw_symbol=spec.raw_symbol,
            name=f"{spec.extra.get('underlying', '').upper()} {spec.raw_symbol}".strip(),
            status="active",
        )
        db.add(future)
    future.underlying = spec.extra.get("underlying")
    future.multiplier = spec.multiplier
    future.tick_size = spec.price_tick
    future.expiry = date.fromisoformat(spec.last_trade_date) if spec.last_trade_date else future.expiry
    future.listed_at = date.fromisoformat(spec.listed_at) if spec.listed_at else future.listed_at
    db.flush()


def contract_from_directory(db, instrument_id: str):
    from collector.db.models import FuturesInstrument

    return db.scalar(sa.select(FuturesInstrument).where(FuturesInstrument.instrument_id == instrument_id))


def spec_from_directory(db, instrument_id: str) -> FuturesSpec:
    """目录事实 → 规格；缺目录/生命周期时明确拒绝，不猜年月。"""
    row = contract_from_directory(db, instrument_id)
    if row is None:
        raise CnFuturesIdentityError(f"{instrument_id} 不在 futures_instruments 目录，先同步期货标的目录")
    return cn_futures_spec(
        row.instrument_id,
        listed_at=row.listed_at,
        last_trade_date=row.expiry,
        multiplier=row.multiplier,
        price_tick=row.tick_size,
        underlying=row.underlying,
    )


def futures_spec(value: str) -> FuturesSpec:
    """读侧统一入口：CFFEX 走股指规格，其余六所走商品规格。"""
    venue = InstrumentId(value).venue
    if venue == "CFFEX":
        from market.cffex_if.share import cffex_if_spec

        return cffex_if_spec(value)
    return cn_futures_spec(value)
