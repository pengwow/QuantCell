"""CFFEX 股指期货日线采集适配器：把官方日线下载包成统一任务（task_manager + 后台执行）。

统一入口 `POST /data/download` 在 `asset_class=futures` 时走这里：

- `create_futures_collection_task` 建任务（params 带 asset_class=futures / venue=CFFEX /
  market=cffex_if），返回 task_id，进度沿用现有 WS + 轮询；
- `run_futures_daily_collection` 按「天 × 全市场」抓取：每个交易日只请求一次
  `futures_hist_daily_cffex`，再把当天全市场 frame 分发给请求的每个合约，
  避免 N 合约 × M 交易日重复拉全市场；单合约失败（生命周期/解析/无数据/写盘）
  只记 failed，不中断整批。

能力边界：期货目前只有 CFFEX 官方日线（interval=1d）+ raw 结算价口径，
分钟线 / 复权 / 连续合约未接，请求这些组合直接 400，不落一个「成功但没数据」的任务。
"""

from __future__ import annotations

from typing import Any

from collector.db.database import SessionLocal
from collector.utils.task_manager import task_manager
from market.cffex_if import provider
from market.cffex_if.service import _calendar_days, persist_cffex_bars
from market.cffex_if.share import cffex_if_spec

FUTURES_DAILY_INTERVAL = "1d"
FUTURES_SUPPORTED_KINDS = {"kline"}
FUTURES_SUPPORTED_INTERVALS = {FUTURES_DAILY_INTERVAL}
FUTURES_VENUE = "CFFEX"
FUTURES_MARKET = "cffex_if"


class FuturesAdapterNotReady(ValueError):
    """请求了期货适配器还没接的能力（data_type / interval 组合）。"""


def validate_futures_request(*, data_type: str, intervals: list[str]) -> str:
    """校验期货请求能力，返回规范化 interval。"""
    if data_type not in FUTURES_SUPPORTED_KINDS:
        raise FuturesAdapterNotReady(f"期货暂只支持 data_type=kline，收到 {data_type}")
    normalized = intervals or [FUTURES_DAILY_INTERVAL]
    unsupported = [iv for iv in normalized if iv not in FUTURES_SUPPORTED_INTERVALS]
    if unsupported:
        raise FuturesAdapterNotReady(f"期货暂只支持日线 interval=1d，收到 {', '.join(unsupported)}")
    return FUTURES_DAILY_INTERVAL


def create_futures_collection_task(*, symbols: list[str], start: str | None, end: str | None) -> str:
    """建期货采集任务（params 带 asset_class / venue / market / 能力口径）。"""
    return task_manager.create_task(
        task_type="download_futures",
        symbols=symbols,
        data_type="kline",
        interval=[FUTURES_DAILY_INTERVAL],
        start=start,
        end=end,
        asset_class="futures",
        venue=FUTURES_VENUE,
        market=FUTURES_MARKET,
        adjust="raw",
    )


def _contract_spec(instrument_id: str, start: str, end: str):
    """逐合约确认官方生命周期；返回带 listed/expiry 的规格。"""
    initial = cffex_if_spec(instrument_id)
    listed, expiry = provider.fetch_contract_dates(initial.raw_symbol, start)
    if end > expiry:
        raise provider.CffexDataError(
            f"{instrument_id} 请求结束日 {end} 晚于官方最后交易日 {expiry}；下载区间不能包含到期后的不存在行情"
        )
    if start < listed:
        raise provider.CffexDataError(f"{instrument_id} 请求开始日 {start} 早于官方上市日 {listed}")
    return cffex_if_spec(instrument_id, listed_at=listed, last_trade_date=expiry)


