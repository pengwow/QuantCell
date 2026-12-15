"""美股采集适配器：把美股日线下载包成统一任务（task_manager + 后台执行）。

口径：新浪 `stock_us_hist_sina` qfq 前复权、日线、**全历史覆盖写**。
qfq 每次返回全历史并现场重算复权因子，只写最近窗口会让同一个 parquet 里
新旧复权基准混杂，回测无法自洽 —— 所以本适配器只允许 full 语义：
请求带 start/end 或 mode=inc 一律拒绝，不给「看起来像增量」的假入口。

统一入口 `POST /data/download` 在资产为美股（XNYS/XNAS）时分派到这里；
单只失败只记 failed，不中断整批；运行中可被 /data/tasks/{id}/cancel 协作式取消。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from collector.db.database import SessionLocal
from collector.services.stock_coverage_service import clear_summary_cache
from collector.services.us_sync import apply_akshare_proxy
from collector.utils.task_manager import task_manager
from market.us.service import download_us_daily
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

US_DAILY_INTERVAL = "1d"
#: 抓全历史的固定起点：provider 内部会 clamp 到真实上市日
US_HISTORY_START = "1900-01-01"
US_SUPPORTED_KINDS = {"kline"}
US_SUPPORTED_INTERVALS = {US_DAILY_INTERVAL}


class UsAdapterNotReady(ValueError):
    """请求了美股适配器不支持的能力（时间窗 / 增量 / 非日线）。"""


def validate_us_request(*, data_type: str, intervals: list[str], has_window: bool, mode: str) -> str:
    """校验美股请求能力，返回规范化 interval。

    Raises:
        UsAdapterNotReady: 带了时间窗、mode 非 full、或非 kline/1d。
    """
    if data_type not in US_SUPPORTED_KINDS:
        raise UsAdapterNotReady(f"美股暂只支持 data_type=kline，收到 {data_type}")
    normalized = intervals or [US_DAILY_INTERVAL]
    unsupported = [iv for iv in normalized if iv not in US_SUPPORTED_INTERVALS]
    if unsupported:
        raise UsAdapterNotReady(f"美股暂只支持日线 interval=1d，收到 {', '.join(unsupported)}")
    if has_window:
        # qfq 每次全历史重算，写局部窗口会让同一文件里复权基准混杂
        raise UsAdapterNotReady("美股采集为全历史覆盖（qfq 每次重算复权因子），不接受 start/end")
    if mode != "full":
        raise UsAdapterNotReady(f"美股采集只支持 mode=full（全历史覆盖），收到 {mode!r}")
    return US_DAILY_INTERVAL


def create_us_collection_task(*, symbols: list[str], venue: str) -> str:
    """建美股采集任务（params 带 asset_class / market / venue / 复权口径）。"""
    return task_manager.create_task(
        task_type="download_us",
        symbols=symbols,
        data_type="kline",
        interval=[US_DAILY_INTERVAL],
        mode="full",
        scope="symbols",
        asset_class="stock",
        market="us",
        venue=venue,
        adjust="qfq",
    )


def run_us_daily_collection(task_id: str, symbols: list[str]) -> dict[str, Any]:
    """逐标的抓全历史 qfq 日线覆盖写，边下边推进任务进度。"""
    total = len(symbols)
    done = 0
    failed = 0
    rows_added = 0
    rows_fetched = 0
    errors: list[str] = []
    today = date.today().isoformat()

    # 采集前统一代理设置：本机环境残留失效代理时新浪请求直接 ProxyError
    apply_akshare_proxy()
    task_manager.start_task(task_id)

    def _summary() -> dict[str, Any]:
        return {
            "symbols": total,
            "succeeded": done,
            "failed": failed,
            "rows_added": rows_added,
            "rows_fetched": rows_fetched,
            "errors": errors,
        }

    for instrument_id in symbols:
        if task_manager.is_cancelled(task_id):
            # 协作式停止：已采数据保留，任务以失败收口并写明进度
            task_manager.fail_task(task_id, f"用户取消：已完成 {done + failed}/{total} 只，已采数据保留")
            clear_summary_cache()  # 让覆盖率汇总立刻反映已写入的文件
            return _summary()
        try:
            with SessionLocal() as db:
                result = download_us_daily(db, instrument_id, US_HISTORY_START, today)
                # download_us_daily 只 flush：dataset 登记必须显式提交，否则会话关闭即回滚
                db.commit()
            rows_added += int(result.get("rows_added") or 0)
            rows_fetched += int(result.get("rows_fetched") or 0)
            done += 1
            status = f"{instrument_id}: +{result.get('rows_added')} 行"
        except Exception as exc:  # 单只失败不中断整批；上游空数据/网络/写盘都收口为失败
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
            interval=US_DAILY_INTERVAL,
        )

    summary = _summary()
    if failed and not done:
        task_manager.fail_task(task_id, "全部标的失败：" + "；".join(errors[:3]))
    else:
        task_manager.complete_task(task_id)
    clear_summary_cache()
    return summary
