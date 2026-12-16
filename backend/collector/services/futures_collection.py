"""期货日线采集适配器：CFFEX 股指 + 六所商品期货统一任务。

统一入口 `POST /data/download` 在 `asset_class=futures` 时走这里：

- CFFEX：按「天 × 全市场」抓 ``futures_hist_daily_cffex`` 后逐合约分发（保持原行为）；
- 商品期货（SHFE/CZCE/INE/GFEX）：每个交易所一次官方 ``futures_daily``，再逐合约过滤；
- DCE：官方 412，逐合约走新浪 ``futures_zh_daily_sina``，只写 ``source=sina``。

单合约失败（生命周期/解析/无数据/写盘）只记 failed，不中断整批。
能力边界仍是 interval=1d + raw 结算价口径；分钟线/复权/连续合约请求直接 400，
不落一个「成功但没数据」的任务。
"""

from __future__ import annotations

from typing import Any

from collector.db.database import SessionLocal
from collector.utils.task_manager import task_manager
from instrument_ids import InstrumentId
from market.cffex_if import provider
from market.cffex_if.service import _calendar_days, persist_cffex_bars
from market.cffex_if.share import cffex_if_spec
from market.cn_futures import main_series
from market.cn_futures import service as cn_service
from market.cn_futures.share import CnFuturesIdentityError, contract_from_directory, spec_from_directory

FUTURES_DAILY_INTERVAL = "1d"
FUTURES_SUPPORTED_KINDS = {"kline"}
FUTURES_SUPPORTED_INTERVALS = {FUTURES_DAILY_INTERVAL}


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


def create_futures_collection_task(
    *, symbols: list[str], start: str | None, end: str | None, venue: str | None = None
) -> str:
    """建期货采集任务；venue 缺省按首个标的推导，跨所任务记 None。"""
    venues = {InstrumentId(value).venue for value in symbols if str(value).strip()}
    resolved_venue = venue or (venues.pop() if len(venues) == 1 else None)
    market = "cffex_if" if resolved_venue == "CFFEX" else "cn_futures"
    return task_manager.create_task(
        task_type="download_futures",
        symbols=symbols,
        data_type="kline",
        interval=[FUTURES_DAILY_INTERVAL],
        start=start,
        end=end,
        asset_class="futures",
        venue=resolved_venue,
        market=market,
        adjust="raw",
    )


def _contract_spec(instrument_id: str, start: str, end: str, *, db=None):
    """逐合约确认官方生命周期；官方参数不可用时退回目录已确认的生命周期。

    CFFEX 官方交易参数偶发不可用（页面改版/代理返回非 XML）。若目录里已有该合约
    的上市日与最后交易日（同步按交割月第三个周五兜底），沿用目录并标注
    ``expiry_source=rule_fallback``，避免整批采集因上游参数页失败而拒绝；目录
    缺生命周期时仍拒绝，不能凭空猜上市日。
    """
    initial = cffex_if_spec(instrument_id)
    try:
        listed, expiry = provider.fetch_contract_dates(initial.raw_symbol, start)
        expiry_source = "official"
    except provider.CffexDataError as exc:
        from collector.db.models import FuturesInstrument

        row = db.get(FuturesInstrument, initial.instrument_id) if db is not None else None
        if row is None or row.listed_at is None or row.expiry is None:
            raise provider.CffexDataError(
                f"{initial.instrument_id} 官方交易参数不可用，且目录缺少上市日/最后交易日，无法确认生命周期: {exc}"
            ) from exc
        listed, expiry = row.listed_at.isoformat(), row.expiry.isoformat()
        expiry_source = "rule_fallback"
    if end > expiry:
        raise provider.CffexDataError(
            f"{instrument_id} 请求结束日 {end} 晚于官方最后交易日 {expiry}；下载区间不能包含到期后的不存在行情"
        )
    if start < listed:
        raise provider.CffexDataError(f"{instrument_id} 请求开始日 {start} 早于官方上市日 {listed}")
    return cffex_if_spec(instrument_id, listed_at=listed, last_trade_date=expiry, expiry_source=expiry_source)


class _Progress:
    """整批任务进度：CFFEX/商品两段共用同一 total。"""

    def __init__(self, total: int):
        self.total = total
        self.done = 0
        self.failed = 0

    def update(self, task_id: str, instrument_id: str, status: str) -> None:
        task_manager.update_progress(
            task_id,
            current=instrument_id,
            completed=self.done + self.failed,
            total=self.total,
            failed=self.failed,
            status=status,
            interval=FUTURES_DAILY_INTERVAL,
        )