def run_futures_daily_collection(
    task_id: str,
    symbols: list[str],
    start: str | None,
    end: str | None,
) -> dict[str, Any]:
    """按天抓全市场后逐合约分发落盘，边下边推进任务进度。"""
    try:
        start, end = provider.validate_natural_days(start or "", end or "")
    except provider.CffexDataError as exc:
        # 任务已创建：非法区间必须收口为 failed，不能把前端轮询卡在 pending
        task_manager.fail_task(task_id, f"采集区间非法: {exc}")
        raise
    total = len(symbols)
    done = failed = rows_added = rows_fetched = 0
    errors: list[str] = []
    missing_days: dict[str, list[str]] = {}
    specs = {}

    task_manager.start_task(task_id)

    def _progress(instrument_id: str, status: str) -> None:
        task_manager.update_progress(
            task_id,
            current=instrument_id,
            completed=done + failed,
            total=total,
            failed=failed,
            status=status,
            interval=FUTURES_DAILY_INTERVAL,
        )

    # 1) 生命周期校验：单个合约失败只记失败，其他合约照常采集
    for instrument_id in symbols:
        try:
            specs[instrument_id] = _contract_spec(instrument_id, start, end)
            missing_days[instrument_id] = []
        except Exception as exc:
            failed += 1
            errors.append(f"{instrument_id}: {exc}")
            _progress(instrument_id, f"{instrument_id}: 失败（{exc}）")

    # 2) 天 × 全市场：每个交易日只抓一次官方全市场 frame，再分发给每个合约
    bars: dict[str, list] = {instrument_id: [] for instrument_id in specs}
    contract_errors: dict[str, str] = {}
    day_errors: list[str] = []
    for day in _calendar_days(start, end):
        try:
            frame = provider.fetch_daily_market_frame(day)
        except provider.CffexDataError as exc:
            # 单日上游失败影响当天全部合约，记缺失后继续后面的交易日
            day_errors.append(f"{day}: {exc}")
            for instrument_id in specs:
                missing_days[instrument_id].append(day)
            continue
        if frame is None:
            for instrument_id in specs:
                missing_days[instrument_id].append(day)
            continue
        for instrument_id, spec in specs.items():
            if instrument_id in contract_errors:
                continue
            try:
                bar = provider.normalize_daily_frame(frame, spec.raw_symbol, day)
            except provider.CffexDataError as exc:
                # 单合约单日解析失败：整段不落盘（避免半套数据），其他合约继续
                contract_errors[instrument_id] = f"{day}: {exc}"
                continue
            if bar is None:
                missing_days[instrument_id].append(day)
            else:
                bars[instrument_id].append(bar)

    # 3) 逐合约落盘 + dataset 绑定；单合约失败不中断整批
    for instrument_id, spec in specs.items():
        if instrument_id in contract_errors:
            failed += 1
            errors.append(f"{instrument_id}: {contract_errors[instrument_id]}")
            _progress(instrument_id, f"{instrument_id}: 失败（{contract_errors[instrument_id]}）")
            continue
        if not bars[instrument_id]:
            failed += 1
            message = f"{start}~{end} 未取得任何官方日线（工作日空响应: {missing_days[instrument_id]}）"
            errors.append(f"{instrument_id}: {message}")
            _progress(instrument_id, f"{instrument_id}: 失败（{message}）")
            continue
        try:
            with SessionLocal() as db:
                result = persist_cffex_bars(db, spec, bars[instrument_id])
                # persist 只 flush：dataset 登记必须显式提交，否则会话关闭即回滚
                db.commit()
            rows_added += int(result.get("rows_added") or 0)
            rows_fetched += int(result.get("rows_fetched") or 0)
            done += 1
            status = f"{instrument_id}: +{result.get('rows_added')} 行"
        except Exception as exc:  # 单合约写盘/绑定失败不中断整批
            failed += 1
            errors.append(f"{instrument_id}: {exc}")
            status = f"{instrument_id}: 失败（{exc}）"
        _progress(instrument_id, status)

    summary = {
        "symbols": total,
        "succeeded": done,
        "failed": failed,
        "rows_added": rows_added,
        "rows_fetched": rows_fetched,
        "errors": errors,
        "missing_days": missing_days,
        "day_errors": day_errors,
    }
    if failed and not done:
        task_manager.fail_task(task_id, "全部合约失败：" + "；".join(errors[:3]))
    else:
        task_manager.complete_task(task_id)
    return summary
