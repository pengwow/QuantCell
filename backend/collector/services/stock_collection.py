"""股票采集适配器：把 A 股日线下载包成统一任务（task_manager + 后台执行）。

统一入口 `POST /data/download` 在 `asset_class=stock` 时走这里：

- `create_stock_collection_task` 建任务（params 带 asset_class=stock / market=cn_a），
  返回 task_id，进度沿用现有 WS + 轮询；
- `run_stock_daily_collection` 逐标的调用 `market.cn_a.service.download_cn_a_daily`
  （AKShare 腾讯源、raw 不复权、幂等入库），单个标的失败只记 failed，不中断整批。

边界：股票目前只有日线（interval=1d）与 raw 复权口径；分钟线 / 复权因子 / 公司行动
未接，请求这些组合直接 400，不落一个「成功但没数据」的任务。
"""

from __future__ import annotations

from typing import Any

from collector.utils.task_manager import task_manager
from market.cn_a.akshare_provider import CnAKlineFetchError
from market.cn_a.service import download_cn_a_daily

STOCK_DAILY_INTERVAL = "1d"
STOCK_SUPPORTED_KINDS = {"kline"}
STOCK_SUPPORTED_INTERVALS = {STOCK_DAILY_INTERVAL}


class StockAdapterNotReady(ValueError):
    """请求了股票适配器还没接的能力（data_type / interval 组合）。"""


def validate_stock_request(*, data_type: str, intervals: list[str]) -> str:
    """校验股票请求能力，返回规范化 interval。"""
    if data_type not in STOCK_SUPPORTED_KINDS:
        raise StockAdapterNotReady(f"股票暂只支持 data_type=kline，收到 {data_type}")
    normalized = intervals or [STOCK_DAILY_INTERVAL]
    unsupported = [iv for iv in normalized if iv not in STOCK_SUPPORTED_INTERVALS]
    if unsupported:
        raise StockAdapterNotReady(
            f"股票暂只支持日线 interval=1d，收到 {', '.join(unsupported)}"
        )
    return STOCK_DAILY_INTERVAL


def create_stock_collection_task(*, symbols: list[str], start: str | None, end: str | None) -> str:
    """建股票采集任务（params 带 asset_class / market / 能力口径）。"""
    return task_manager.create_task(
        task_type="download_stock",
        symbols=symbols,
        data_type="kline",
        interval=[STOCK_DAILY_INTERVAL],
        start=start,
        end=end,
        asset_class="stock",
        market="cn_a",
        exchange="cn_a",
        adjust="raw",
    )


def run_stock_daily_collection(
    task_id: str,
    symbols: list[str],
    start: str | None,
    end: str | None,
) -> dict[str, Any]:
    """逐标的下载 A 股日线，边下边推进任务进度。"""
    from collector.db.database import SessionLocal

    total = len(symbols)
    done = 0
    failed = 0
    rows_added = 0
    rows_fetched = 0
    errors: list[str] = []

    task_manager.start_task(task_id)
    for index, instrument_id in enumerate(symbols, start=1):
        try:
            with SessionLocal() as db:
                result = download_cn_a_daily(db, instrument_id, start or "", end or "")
            rows_added += int(result.get("rows_added") or 0)
            rows_fetched += int(result.get("rows_fetched") or 0)
            done += 1
            status = f"{instrument_id}: +{result.get('rows_added')} 行"
        except (ValueError, CnAKlineFetchError, OSError) as exc:
            failed += 1
            errors.append(f"{instrument_id}: {exc}")
            status = f"{instrument_id}: 失败（{exc}）"
        except Exception as exc:  # 兜底：写盘/编码等意外也要收口为失败，不能把任务卡在 running
            failed += 1
            errors.append(f"{instrument_id}: {exc}")
            status = f"{instrument_id}: 失败（{exc}）"
        task_manager.update_progress(
            task_id,
            current=instrument_id,
            completed=done + failed,
            total=total,
            failed=failed,
            status=status,
            interval=STOCK_DAILY_INTERVAL,
        )
        # 显式进度按标的数推进；最后一个标的后由 complete/fail 收口
        _ = index

    summary = {
        "symbols": len(symbols),
        "succeeded": done,
        "failed": failed,
        "rows_added": rows_added,
        "rows_fetched": rows_fetched,
        "errors": errors,
    }
    if failed and not done:
        task_manager.fail_task(task_id, "全部标的失败：" + "；".join(errors[:3]))
    else:
        task_manager.complete_task(task_id)
    return summary
