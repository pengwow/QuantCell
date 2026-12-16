"""跨市场统一标的标识：``SYMBOL.VENUE``。

``InstrumentId`` 是身份，不是合约规格。交易所原始代码仍叫 ``raw_symbol``，
合约乘数、到期日、精度等应由 Instrument 元数据承载。

加密映射只覆盖当前已接入的 BTC/USDT 等现货与永续；股票、期货必须传完整
ID 或显式注册映射，不能用加密报价币后缀猜测市场。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from vocab import normalize_symbol

InstrumentClass = Literal["spot", "swap", "futures", "equity"]


class InstrumentId(str):
    """不可变的规范标的 ID；字符串形式便于 JSON、SQLite 和字典键直接使用。"""

    __slots__ = ("symbol", "venue")

    def __new__(cls, value: str):
        text = str(value or "").strip().upper()
        symbol, separator, venue = text.rpartition(".")
        if not separator or not symbol or not venue:
            raise ValueError(f"instrument_id 必须为 SYMBOL.VENUE，收到: {value!r}")
        if any(char.isspace() for char in text):
            raise ValueError(f"instrument_id 不能含空白: {value!r}")
        obj = str.__new__(cls, f"{symbol}.{venue}")
        obj.symbol = symbol
        obj.venue = venue
        return obj

    @classmethod
    def from_parts(cls, symbol: str, venue: str) -> InstrumentId:
        return cls(f"{symbol}.{venue}")


@dataclass(frozen=True, slots=True)
class RawInstrument:
    """交易所/数据源原生标识与统一 ID 之间的显式映射。"""

    raw_symbol: str
    venue: str
    instrument_class: InstrumentClass
    instrument_id: InstrumentId


# 已知加密 raw symbol 不做静态枚举：报价币由 normalize/expand 的既有规则识别，
# 但 venue 必须来自调用方显式提供的交易所，绝不默认 BINANCE。
def crypto_instrument_id(
    raw_symbol: str,
    venue: str,
    instrument_class: Literal["spot", "swap"] = "spot",
) -> InstrumentId:
    """把交易所原生加密代码映射为统一 ID。

    ``BTCUSDT`` 是 raw；``BTCUSDT-PERP`` 只用于 canonical 永续身份。
    反向转换时必须同时使用 raw_symbol 和 market_type，不能从 ID 猜测结算方式。
    """
    raw = normalize_symbol(raw_symbol)
    if not raw:
        raise ValueError("raw_symbol 不能为空")
    normalized_venue = str(venue or "").strip().upper()
    if not normalized_venue:
        raise ValueError("加密 instrument 映射缺少显式 venue")
    suffix = "-PERP" if instrument_class == "swap" else ""
    return InstrumentId.from_parts(f"{raw}{suffix}", normalized_venue)


def to_raw_symbol(instrument_id: str | InstrumentId) -> str:
    """当前加密映射的反向转换；股票/期货的特殊代码由适配器另行注册。"""
    parsed = InstrumentId(instrument_id)
    if parsed.symbol.endswith("-PERP"):
        return parsed.symbol[: -len("-PERP")]
    return parsed.symbol


def to_venue_symbol(instrument_id: str | InstrumentId) -> str:
    """统一 ID → 交易所原生代码（REST/WS 请求用）。

    OKX 永续原生 instId 是 ``BASE-QUOTE-SWAP``（如 ``BTC-USDT-SWAP``），
    与统一 ID 的 ``BTCUSDT-PERP.OKX`` 不同形；这里做唯一映射，
    避免调用方各自拼 ``-SWAP`` 后缀。其他 venue 沿用 ``to_raw_symbol``。
    """
    parsed = InstrumentId(instrument_id)
    raw = to_raw_symbol(parsed)
    if parsed.venue != "OKX":
        return raw
    if not parsed.symbol.endswith(("-PERP", "-SWAP")):
        return raw  # OKX 现货/非永续：worker 未放行，按原代码透传
    if raw.endswith("-SWAP"):
        return raw
    base, quote = split_legacy_crypto_symbol(raw)
    return f"{base}-{quote}-SWAP"


def crypto_identity(instrument_id: str | InstrumentId) -> tuple[str, str, Literal["spot", "swap"]]:
    """加密 instrument_id → (compact raw, venue, spot|swap)。

    ``-PERP`` 后缀是加密永续的身份约定（见 ``crypto_instrument_id``），
    反向解析不需要查目录；调用方要拿交易所原生代码请查标的目录。
    """
    parsed = InstrumentId(instrument_id)
    instrument_class: Literal["spot", "swap"] = "swap" if parsed.symbol.endswith("-PERP") else "spot"
    return to_raw_symbol(parsed), parsed.venue, instrument_class


def validate_instrument_ids_for_trading_mode(instrument_ids: list[str] | tuple[str, ...], trading_mode: str) -> None:
    """回测/运行模式必须与每个 ID 的市场/合约类别一致。

    加密检查 ``-PERP`` 后缀；A 股委托给 ``market.cn_a_share`` 的显式主板规格，
    不能走加密 quote 推断。其他市场不能仅凭后缀猜测，由对应适配器负责。
    """
    mode = str(trading_mode or "spot").lower()
    if mode == "equity":
        # 函数内 import：cn_a_share 反向依赖本模块，顶部导入会形成循环。
        from market.cn_a.share import cn_a_share_spec

        for value in instrument_ids:
            cn_a_share_spec(value)
        return
    if mode not in {"spot", "futures"}:
        raise ValueError(f"不支持的 trading_mode={trading_mode!r}，可选 spot/futures/equity")
    expected_perp = mode == "futures"
    for value in instrument_ids:
        parsed = InstrumentId(value)
        is_perp = parsed.symbol.endswith("-PERP")
        if is_perp != expected_perp:
            expected = "永续(-PERP)" if expected_perp else "现货(非 -PERP)"
            raise ValueError(
                f"标的 {parsed} 与 trading_mode={mode} 不一致：该模式要求{expected}；请同时修正标的列表和交易模式"
            )


def raw_instrument_map(instrument_ids: list[str] | tuple[str, ...]) -> dict[str, str]:
    """建立 raw symbol -> instrument_id 映射；数据源无法区分多 venue 时直接拒绝。

    当前本地 K 线/采集表没有 venue 列。同一个 raw 同时出现在 BINANCE 和 OKX
    时，继续加载会把两家数据混到一起，因此这一限制是必要的，而不是静默选一个。
    """
    mapping: dict[str, str] = {}
    for value in instrument_ids:
        instrument_id = str(InstrumentId(value))
        raw = normalize_symbol(to_raw_symbol(instrument_id))
        previous = mapping.get(raw)
        if previous is not None and previous != instrument_id:
            raise ValueError(
                f"raw symbol {raw} 同时映射到 {previous} 和 {instrument_id}；"
                "当前数据源未按 venue 隔离，不能安全回测/运行"
            )
        mapping[raw] = instrument_id
    return mapping


def engine_instrument_key(instrument_id: str | InstrumentId) -> str:
    """当前 axon 加密内核的 BASE/QUOTE 规格键，禁止用于 API/报告身份。

    股票/期货需要先实现对应 Instrument 元数据与适配器；这里宁可明确拒绝，
    也不能把无报价后缀的代码伪装成某个现货加密交易对。
    """
    raw = to_raw_symbol(instrument_id)
    base, quote = split_legacy_crypto_symbol(raw)
    return f"{base}/{quote}"


def split_legacy_crypto_symbol(symbol: str) -> tuple[str, str]:
    """拆分 BTC/USDT、BTC-USDT、BTCUSDT、BTCUSDT-PERP，返回 (base, quote)。

    仅用于加密合约规格构造；完整 InstrumentId 应先经 ``to_raw_symbol``
    去除 venue 和 canonical `-PERP` 后缀，不能把它们误当成 base/quote。
    """
    text = str(symbol or "").upper()
    if "." in text:
        raise ValueError("完整 instrument_id 不能按 BASE/QUOTE 拆分")
    text = text.removesuffix("-PERP")
    if "/" in text:
        base, quote = text.split("/", 1)
        if base and quote:
            return base, quote
    normalized = normalize_symbol(text)
    # 与 vocab.expand_symbol 保持同一报价表，避免两处后缀规则漂移。
    from vocab import _SYMBOL_QUOTES

    for quote in _SYMBOL_QUOTES:
        if normalized.endswith(quote) and len(normalized) > len(quote):
            return normalized[: -len(quote)], quote
    raise ValueError(f"无法识别加密交易对的 base/quote: {symbol!r}")
