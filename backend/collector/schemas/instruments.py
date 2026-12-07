"""标的目录 API 响应模型。"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class InstrumentAttributes(BaseModel):
    """类型专属字段；按 asset_class 只填其中一组。"""

    # stock
    board: str | None = None
    lot_size: int | None = None
    currency: str | None = None
    # crypto
    base: str | None = None
    quote: str | None = None
    precision: dict | None = None
    limits: dict | None = None
    # futures
    underlying: str | None = None
    multiplier: float | None = None
    tick_size: float | None = None
    margin_rate: float | None = None
    expiry: date | None = None
    is_main: bool | None = None


class InstrumentItem(BaseModel):
    instrument_id: str
    asset_class: str
    instrument_class: str
    venue: str
    raw_symbol: str
    name: str | None = None
    status: str
    listed_at: date | None = None
    delisted_at: date | None = None
    attributes: InstrumentAttributes | None = None


class InstrumentListData(BaseModel):
    items: list[InstrumentItem] = Field(default_factory=list)
    total: int = 0
