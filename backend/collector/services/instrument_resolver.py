"""采集请求的 instrument_id 解析：唯一身份 → 采集所需的 Venue / raw / 类别。

采集入口只收 ``instrument_id``；Venue、raw symbol、市场口径都必须从标的目录
反查，不允许再让调用方同时传 ``symbols + exchange``（两处口径不一致时无法判
断谁是对的）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from instrument_ids import InstrumentId
from markets.capabilities import ensure_supported
from markets.catalog import MarketSelectionError

from ..services.instrument_service import get_instrument


class CollectionInstrumentError(ValueError):
    """采集身份解析失败；``code`` 供路由转成稳定的错误码。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}" if message else code)


@dataclass(frozen=True, slots=True)
class CollectionInstrument:
    """一个标的在采集侧的全部派生口径。"""

    instrument_id: str
    asset_class: str
    instrument_class: str
    venue: str
    raw_symbol: str

    @property
    def candle_type(self) -> str:
        """K 线目录市场段：spot / future。"""
        return "spot" if self.instrument_class == "spot" else "future"

    @property
    def deriv_market(self) -> str:
        """衍生数据市场段：spot / um（币本位 cm 无法从 ID 判定，见请求的 settle 提示）。"""
        return "spot" if self.instrument_class == "spot" else "um"


def resolve_collection_instruments(db: Any, instrument_ids: list[str]) -> list[CollectionInstrument]:
    """按请求顺序解析并校验标的；任一不合法都整体拒绝，不做部分放行。"""
    ids = list(dict.fromkeys(str(value).strip() for value in instrument_ids if str(value).strip()))
    if not ids:
        raise CollectionInstrumentError("instrument_ids_empty", "至少选择一个标的")

    items: list[CollectionInstrument] = []
    missing: list[str] = []
    for instrument_id in ids:
        try:
            row = get_instrument(db, instrument_id)
        except ValueError:
            # 连 SYMBOL.VENUE 的格式都不对，和「目录里没有」分开报，便于前端提示
            raise CollectionInstrumentError(
                "instrument_id_malformed", f"{instrument_id} 不是合法的 SYMBOL.VENUE"
            ) from None
        if row is None:
            missing.append(instrument_id)
            continue
        if row["status"] != "active":
            raise CollectionInstrumentError(
                "instrument_not_active",
                f"{instrument_id} 状态为 {row['status']}，不能采集",
            )
        items.append(
            CollectionInstrument(
                instrument_id=row["instrument_id"],
                asset_class=row["asset_class"],
                instrument_class=row["instrument_class"],
                venue=row["venue"],
                raw_symbol=row["raw_symbol"],
            )
        )

    if missing:
        raise CollectionInstrumentError(
            "instrument_not_found",
            f"标的目录里没有 {', '.join(missing)}（先同步标的目录，或改用已有的 instrument_id）",
        )

    asset_classes = {item.asset_class for item in items}
    if len(asset_classes) > 1:
        raise CollectionInstrumentError(
            "mixed_asset_class",
            f"一个采集任务只能包含同一资产类别，收到 {', '.join(sorted(asset_classes))}",
        )

    for item in items:
        try:
            ensure_supported("collection", item.asset_class, item.venue, item.instrument_class)
        except MarketSelectionError as exc:
            raise CollectionInstrumentError(exc.code, str(exc)) from exc

    return items


def unique_field(items: list[CollectionInstrument], field: str) -> list[str]:
    """按出现顺序去重取某个字段（venues 之类的小工具）。"""
    return list(dict.fromkeys(getattr(item, field) for item in items))


def validate_collection_data_type(data_type: str, items: list[CollectionInstrument]) -> None:
    """数据类型与已解析标的的相容性；不合法整体拒绝。"""
    from ..schemas.data import _FUTURES_ONLY_TYPES, _KLINE_TYPES

    if data_type in _FUTURES_ONLY_TYPES:
        spot = [item.instrument_id for item in items if item.instrument_class == "spot"]
        if spot:
            raise CollectionInstrumentError(
                "data_type_market_mismatch",
                f"{data_type} 仅支持合约标的，收到现货 {', '.join(spot)}",
            )
    # 衍生/归档目前只有 Binance 适配器（DerivCollector 走 fapi/dapi，ArchiveCollector 走
    # Binance Vision）。选 OKX 只会拿 OKX 的符号去请求 Binance，白建一个必失败的任务。
    # 等 OKX 衍生适配器接上、且落盘按 Venue 分区后，放开这里。
    if data_type not in _KLINE_TYPES and items and items[0].asset_class == "crypto":
        unsupported = sorted({item.venue for item in items if item.venue != "BINANCE"})
        if unsupported:
            raise CollectionInstrumentError(
                "data_type_venue_not_supported",
                f"{data_type} 目前只接了 BINANCE 数据源，不支持 {', '.join(unsupported)}",
            )
