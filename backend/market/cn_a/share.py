"""沪深主板 A 股（cn_a）标的身份与规格。

仅覆盖沪深主板普通 A 股；科创板（688/689）、创业板（300/301）、北交所/新三板、
B 股（900/200）等板块由对应代码段显式拒绝。规则不得泛化为全市场代码猜测：
其他市场（加密、期货、美股）必须走各自的显式映射。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from decimal import Decimal

from sqlalchemy import select

from collector.db.models import InstrumentSpecRecord
from instrument_ids import InstrumentId

# 上交所主板代码段（605 为 2021 年起启用的新段）
SSE_MAIN_PREFIXES: tuple[str, ...] = ("600", "601", "603", "605")
# 深交所主板代码段（002/003 于 2021 年深主板合并后同属主板）
SZSE_MAIN_PREFIXES: tuple[str, ...] = ("000", "001", "002", "003")

CN_A_VENUES: frozenset[str] = frozenset({"XSHG", "XSHE"})
# 静态主板规格的版本标识：结果 JSON 用它追溯本次回测采用的身份/交易规则。
CN_A_SPEC_VERSION = "cn_a_main_board.v1"


def main_board_venue(raw_code: str) -> str:
    """按六位代码段推导沪深主板 venue；不支持板块抛 ValueError。

    只接受纯六位数字；科创板/创业板/北交所/新三板/B 股均被明确拒绝，
    避免把不支持的交易规则静默当成主板普通 A 股处理。
    """
    code = str(raw_code or "").strip()
    if len(code) != 6 or not code.isdigit():
        raise ValueError(f"A 股 raw 代码必须为 6 位数字，收到: {raw_code!r}")
    if code.startswith(SSE_MAIN_PREFIXES):
        return "XSHG"
    if code.startswith(SZSE_MAIN_PREFIXES):
        return "XSHE"
    raise ValueError(
        f"A 股代码 {code} 不属于沪深主板普通 A 股（科创板 688/689、创业板 300/301、"
        "北交所/新三板、B 股 900/200 等板块暂不支持）"
    )


def cn_a_share_instrument_id(raw_code: str, venue: str | None = None) -> InstrumentId:
    """六位 A 股代码 → 完整 ID（``600000.XSHG`` / ``000001.XSHE``）。

    Args:
        raw_code: 六位数字代码。
        venue: 可选显式 venue；提供时必须与代码段推导一致（冲突即拒绝），
            不提供时按代码段推导。绝不默认 BINANCE 或其他加密 venue。
    """
    derived = main_board_venue(raw_code)
    if venue is not None:
        normalized = str(venue).strip().upper()
        if normalized not in CN_A_VENUES:
            raise ValueError(f"venue={venue!r} 不是 A 股市场 venue（可选 XSHG/XSHE）")
        if normalized != derived:
            raise ValueError(f"A 股代码 {raw_code} 按代码段属于 {derived}，与显式 venue={normalized} 不一致")
    return InstrumentId.from_parts(str(raw_code).strip(), derived)


@dataclass(frozen=True, slots=True)
class EquityInstrumentSpec:
    """A 股（沪深主板）股票合约规格。

    数量语义是股数（非合约张数），multiplier 恒为 1；lot_size=100 表示
    买入申报按 100 股整手。t_plus_one=True 表示当日买入次日才可卖出。
    """

    instrument_id: str
    venue: str
    raw_symbol: str
    instrument_class: str = "equity"
    market: str = "cn_a"
    currency: str = "CNY"
    multiplier: Decimal = Decimal(1)
    lot_size: int = 100
    price_tick: Decimal = Decimal("0.01")
    t_plus_one: bool = True
    interval: str = "1d"


def cn_a_share_spec(value: str, venue: str | None = None) -> EquityInstrumentSpec:
    """从完整 ID（或带显式 venue 的 raw 代码）构造 A 股规格。

    非 A 股 venue、缺 venue 的 raw、不支持板块均明确拒绝；
    未知代码不得落入加密 quote 推断或默认规格。
    """
    text = str(value or "").strip()
    if "." in text:
        parsed = InstrumentId(text)
        if parsed.venue not in CN_A_VENUES:
            raise ValueError(f"{value!r} 不是 A 股市场标的（venue 需为 XSHG/XSHE）")
        raw_code = parsed.symbol
        derived = main_board_venue(raw_code)
        if parsed.venue != derived:
            raise ValueError(f"A 股代码 {raw_code} 按代码段属于 {derived}，与 {parsed.venue} 不一致")
        instrument_id = str(parsed)
    else:
        instrument_id = str(cn_a_share_instrument_id(text, venue=venue))
    parsed = InstrumentId(instrument_id)
    return EquityInstrumentSpec(
        instrument_id=instrument_id,
        venue=parsed.venue,
        raw_symbol=parsed.symbol,
    )


def register_cn_a_spec(db, spec: EquityInstrumentSpec) -> InstrumentSpecRecord:
    """幂等注册/更新 A 股静态规格；下载与迁移脚本共用。"""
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


def require_active_cn_a_spec(db, spec: EquityInstrumentSpec) -> InstrumentSpecRecord:
    """回测准入：规格必须已注册且 active，不能仅凭代码段推断可交易。

    语法合法只说明身份格式正确；是否已下载/下架/停用由注册表决定。
    """
    record = db.scalar(select(InstrumentSpecRecord).where(InstrumentSpecRecord.instrument_id == spec.instrument_id))
    if record is None:
        raise ValueError(
            f"{spec.instrument_id} 尚未注册 A 股合约规格；请先下载该标的日线以完成注册，未注册/已下架标的不能回测"
        )
    if not record.active:
        raise ValueError(f"{spec.instrument_id} 的合约规格已停用（active=false），不能创建回测")
    if record.venue != spec.venue or record.raw_symbol != spec.raw_symbol:
        raise ValueError(f"{spec.instrument_id} 规格注册的 venue/raw 与身份不一致")
    if record.market != "cn_a" or record.instrument_class != "equity":
        raise ValueError(f"{spec.instrument_id} 注册的不是 cn_a/equity 规格")
    if record.currency != "CNY" or record.lot_size != 100 or record.t_plus_one is not True:
        raise ValueError(f"{spec.instrument_id} 的 CNY/整手/T+1 规格与 A 股回测要求不一致")
    return record
