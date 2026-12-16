"""主力连续生成器：每日持仓量最大合约 + 价差法复权。

不伪装成具体合约：文件存 ``futures/{venue}/main/{product}.parquet``，行内
``contract`` 记录当日实际选中的合约，``roll_flag=1`` 标记换月日。
价差法（difference adjustment）：换月日累计 ``旧合约收盘 - 新合约收盘``，
对之后的 OHLC 加上该偏移，保证复权价在换月日连续（不做比例复权）。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from . import parquet_store
from .share import CnFuturesIdentityError, product_of_raw

#: 主力连续列：合约日线扩展列 + 当日合约 + 换月标记
MAIN_COLUMNS = parquet_store.MAIN_COLUMNS


def _contract_product(row) -> str:
    underlying = (row.underlying or "").strip().lower()
    return underlying or product_of_raw(row.raw_symbol)


def _load_contract_frames(db, venue: str, product: str, base_dir=None) -> dict[str, pd.DataFrame]:
    from collector.db.models import FuturesInstrument

    rows = db.query(FuturesInstrument).filter(FuturesInstrument.venue == venue).all()
    frames: dict[str, pd.DataFrame] = {}
    for row in rows:
        if _contract_product(row) != product:
            continue
        frame = parquet_store.read_bars(row.instrument_id, base_dir=base_dir)
        if frame.empty:
            continue
        frame = frame.copy()
        frame["trading_date"] = [parquet_store.ns_to_trade_date(int(ts)) for ts in frame["timestamp"]]
        frames[row.instrument_id] = frame.sort_values("trading_date").reset_index(drop=True)
    return frames


def build_main_series(db, venue: str, product: str, *, base_dir=None) -> dict[str, Any]:
    """由逐合约日线重建一个品种的主力连续并落盘。"""
    normalized_venue = str(venue or "").strip().upper()
    normalized_product = str(product or "").strip().lower()
    if not normalized_venue or not normalized_product:
        raise CnFuturesIdentityError("主力连续必须指定 venue 与 product")

    frames = _load_contract_frames(db, normalized_venue, normalized_product, base_dir=base_dir)
    if not frames:
        raise CnFuturesIdentityError(f"{normalized_venue} {normalized_product} 没有可用的逐合约日线；先采集具体合约")

    by_date: dict[str, list[tuple[str, Any]]] = {}
    for instrument_id, frame in frames.items():
        for record in frame.itertuples(index=False):
            by_date.setdefault(str(record.trading_date), []).append((instrument_id, record))

    last_close: dict[str, float] = {}
    rows: list[dict[str, Any]] = []
    offset = 0.0
    previous_contract: str | None = None
    roll_count = 0

    for trading_date in sorted(by_date):
        candidates = []
        for instrument_id, record in by_date[trading_date]:
            candidates.append((float(record.open_interest), instrument_id, record))
        # 持仓量最大；平手取合约代码最小，保证固定样本结果稳定
        candidates.sort(key=lambda item: (-item[0], item[1]))
        _chosen_oi, contract, record = candidates[0]
        roll_flag = 0
        if previous_contract is not None and contract != previous_contract:
            old_close = last_close.get(previous_contract)
            if old_close is not None:
                offset += old_close - float(record.close)
                roll_count += 1
                roll_flag = 1
        source = record.source if not pd.isna(getattr(record, "source", None)) else "main"
        rows.append(
            {
                "timestamp": int(record.timestamp),
                "open": float(record.open) + offset,
                "high": float(record.high) + offset,
                "low": float(record.low) + offset,
                "close": float(record.close) + offset,
                "volume": float(record.volume),
                "amount": float(record.amount) if not pd.isna(record.amount) else 0.0,
                "open_interest": float(record.open_interest),
                "settle": float(record.settle) if not pd.isna(record.settle) else float(record.close),
                "pre_settle": float(record.pre_settle) if not pd.isna(record.pre_settle) else float(record.close),
                "turnover": float(record.turnover) if not pd.isna(record.turnover) else 0.0,
                "source": str(source),
                "contract": contract,
                "roll_flag": roll_flag,
            }
        )
        for instrument_id, item in by_date[trading_date]:
            last_close[instrument_id] = float(item.close)
        previous_contract = contract

    frame = pd.DataFrame(rows)
    written = parquet_store.save_main_series(normalized_venue, normalized_product, frame, base_dir=base_dir)
    return {
        "venue": normalized_venue,
        "product": normalized_product,
        "rows": written,
        "contracts": len(frames),
        "roll_count": roll_count,
        "first_trade_date": frame["timestamp"].map(parquet_store.ns_to_trade_date).min(),
        "last_trade_date": frame["timestamp"].map(parquet_store.ns_to_trade_date).max(),
    }


def build_all_main_series(db, venue: str | None = None, *, base_dir=None) -> list[dict[str, Any]]:
    """按目录里的品种全量重建（单品种失败不影响其他品种）。"""
    from collector.db.models import FuturesInstrument

    venues = [str(venue).strip().upper()] if venue else ["SHFE", "DCE", "CZCE", "INE", "GFEX"]
    results: list[dict[str, Any]] = []
    for name in venues:
        rows = db.query(FuturesInstrument).filter(FuturesInstrument.venue == name).all()
        products = sorted({_contract_product(row) for row in rows})
        for product in products:
            try:
                results.append(build_main_series(db, name, product, base_dir=base_dir))
            except CnFuturesIdentityError:
                continue
    return results


def read_main_series(
    venue: str,
    product: str,
    *,
    start: str | None = None,
    end: str | None = None,
    base_dir=None,
) -> dict[str, Any]:
    """读主力连续；文件不存在时返回空集（不现算、不伪造）。"""
    frame = parquet_store.read_main_series(venue, product, base_dir=base_dir)
    if not frame.empty:
        frame = frame.copy()
        frame["trading_date"] = [parquet_store.ns_to_trade_date(int(ts)) for ts in frame["timestamp"]]
        if start:
            frame = frame[frame["trading_date"] >= str(start)[:10]]
        if end:
            frame = frame[frame["trading_date"] <= str(end)[:10]]
    return {
        "venue": str(venue).upper(),
        "product": str(product).lower(),
        "rows": frame.to_dict("records"),
        "total": len(frame),
        "roll_count": int(frame["roll_flag"].sum()) if not frame.empty else 0,
    }


def list_main_series(venue: str | None = None, *, base_dir=None) -> list[dict[str, str]]:
    return parquet_store.list_main_series(venue, base_dir=base_dir)
