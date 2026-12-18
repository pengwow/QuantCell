"""标的目录查询服务：/data/instruments 的读模型。

物理表按资产拆开；不传 asset_class 时走只读视图 `instruments`（公共列），
传 asset_class 时直接查物理表并带类型专属 attributes。
"""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from sqlalchemy import or_

from instrument_ids import InstrumentId

from ..db.models import CryptoInstrument, FuturesInstrument, StockInstrument

ASSET_MODELS = {
    "crypto": CryptoInstrument,
    "stock": StockInstrument,
    "futures": FuturesInstrument,
}

#: 股票市场 → venue 集合；market 只对 stock 生效（crypto/futures 没有市场维度）
STOCK_MARKET_VENUES: dict[str, tuple[str, ...]] = {
    "cn_a": ("XSHG", "XSHE", "BJSE"),
    "us": ("XNYS", "XNAS"),
}

_VIEW_COLUMNS = "instrument_id, asset_class, instrument_class, venue, raw_symbol, name, status, listed_at, delisted_at"


def _json_or_empty(value: str | None) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except TypeError, ValueError:
        return {}


def _serialize(row: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "instrument_id": row.instrument_id,
        "asset_class": row.asset_class,
        "instrument_class": row.instrument_class,
        "venue": row.venue,
        "raw_symbol": row.raw_symbol,
        "name": row.name,
        "status": row.status,
        "listed_at": row.listed_at.isoformat() if row.listed_at else None,
        "delisted_at": row.delisted_at.isoformat() if row.delisted_at else None,
        "attributes": None,
    }
    if isinstance(row, CryptoInstrument):
        item["attributes"] = {
            "base": row.base,
            "quote": row.quote,
            "precision": _json_or_empty(row.precision),
            "limits": _json_or_empty(row.limits),
        }
    elif isinstance(row, StockInstrument):
        item["attributes"] = {
            "board": row.board,
            "lot_size": row.lot_size,
            "currency": row.currency,
        }
    elif isinstance(row, FuturesInstrument):
        item["attributes"] = {
            "underlying": row.underlying,
            "multiplier": float(row.multiplier) if row.multiplier is not None else None,
            "tick_size": float(row.tick_size) if row.tick_size is not None else None,
            "margin_rate": float(row.margin_rate) if row.margin_rate is not None else None,
            "expiry": row.expiry.isoformat() if row.expiry else None,
            "is_main": row.is_main,
        }
    return item


def _asset_query(
    db: Any,
    model: type,
    *,
    venue: str | None,
    status: str | None,
    q: str | None,
    instrument_class: str | None,
    board: str | None,
    product: str | None,
    quote: str | None,
    instrument_ids: list[str] | None = None,
    market: str | None = None,
):
    query = db.query(model)
    if venue:
        query = query.filter(model.venue == venue.strip().upper())
    if market:
        venues = STOCK_MARKET_VENUES.get(market)
        if venues is None:
            raise ValueError(f"未知股票市场: {market!r}（可选 {', '.join(STOCK_MARKET_VENUES)}）")
        query = query.filter(model.venue.in_(venues))
    if status:
        query = query.filter(model.status == status)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(or_(model.raw_symbol.ilike(like), model.name.ilike(like)))
    if instrument_class:
        query = query.filter(model.instrument_class == instrument_class)
    if board:
        query = query.filter(model.board == board)
    if product:
        query = query.filter(model.underlying == product)
    if quote:
        query = query.filter(model.quote == quote.upper())
    if instrument_ids:
        query = query.filter(model.instrument_id.in_(instrument_ids))
    return query


def list_instruments(
    db: Any,
    *,
    asset_class: str | None = None,
    venue: str | None = None,
    status: str | None = None,
    q: str | None = None,
    instrument_class: str | None = None,
    board: str | None = None,
    product: str | None = None,
    quote: str | None = None,
    instrument_ids: list[str] | None = None,
    limit: int = 100,
    offset: int = 0,
    market: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    if asset_class:
        model = ASSET_MODELS[asset_class]
        query = _asset_query(
            db,
            model,
            venue=venue,
            status=status,
            q=q,
            instrument_class=instrument_class,
            board=board,
            product=product,
            quote=quote,
            instrument_ids=instrument_ids,
            market=market,
        )
        total = query.count()
        rows = query.offset(offset).limit(limit).all()
        return [_serialize(row) for row in rows], total

    conditions = ["1 = 1"]
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if venue:
        conditions.append("venue = :venue")
        params["venue"] = venue.strip().upper()
    if status:
        conditions.append("status = :status")
        params["status"] = status
    if q:
        conditions.append("(LOWER(raw_symbol) LIKE :q OR LOWER(COALESCE(name, '')) LIKE :q)")
        params["q"] = f"%{q.strip().lower()}%"
    if instrument_class:
        conditions.append("instrument_class = :instrument_class")
        params["instrument_class"] = instrument_class
    where = " AND ".join(conditions)
    total = db.execute(sa.text(f"SELECT COUNT(*) FROM instruments WHERE {where}"), params).scalar_one()
    rows = db.execute(
        sa.text(
            f"SELECT {_VIEW_COLUMNS} FROM instruments WHERE {where} "
            "ORDER BY asset_class, instrument_id LIMIT :limit OFFSET :offset"
        ),
        params,
    ).mappings()
    return [
        {
            "instrument_id": row["instrument_id"],
            "asset_class": row["asset_class"],
            "instrument_class": row["instrument_class"],
            "venue": row["venue"],
            "raw_symbol": row["raw_symbol"],
            "name": row["name"],
            "status": row["status"],
            "listed_at": row["listed_at"],
            "delisted_at": row["delisted_at"],
            "attributes": None,
        }
        for row in rows
    ], total


def list_futures_products(db: Any) -> list[dict[str, Any]]:
    """期货品种选项（目录 facets）：按 (venue, underlying) 聚合在挂合约。

    ``name`` 取目录里的品种名称（如「聚乙烯月均价期货」）；大商所月均价期货的
    品种代码是上游给的 ``l_f`` / ``pp_f`` / ``v_f``，不是交易所标准代码，原样
    保留（主力连续/筛选都按它分组），展示名以 ``name`` 为准。这里直接 GROUP BY
    出品种，不靠前端拉一页合约去重，目录超过一页也不会漏品种。
    """
    rows = (
        db.query(
            FuturesInstrument.venue,
            FuturesInstrument.underlying,
            sa.func.max(FuturesInstrument.name),
            sa.func.count(FuturesInstrument.instrument_id),
        )
        .filter(
            FuturesInstrument.status == "active",
            FuturesInstrument.underlying.isnot(None),
            FuturesInstrument.underlying != "",
        )
        .group_by(FuturesInstrument.venue, FuturesInstrument.underlying)
        .order_by(FuturesInstrument.venue, FuturesInstrument.underlying)
        .all()
    )
    return [
        {
            "venue": venue,
            "underlying": underlying,
            "name": name or underlying,
            "count": count,
        }
        for venue, underlying, name, count in rows
    ]


def get_instrument(db: Any, instrument_id: str) -> dict[str, Any] | None:
    # 先校验身份格式，避免把任意字符串带进查询。
    InstrumentId(instrument_id)
    asset_class = db.execute(
        sa.text("SELECT asset_class FROM instruments WHERE instrument_id = :id"),
        {"id": instrument_id},
    ).scalar_one_or_none()
    if not asset_class:
        return None
    model = ASSET_MODELS.get(asset_class)
    if model is None:
        return None
    row = db.get(model, instrument_id)
    return _serialize(row) if row else None
