"""股票日线覆盖率读模型：目录 join parquet footer，不建状态表。

- `get_coverage`：按页批量（≤200 个 ID）逐只读 parquet footer（只读元数据，不读整表）；
- `get_summary`：目录 active 数 + 已采集文件集合 + 存储用量，60s TTL 缓存避免翻页反复扫盘。

事实源始终是 parquet 文件本身；「采集中 / 失败」这类过程状态在 task_details，
任务记录删除后自然回到「未采集 / 已采集」两态。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from collector.db.models import StockInstrument
from market.cn_a import parquet_store as cn_a_store
from market.us import parquet_store as us_store
from market.us.share import US_VENUES
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

STOCK_MARKETS: tuple[str, ...] = ("cn_a", "us")
#: 单次批量查询上限：前端按页（默认 100）调，200 留一倍余量，防止有人一次传上万
MAX_COVERAGE_IDS = 200
#: 全市场汇总缓存时长
SUMMARY_TTL_SECONDS = 60.0

_summary_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()


def _store(market: str):
    """市场 → parquet store（模块对象统一暴露 get_meta / list_instruments / get_storage）。"""
    if market == "us":
        return us_store
    if market == "cn_a":
        return cn_a_store
    raise ValueError(f"未知股票市场: {market!r}（可选 {', '.join(STOCK_MARKETS)}）")


def get_coverage(market: str, instrument_ids: list[str]) -> list[dict[str, Any]]:
    """逐只返回覆盖率；没文件的标的返回 has_data=False（不抛错，前端据此标「未采集」）。"""
    if not instrument_ids:
        raise ValueError("instrument_ids 不能为空")
    if len(instrument_ids) > MAX_COVERAGE_IDS:
        raise ValueError(f"instrument_ids 一次最多 {MAX_COVERAGE_IDS} 个，收到 {len(instrument_ids)}")
    store = _store(market)
    items: list[dict[str, Any]] = []
    for instrument_id in instrument_ids:
        meta = store.get_meta(instrument_id)
        if meta is None:
            items.append(
                {
                    "instrument_id": instrument_id,
                    "has_data": False,
                    "first_date": None,
                    "last_date": None,
                    "rows": 0,
                    "bytes": 0,
                    "updated_at": None,
                }
            )
            continue
        items.append(
            {
                "instrument_id": instrument_id,
                "has_data": True,
                "first_date": meta["earliest_date"],
                "last_date": meta["latest_date"],
                "rows": meta["total_rows"],
                "bytes": meta["bytes"],
                "updated_at": meta["updated_at"],
            }
        )
    return items


def get_collected_ids(market: str) -> set[str]:
    """已采集（有 parquet 文件）的完整 instrument_id 集合。"""
    return set(_store(market).list_instruments())


def get_summary(db: Any, market: str) -> dict[str, Any]:
    """目录 active 数 vs 已采集集合 + 存储用量（进程内 TTL 缓存）。"""
    store = _store(market)  # 先校验 market，非法值立即抛错
    now = time.monotonic()
    with _cache_lock:
        cached = _summary_cache.get(market)
        if cached and now - cached[0] < SUMMARY_TTL_SECONDS:
            return cached[1]

    venue_filter = StockInstrument.venue.in_(US_VENUES) if market == "us" else StockInstrument.venue.notin_(US_VENUES)
    total = db.query(StockInstrument).filter(StockInstrument.status == "active", venue_filter).count()
    collected_ids = get_collected_ids(market)
    storage = store.get_storage()
    watermark = storage["watermarks"][0] if storage["watermarks"] else {}
    summary = {
        "market": market,
        "total": total,
        "collected": len(collected_ids),
        "missing": max(total - len(collected_ids), 0),
        "rows": watermark.get("total_rows", 0),
        "bytes": storage["total_bytes"],
        "first_date": watermark.get("earliest_date"),
        "last_date": watermark.get("latest_date"),
    }
    with _cache_lock:
        _summary_cache[market] = (time.monotonic(), summary)
    return summary


def clear_summary_cache() -> None:
    """清缓存：采集任务结束后调用，让前端立刻看到新采集结果（测试也用它隔离）。"""
    with _cache_lock:
        _summary_cache.clear()