def run_futures_daily_collection(
    task_id: str,
    symbols: list[str],
    start: str | None,
    end: str | None,
) -> dict[str, Any]:
    """按交易所分派；CFFEX 与商品期货失败隔离在同一任务里。"""
    try:
        start, end = provider.validate_natural_days(start or "", end or "")
    except provider.CffexDataError as exc:
        # 任务已创建：非法区间必须收口为 failed，不能把前端轮询卡在 pending
        task_manager.fail_task(task_id, f"采集区间非法: {exc}")
        raise
    task_manager.start_task(task_id)

    cffex_symbols = [value for value in symbols if InstrumentId(value).venue == "CFFEX"]
    commodity_symbols = [value for value in symbols if InstrumentId(value).venue != "CFFEX"]
    progress = _Progress(len(symbols))
    summary = {
        "symbols": len(symbols),
        "succeeded": 0,
        "failed": 0,
        "rows_added": 0,
        "rows_fetched": 0,
        "dropped_rows": 0,
        "errors": [],
        "warnings": [],
        "missing_days": {},
        "day_errors": [],
    }
    if cffex_symbols:
        summary = _merge(summary, _run_cffex(task_id, cffex_symbols, start, end, progress))
    if commodity_symbols:
        summary = _merge(summary, _run_commodity(task_id, commodity_symbols, start, end, progress))

    if summary["failed"] and not summary["succeeded"]:
        task_manager.fail_task(task_id, "全部合约失败：" + "；".join(summary["errors"][:3]))
    else:
        task_manager.complete_task(task_id)
    return summary


def _merge(base: dict, part: dict) -> dict:
    for key in ("succeeded", "failed", "rows_added", "rows_fetched", "dropped_rows"):
        base[key] += part.get(key, 0)
    base["errors"].extend(part.get("errors", []))
    base["warnings"].extend(part.get("warnings", []))
    base["missing_days"].update(part.get("missing_days", {}))
    base["day_errors"].extend(part.get("day_errors", []))
    return base


def _run_cffex(task_id, symbols, start, end, progress: _Progress) -> dict[str, Any]:
    """原 CFFEX 路径：生命周期校验 → 天×全市场 → 逐合约落盘。"""
    errors: list[str] = []
    missing_days: dict[str, list[str]] = {}
    specs = {}
    done = failed = 0

    # 1) 生命周期校验：单个合约失败只记失败，其他合约照常采集
    # 目录回退需要读 futures_instruments；会话只覆盖校验阶段，不跨网络请求持有。
    with SessionLocal() as db:
        for instrument_id in symbols:
            try:
                specs[instrument_id] = _contract_spec(instrument_id, start, end, db=db)
                missing_days[instrument_id] = []
            except Exception as exc:
                failed += 1
                progress.failed += 1
                errors.append(f"{instrument_id}: {exc}")
                progress.update(task_id, instrument_id, f"{instrument_id}: 失败（{exc}）")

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
    rows_added = rows_fetched = 0
    for instrument_id, spec in specs.items():
        if instrument_id in contract_errors:
            failed += 1
            progress.failed += 1
            errors.append(f"{instrument_id}: {contract_errors[instrument_id]}")
            progress.update(task_id, instrument_id, f"{instrument_id}: 失败（{contract_errors[instrument_id]}）")
            continue
        if not bars[instrument_id]:
            failed += 1
            progress.failed += 1
            message = f"{start}~{end} 未取得任何官方日线（工作日空响应: {missing_days[instrument_id]}）"
            errors.append(f"{instrument_id}: {message}")
            progress.update(task_id, instrument_id, f"{instrument_id}: 失败（{message}）")
            continue
        try:
            with SessionLocal() as db:
                result = persist_cffex_bars(db, spec, bars[instrument_id])
                # persist 只 flush：dataset 登记必须显式提交，否则会话关闭即回滚
                db.commit()
            rows_added += int(result.get("rows_added") or 0)
            rows_fetched += int(result.get("rows_fetched") or 0)
            done += 1
            progress.done += 1
            status = f"{instrument_id}: +{result.get('rows_added')} 行"
        except Exception as exc:  # 单合约写盘/绑定失败不中断整批
            failed += 1
            progress.failed += 1
            errors.append(f"{instrument_id}: {exc}")
            status = f"{instrument_id}: 失败（{exc}）"
        progress.update(task_id, instrument_id, status)

    return {
        "succeeded": done,
        "failed": failed,
        "rows_added": rows_added,
        "rows_fetched": rows_fetched,
        "errors": errors,
        "missing_days": missing_days,
        "day_errors": day_errors,
    }


def _run_commodity(task_id, symbols, start, end, progress: _Progress) -> dict[str, Any]:
    """六所商品期货：目录生命周期校验 → 按所批量抓取 → 逐合约落盘 → 重建主力。"""
    errors: list[str] = []
    warnings: list[str] = []
    specs: dict[str, Any] = {}
    dropped_rows = 0
    missing_days: dict[str, list[str]] = {value: [] for value in symbols}
    done = failed = 0

    with SessionLocal() as db:
        for instrument_id in symbols:
            try:
                if contract_from_directory(db, instrument_id) is None:
                    raise CnFuturesIdentityError(f"{instrument_id} 不在 futures_instruments 目录，先同步标的")
                spec = spec_from_directory(db, instrument_id)
                cn_service._validate_window(spec, start, end)
                specs[instrument_id] = spec
            except Exception as exc:
                failed += 1
                progress.failed += 1
                errors.append(f"{instrument_id}: {exc}")
                progress.update(task_id, instrument_id, f"{instrument_id}: 失败（{exc}）")

    frames, sources, fetch_errors = cn_service.fetch_symbol_frames(list(specs), start, end)
    rows_added = rows_fetched = 0
    succeeded_products: set[tuple[str, str]] = set()
    for instrument_id, spec in specs.items():
        if instrument_id in fetch_errors:
            failed += 1
            progress.failed += 1
            errors.append(f"{instrument_id}: {fetch_errors[instrument_id]}")
            progress.update(task_id, instrument_id, f"{instrument_id}: 失败（{fetch_errors[instrument_id]}）")
            continue
        frame = frames.get(instrument_id)
        contract_dropped = int((frame.attrs.get("dropped_rows") if frame is not None else 0) or 0)
        dropped_rows += contract_dropped
        if contract_dropped:
            dropped_detail = (frame.attrs.get("dropped") or [])[:5]
            warnings.append(
                f"{instrument_id}: 丢弃 {contract_dropped} 行无效日线（"
                + "；".join(f"{item['date']} {item['reason']}" for item in dropped_detail)
                + "）"
            )
        if frame is None or frame.empty:
            failed += 1
            progress.failed += 1
            message = f"{start}~{end} 未取得任何日线"
            if contract_dropped:
                message += f"（上游 {contract_dropped} 行全部无效）"
            errors.append(f"{instrument_id}: {message}")
            progress.update(task_id, instrument_id, f"{instrument_id}: 失败（{message}）")
            continue
        try:
            with SessionLocal() as db:
                persisted = cn_service.persist_bars(db, spec, frame, source=sources[instrument_id])
                db.commit()
            rows_added += int(persisted.get("rows_added") or 0)
            rows_fetched += int(persisted.get("rows_fetched") or 0)
            succeeded_products.add((spec.venue, str(spec.extra.get("underlying") or "").lower()))
            done += 1
            progress.done += 1
            status = f"{instrument_id}: +{persisted.get('rows_added')} 行"
            if contract_dropped:
                status += f"（丢弃 {contract_dropped} 行）"
        except Exception as exc:  # 单合约写盘/绑定失败不中断整批
            failed += 1
            progress.failed += 1
            errors.append(f"{instrument_id}: {exc}")
            status = f"{instrument_id}: 失败（{exc}）"
        progress.update(task_id, instrument_id, status)

    # 主力连续是派生物：逐品种重建，失败不影响采集结果
    for venue, product in sorted(succeeded_products):
        if not product:
            continue
        try:
            with SessionLocal() as db:
                main_series.build_main_series(db, venue, product)
        except Exception as exc:
            errors.append(f"main:{venue}/{product}: {exc}")

    return {
        "succeeded": done,
        "failed": failed,
        "rows_added": rows_added,
        "rows_fetched": rows_fetched,
        "dropped_rows": dropped_rows,
        "errors": errors,
        "warnings": warnings,
        "missing_days": missing_days,
        "day_errors": [],
    }
