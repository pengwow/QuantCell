"""
回测服务模块（FastAPI层）

提供回测任务的HTTP API服务层。
本模块只负责：
- 任务管理（创建/更新/查询/删除）
- 结果持久化（保存到文件系统）
- 进度跟踪集成
- API响应构建

所有业务逻辑已迁移到独立的服务模块：
- backtest/engine_service.py - 引擎执行逻辑
- backtest/data_provider.py - 数据加载逻辑
- backtest/strategy_loader_service.py - 策略加载逻辑
- backtest/result_formatter_service.py - 结果格式化逻辑
"""

import json
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from backtest import stop_control
from backtest.progress_tracker import get_progress_tracker
from backtest.result_analysis import ResultAnalyzer
from instrument_ids import InstrumentId, to_raw_symbol
from utils.atomic_io import atomic_write_json
from utils.paths import get_persistent_dir
from vocab import normalize_side

# 同一 task 的「读 JSON → 改字段 → 写回」必须串行，否则停止/完成/摘要更新会互相覆盖。
# 模块级共享，保证多个 BacktestService 实例也用同一把锁。
_task_locks: dict[str, threading.RLock] = {}
_task_locks_guard = threading.Lock()


@contextmanager
def _task_file_lock(task_file: Path) -> Iterator[None]:
    key = str(task_file.resolve())
    with _task_locks_guard:
        lock = _task_locks.setdefault(key, threading.RLock())
    with lock:
        yield


class BacktestService:
    """
    回测服务（FastAPI薄封装）

    只做参数转换、错误处理和结果持久化，
    不包含任何回测业务逻辑。

    使用示例：
        service = BacktestService()
        task_id = service.create_task(...)
        result = service.run_backtest(task_id)
        results_list = service.get_result_list(limit=10)
    """

    def __init__(self):
        """初始化回测服务"""
        # 桌面打包下 __file__ 落 _MEIPASS（重启即丢、且不可写），持久化目录必须走
        # QUANTCELL_DATA_DIR 重定向；子路径保留 data/ 前缀，与开发态 backend/data 分层一致
        self.results_dir = get_persistent_dir(
            "data/backtest_results", Path(__file__).resolve().parent.parent / "data" / "backtest_results"
        )
        self.results_dir.mkdir(parents=True, exist_ok=True)

        from utils.logger import LogType, get_logger

        self.logger = get_logger(self.__class__.__name__, LogType.APPLICATION)
        # 列表「类型」列用的策略元数据服务（惰性创建，见 get_result_list）
        self._kind_service: Any = None

    def create_task(
        self,
        strategy_name: str,
        strategy_params: dict[str, Any],
        instrument_ids: list[str],
        timeframes: list[str],
        engine_type: str,
        config: dict | None = None,
        task_id: Any = None,
    ) -> Any:
        """
        创建回测任务

        Args:
            strategy_name: 策略名称
            strategy_params: 策略参数
            instrument_ids: 统一标的 ID 列表
            timeframes: 时间周期列表
            engine_type: 引擎类型 (default/event)
            config: 回测配置
            task_id: 可选的任务ID（如果提供则使用，否则自动生成）

        Returns:
            任务ID（与传入的 task_id 相同类型，或生成的整数）
        """
        if task_id is None:
            task_id = int(datetime.now().timestamp() * 1000)

        task_data = {
            "id": task_id,
            "strategy_name": strategy_name,
            "strategy_params": strategy_params,
            "instrument_ids": [str(InstrumentId(value)) for value in instrument_ids],
            "timeframes": timeframes,
            "engine_type": engine_type,
            "config": config or {},
            "status": "pending",
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
        }

        # 保存任务信息
        task_file = self._get_task_file(task_id)
        with _task_file_lock(task_file):
            atomic_write_json(task_file, task_data)

        self.logger.info(f"创建回测任务: {task_id}")

        return task_id

    def _ensure_kline_data(self, task_id: Any, task: dict, progress_tracker=None) -> None:
        """kline 回测启动前自动补齐缺失数据（恢复 d3d0e575 重构移除的旧行为）。

        只处理 data_type=kline 且带明确 start_time/end_time 的任务；全量历史请求
        跳过（全量下载不现实）。下载失败/仍不完整不在这里终止，交由引擎既有的
        「无数据品种剔除、全无数据报错」口径收尾，失败语义保持单一。
        """
        config = task.get("config", {}) or {}
        if config.get("data_type", "kline") != "kline":
            return
        if config.get("asset_class") == "stock" or (
            config.get("asset_class") == "futures" and config.get("venue") == "CFFEX"
        ):
            # A 股/CFFEX IF 只允许各自 market adapter 的完整 ID 与专用数据源下载；
            # 不能把 600000/IF2512 当 Binance raw symbol。是否缺数据由 engine
            # 的注册规格、dataset 覆盖和交易日历门禁判定。
            return
        start_raw, end_raw = config.get("start_time"), config.get("end_time")
        if not start_raw or not end_raw:
            return

        def _parse(value) -> datetime:
            # checker/下载器沿用 naive 口径（与 download_missing_data 接口一致）
            return datetime.fromisoformat(str(value)).replace(tzinfo=None)

        try:
            start_time, end_time = _parse(start_raw), _parse(end_raw)
        except ValueError:
            self.logger.warning(f"回测时间范围解析失败，跳过自动下载: {start_raw} ~ {end_raw}")
            return

        from backtest.data_downloader import BacktestDataDownloader, DownloadProgress

        crypto_type = "future" if config.get("instrument_class") == "swap" else "spot"

        # 自动下载走交易所/采集边界，只传 raw symbol；完整 ID 不进入 CCXT/文件名。
        download_pairs = [
            (to_raw_symbol(instrument_id), interval)
            for instrument_id in task.get("instrument_ids", [])
            for interval in task.get("timeframes") or ["1h"]
        ]
        total_downloads = len(download_pairs)
        # 进度游标：回调要把「当前品种段内 0→100」折进全局区间
        # [idx/N, (idx+1)/N]。若直接透传 p.progress，下一个品种开跑时会把
        # 数据准备进度条打回 0%，总体进度随之回退到历史值。
        download_cursor = {"idx": 0}

        def _on_download(p: DownloadProgress) -> None:
            if not progress_tracker:
                return
            idx = download_cursor["idx"]
            download_pct = (idx + p.progress / 100) / total_downloads * 100 if total_downloads else p.progress
            progress_tracker.update_progress(
                task_id=str(task_id),
                stage="data_prep",
                data={
                    "progress": round(download_pct, 2),
                    "status": "running",
                    "message": f"检测到数据缺失，正在自动下载: {p.symbol} {p.interval}",
                },
            )

        for idx in range(total_downloads):
            symbol, interval = download_pairs[idx]
            download_cursor["idx"] = idx
            try:
                # 每品种新实例：ensure_data_complete 的回调是累积注册，
                # 复用会让后续品种的进度被重复上报
                downloader = BacktestDataDownloader()
                success, result = downloader.ensure_data_complete(
                    symbol=symbol,
                    interval=interval,
                    start_time=start_time,
                    end_time=end_time,
                    crypto_type=crypto_type,
                    progress_callback=_on_download,
                )
                if not success:
                    self.logger.warning(
                        f"[{symbol}] 自动下载后数据仍不完整（覆盖率 {result.coverage_percent:.2f}%），按现有数据继续"
                    )
            except Exception as e:
                self.logger.warning(f"[{symbol}] 自动下载异常，按现有数据继续回测: {e}")

    def run_backtest(self, task_id: Any, progress_tracker=None) -> dict[str, Any]:
        """
        执行回测任务

        Args:
            task_id: 任务ID
            progress_tracker: 进度跟踪器（可选）

        Returns:
            dict: 回测结果

        Raises:
            ValueError: 当任务不存在或配置无效时
        """
        # 加载任务配置。新请求/新任务只接受 instrument_ids；仅磁盘上的历史任务
        # 在此版本化迁移边界解析 venue，不用 **kwargs 或 schema 旧别名接收新请求。
        task = self._load_task(task_id)
        if not task:
            msg = f"任务不存在: {task_id}"
            raise ValueError(msg)
        # 即使已有 instrument_ids 也要幂等校验 venue/mode/两份 config；
        # 不能只在缺 IDs 时检查，否则手工编辑过的任务可绕过类别约束。
        from instrument_migration import migrate_backtest_task_file

        task, _ = migrate_backtest_task_file(
            task,
            location=f"backtest_task[{task_id}]",
            default_venue=None,
            overrides=None,
        )
        if not task.get("instrument_ids"):
            raise ValueError(
                f"历史任务 {task_id} 无法确定 instrument_ids；请通过 Task4 迁移器显式指定 venue/映射后重试"
            )

        # 协作式取消令牌：stop 端点经注册表把停止指令投递到本执行线程（品种边界生效）
        stop_event = stop_control.register(task_id)

        try:
            # 更新状态为运行中
            self._update_task_status(task_id, "running")

            if progress_tracker:
                # 数据准备阶段（30% 权重）：先完整性检查/自动下载，完成后才置 100%
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="data_prep",
                    data={"progress": 0.0, "status": "running", "message": "正在检查数据完整性..."},
                )
                # 更新执行阶段进度（60% 权重）
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="execution",
                    data={
                        "progress": 0.0,
                        "status": "running",
                        "current_instrument_id": task["instrument_ids"][0] if task.get("instrument_ids") else "",
                        "total_instruments": len(task.get("instrument_ids", [])),
                        "completed_instruments": 0,
                        "message": "开始执行回测...",
                    },
                )

            # kline 数据缺失自动补齐（恢复 d3d0e575 重构移除的旧行为）
            self._ensure_kline_data(task_id, task, progress_tracker)

            if progress_tracker:
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="data_prep",
                    data={"progress": 100.0, "status": "completed", "message": "数据准备完成"},
                )

            # 调用事件驱动引擎服务执行回测
            from backtest.data_provider import BacktestDataProvider
            from backtest.engine_service import EventDrivenBacktestService

            data_provider = BacktestDataProvider()
            engine_config = task.get("config", {})

            service = EventDrivenBacktestService(data_provider)

            # 引擎每开始一个品种回调一次（已完成品种数, 品种总数, 当前品种）。
            # 除写入 tracker 外还要更新游标，供 _on_bar_progress 把当前品种的
            # bar 段内进度折叠到 [done, done+1)/品种总数 的全局执行进度区间，
            # 避免下一个品种开跑时执行进度从上一品种的 100% 被打回 0%。
            instrument_cursor = {"done": 0, "total": 0, "instrument_id": ""}

            def _on_instrument_progress(done: int, total: int, instrument_id: str) -> None:
                instrument_cursor["done"] = done
                instrument_cursor["total"] = total
                instrument_cursor["instrument_id"] = instrument_id
                if not progress_tracker or total <= 0:
                    return
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="execution",
                    data={
                        "progress": round(done / total * 100, 2),
                        "status": "running",
                        "current_instrument_id": instrument_id,
                        "total_instruments": total,
                        "completed_instruments": done,
                        "message": f"正在回测: {instrument_id}",
                    },
                )

            # axon_quant kernel 在 load_frames 先报 (0, total)，之后每帧回调一次
            # (current, total)。单品种回测：品种总数=1，执行进度 = bar 百分比，
            # 与原口径一致；多品种轮流跑独立内核、各品种 bar 数各自 0→100%，
            # 这里按品种区间累加成全局执行进度，逐 bar 推进且品种切换不回退。
            def _on_bar_progress(current: int, total: int) -> None:
                if not progress_tracker or total <= 0:
                    return
                done_syms = instrument_cursor["done"]
                total_syms = instrument_cursor["total"]
                bar_frac = current / total
                exec_pct = (done_syms + bar_frac) / total_syms * 100 if total_syms > 0 else bar_frac * 100
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="execution",
                    data={
                        "progress": round(exec_pct, 2),
                        "status": "running",
                        "message": f"执行中: {instrument_cursor['instrument_id']} {current}/{total} bars",
                    },
                )

            raw_result = service.run_backtest(
                strategy_name=task["strategy_name"],
                strategy_params=task.get("strategy_params", {}),
                strategy_params_by_instrument=(task.get("config") or {}).get("strategy_params_by_instrument"),
                instrument_ids=task["instrument_ids"],
                timeframes=task["timeframes"],
                engine_config={**engine_config, "log_level": "WARNING"},
                show_progress=False,
                factor_names=engine_config.get("factor_names"),
                on_instrument_progress=_on_instrument_progress if progress_tracker else None,
                on_bar_progress=_on_bar_progress if progress_tracker else None,
                stop_event=stop_event,
                # cascade 决策录制文件按 task_id 命名，详情页决策分析据此关联
                task_id=str(task_id),
            )
            # 成功/失败口径取实际结果：无数据标的在 engine 层被剔除。
            # 外层 successful/failed_currencies 是既有结果字段，值统一为完整 ID。
            skipped = raw_result.get("skipped_instrument_ids") or {}
            result = {
                "status": "completed",
                "message": "回测执行成功",
                "successful_currencies": [s for s in task["instrument_ids"] if s not in skipped],
                "failed_currencies": list(skipped.keys()),
                "skipped_instrument_ids": skipped,
                "results": raw_result,
            }

            if progress_tracker:
                # 更新执行阶段完成（60% 权重）
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="execution",
                    data={
                        "progress": 100.0,
                        "status": "completed",
                        "completed_instruments": len(task.get("instrument_ids", [])),
                        "message": "回测执行完成",
                    },
                )
                # 更新分析阶段进度（10% 权重）
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="analysis",
                    data={
                        "progress": 50.0,
                        "status": "running",
                        "message": "正在保存结果...",
                    },
                )

            # 保存结果
            self._save_result(task_id, result)

            # 更新状态为完成。竞态防护：跑到终点前一刻用户点了 stop，则保持
            # stopped（stop 端点已写入），completed 无条件覆盖会让「已终止」假变「已完成」
            if not stop_event.is_set():
                self._update_task_status(task_id, "completed")
                # 列表页摘要指标随任务落盘：列表接口读任务文件即可，不必逐个打开几十 MB 的结果 JSON
                self._write_metrics_summary(task_id, self._metrics_summary_from_result(result))

            if progress_tracker:
                # 更新分析阶段完成（10% 权重）- 总体 100%
                progress_tracker.update_progress(
                    task_id=str(task_id),
                    stage="analysis",
                    data={
                        "progress": 100.0,
                        "status": "completed",
                        "message": "回测结果已保存",
                    },
                )
                # 标记整个任务为已完成状态，确保前端轮询能够正确停止
                progress_tracker.complete_progress(task_id)

            return result

        except stop_control.BacktestCancelled:
            self.logger.info(f"回测任务 {task_id} 已被用户终止")
            # 收尾兜底：正常链路 stopped 已由 stop 端点写入，这里幂等再写一次，
            # 防御取消信号经其他路径触发时状态无人落盘
            self._update_task_status(task_id, "stopped")
            if progress_tracker:
                progress_tracker.complete_progress(task_id)
            return {
                "status": "stopped",
                "message": "回测已终止",
                "successful_currencies": [],
                "failed_currencies": [],
                "results": {},
            }

        except Exception as e:
            self.logger.error(f"回测执行失败: {e}")
            self._update_task_status(task_id, "failed")
            raise

        finally:
            # 先唤醒可能正在等待终止确认的 stop 端点，再清理令牌注册表，
            # 顺序保证 cancel_and_wait 不会漏掉退出事件
            stop_control.notify_exit(task_id)
            stop_control.pop(task_id)

    def get_result(self, result_id: Any) -> dict | None:
        """
        获取单个回测结果

        Args:
            result_id: 结果ID（即任务ID）

        Returns:
            dict or None: 回测结果
        """
        result_file = self._get_result_file(result_id)

        if not result_file.exists():
            return None

        with open(result_file, encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def extract_instrument_entries(results: Any) -> dict[str, dict[str, Any]]:
        """返回 ``{instrument_id: 条目}``，只识别新结果结构。

        - 单标的：``{"BTCUSDT.BINANCE_1h": {instrument_id, ...}}``
        - 多标的：``results_by_instrument`` 封装。

        历史 ``results_by_symbol`` / 裸 ``symbol`` 条目由 Task4 的版本化迁移读取，
        这里不做静默双字段兼容，避免把 raw symbol 误当完整 ID。
        """
        if not isinstance(results, dict):
            return {}

        by_instrument = results.get("results_by_instrument")
        if isinstance(by_instrument, dict) and by_instrument:
            return {instrument_id: entry for instrument_id, entry in by_instrument.items() if isinstance(entry, dict)}

        entries: dict[str, dict[str, Any]] = {}
        # 顶层 market_metadata 也带 instrument_id，account/portfolio 是组合块；
        # 它们都不是品种回测 entry。若参与遍历，metadata 会按字典顺序覆盖同 ID
        # 的真实结果，导致详情/报告拿到只有数据来源字段的空壳。
        reserved_keys = {
            "account",
            "portfolio",
            "_meta",
            "capital_mode",
            "market_metadata",
            "fee_model",
            "decisions",
            "results_by_instrument",
            "results_by_symbol",
            "skipped_instrument_ids",
            "currency",
        }
        for key, entry in results.items():
            if key in reserved_keys:
                continue
            instrument_id = entry.get("instrument_id") if isinstance(entry, dict) else None
            if isinstance(instrument_id, str) and instrument_id:
                entries[instrument_id] = entry
        return entries

    @staticmethod
    def filter_contract_trades(trades: Any) -> list[dict[str, Any]]:
        """仅保留完整 round-trip 契约记录（timestamp + entry_price 必有）。

        entry_price 排除旧 fill 双写格式，timestamp 排除无 trade_id/symbol 的
        中间版；旧结果文件不迁移，过滤后上层按空成交处理（前端空态提示）。
        """
        if not isinstance(trades, list):
            return []
        return [
            tr
            for tr in trades
            if isinstance(tr, dict) and tr.get("entry_price") is not None and tr.get("timestamp") is not None
        ]

    @staticmethod
    def build_portfolio_view(results: dict[str, Any]) -> dict[str, Any]:
        """组装多品种回测的「全部（组合）」视图。

        引擎对多品种默认是 N 个独立资金池各自回测（共享资金池模式下为单账户），
        组合视图口径：
        - metrics：直接用回测落盘时算好的 portfolio.metrics（总收益率等已按
          独立资金池合计口径二次计算，不能对百分比类指标做简单平均）
        - trades/positions：各品种拼接（round-trip 记录自带 symbol），交易按时间升序
        - equity_curve：独立资金池模式下各品种时间轴不一致（实测长度/起止均不同），
          按时间戳并集对齐后逐时点求和；品种首个真实点之前按初始权益填充（尚未开跑），
          中间缺失时点前向填充。共享资金池模式（capital_mode == "shared"）下各品种
          携带的是同一条单账户曲线，直接取 portfolio.equity_curve（求和会得到 N 倍假值）

        Args:
            results: 结果 JSON 的 results 字段（多品种封装结构）

        Returns:
            dict: {metrics, trades, equity_curve, positions, liquidation_events,
                insurance_fund_loss, price_basis, margin_applied,
                margin_specs_effective, liquidation_count, shortfall_count}
        """
        entries = BacktestService.extract_instrument_entries(results)
        portfolio = results.get("portfolio") if isinstance(results, dict) else None
        # 订单计数口径：
        # - 共享账户：品种条目复制同一份账户计数。优先读 portfolio 块；旧中间版本
        #   portfolio 尚未落计数时回退首个品种条目（账户副本），绝不能对 entries 求和。
        # - 独立资金池：portfolio 有汇总就读汇总，否则按品种条目求和。
        shared_account = isinstance(results, dict) and results.get("capital_mode") == "shared"
        order_count_keys = ("orders_accepted", "orders_rejected", "orders_cancelled")
        first_entry = next(iter(entries.values()), {})

        def portfolio_value(key: str):
            return portfolio.get(key) if isinstance(portfolio, dict) and key in portfolio else None

        # 逐字段回退：旧结果可能只落了部分计数键，不能因一个键缺失就整块弃用 portfolio。
        order_counts: dict[str, int] = {}
        for key in order_count_keys:
            explicit = portfolio_value(key)
            if explicit is not None:
                order_counts[key] = int(explicit or 0)
            elif shared_account:
                # 共享账户的品种条目是同一份账户副本，只取一份，不能求和
                order_counts[key] = int(first_entry.get(key) or 0)
            else:
                order_counts[key] = sum(int(entry.get(key) or 0) for entry in entries.values())

        raw_reasons = portfolio_value("orders_rejected_by_reason")
        if raw_reasons is not None:
            rejection_reasons = {str(reason): int(count or 0) for reason, count in raw_reasons.items()}
        elif shared_account:
            raw_reasons = first_entry.get("orders_rejected_by_reason") or {}
            rejection_reasons = {str(reason): int(count or 0) for reason, count in raw_reasons.items()}
        else:
            rejection_reasons = {}
            for entry in entries.values():
                for reason, count in (entry.get("orders_rejected_by_reason") or {}).items():
                    rejection_reasons[reason] = rejection_reasons.get(reason, 0) + int(count or 0)
        rejection_reasons = dict(sorted(rejection_reasons.items()))
        metrics = portfolio.get("metrics") if isinstance(portfolio, dict) else None
        metrics = metrics if isinstance(metrics, list) else []
        currency = portfolio.get("currency") if isinstance(portfolio, dict) else None
        # IF 各合约是独立资金池，这里只透传按完整 ID 索引的报告，不做账户合并。
        futures = portfolio.get("futures") if isinstance(portfolio, dict) else None

        # 交易/持仓拼接：交易 timestamp 为秒级，直接按其排序
        all_trades: list[dict[str, Any]] = []
        all_positions: list[dict[str, Any]] = []
        for entry in entries.values():
            # 旧格式记录不迁移（被 filter 剔除），由前端空态提示
            all_trades.extend(BacktestService.filter_contract_trades(entry.get("trades")))
            all_positions.extend(p for p in (entry.get("positions") or []) if isinstance(p, dict))
        all_trades.sort(key=lambda t: t.get("timestamp") or 0)

        # 共享资金池模式：各品种条目携带的是同一条单账户曲线，组合曲线直接取
        # portfolio.equity_curve；否则（独立资金池）按时间戳并集对齐后逐时点求和
        merged_curve = (
            list(portfolio.get("equity_curve") or [])
            if isinstance(results, dict)
            and results.get("capital_mode") == "shared"
            and isinstance(portfolio, dict)
            and portfolio.get("equity_curve")
            else BacktestService._merge_equity_curves([entry.get("equity_curve") or [] for entry in entries.values()])
        )

        # 保证金模拟结果：旧结果 JSON 没有这些键，统一按契约兜底
        liquidation_events = portfolio.get("liquidation_events") if isinstance(portfolio, dict) else None
        liquidation_events = liquidation_events if isinstance(liquidation_events, list) else []
        insurance_fund_loss = float(portfolio.get("insurance_fund_loss") or 0.0) if isinstance(portfolio, dict) else 0.0
        price_basis = str(portfolio.get("price_basis") or "close") if isinstance(portfolio, dict) else "close"
        # 生效保证金回显：组合视图直接读落盘的 portfolio 字段，旧结果按默认值降级
        margin_applied = bool(portfolio.get("margin_applied")) if isinstance(portfolio, dict) else False
        raw_specs = portfolio.get("margin_specs_effective") if isinstance(portfolio, dict) else None
        margin_specs_effective = (
            [dict(item) for item in raw_specs if isinstance(item, dict)] if isinstance(raw_specs, list) else []
        )
        liquidation_count = int(portfolio.get("liquidation_count") or 0) if isinstance(portfolio, dict) else 0
        # 旧结果没有计数键：用事件条数兜底，保持与详情页「强平记录」一致
        if liquidation_count == 0 and liquidation_events:
            liquidation_count = len(liquidation_events)
        # 旧结果 JSON 的键名是 margin_shortfall_count，回退一行避免历史统计归零
        shortfall_count = (
            int(portfolio.get("shortfall_count") or portfolio.get("margin_shortfall_count") or 0)
            if isinstance(portfolio, dict)
            else 0
        )

        return {
            "metrics": metrics,
            "currency": currency,
            **order_counts,
            "orders_rejected_by_reason": rejection_reasons,
            "futures": futures,
            "trades": all_trades,
            "equity_curve": merged_curve,
            "positions": all_positions,
            "liquidation_events": liquidation_events,
            "insurance_fund_loss": insurance_fund_loss,
            "price_basis": price_basis,
            "margin_applied": margin_applied,
            "margin_specs_effective": margin_specs_effective,
            "liquidation_count": liquidation_count,
            "shortfall_count": shortfall_count,
        }

    @staticmethod
    def _merge_equity_curves(curves: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
        """把多条独立资金池权益曲线按时间戳并集对齐后求和。

        单条曲线缺失时点的处理：首个真实点之前按该品种首点权益填充（尚未开跑，
        权益即初始资金）；其后缺失时点前向填充（权益停留在最近一个真实值）。
        空曲线（无任何点）按零贡献处理。
        """
        valid_curves = [c for c in curves if c]
        if not valid_curves:
            return []

        # 时间戳并集（curve timestamp 为毫秒级）
        all_ts_set: set[int] = set()
        for curve in valid_curves:
            for point in curve:
                ts = point.get("timestamp")
                if ts is not None:
                    all_ts_set.add(ts)
        all_ts = sorted(all_ts_set)
        if not all_ts:
            return []

        # 每个品种预建 timestamp -> 点 映射与初始/末次权益
        prepared: list[tuple[dict[int, dict[str, Any]], dict[str, float], dict[str, Any]]] = []
        for curve in valid_curves:
            ts_to_point = {p["timestamp"]: p for p in curve if p.get("timestamp") is not None}
            first_point = curve[0]
            initial = {
                "equity": float(first_point.get("equity") or 0.0),
                "balance": float(first_point.get("balance") or 0.0),
                "margin_used": float(first_point.get("margin_used") or 0.0),
            }
            prepared.append((ts_to_point, initial, first_point))

        merged: list[dict[str, Any]] = []
        # 每个品种在并集扫描中的最近真实点（None 表示尚未开跑，用初始值）
        last_points: list[dict[str, Any] | None] = [None] * len(prepared)

        for ts in all_ts:
            total = {"equity": 0.0, "balance": 0.0, "margin_used": 0.0}
            ref_point: dict[str, Any] | None = None
            for idx, (ts_to_point, initial, _first) in enumerate(prepared):
                point = ts_to_point.get(ts)
                if point is not None:
                    last_points[idx] = point
                    ref_point = point
                current = last_points[idx]
                if current is None:
                    # 该品种尚未出现首个真实点：权益按初始资金计
                    values = initial
                else:
                    values = {
                        "equity": float(current.get("equity") or 0.0),
                        "balance": float(current.get("balance") or 0.0),
                        "margin_used": float(current.get("margin_used") or 0.0),
                    }
                for k in total:
                    total[k] += values[k]

            # formatted_time/datetime 取该时点任一真实点（ts 必属于某品种）
            formatted_time = (ref_point or {}).get("formatted_time")
            merged.append(
                {
                    "timestamp": ts,
                    "datetime": (ref_point or {}).get("datetime") or formatted_time,
                    "formatted_time": formatted_time,
                    "equity": round(total["equity"], 8),
                    "balance": round(total["balance"], 8),
                    "margin_used": round(total["margin_used"], 8),
                }
            )

        return merged

    # interval -> pandas 网格频率
    _GRID_FREQ = {
        "1m": "1min",
        "3m": "3min",
        "5m": "5min",
        "15m": "15min",
        "30m": "30min",
        "1h": "1h",
        "2h": "2h",
        "4h": "4h",
        "6h": "6h",
        "8h": "8h",
        "12h": "12h",
        "1d": "1D",
        "1w": "1W",
    }

    def build_portfolio_replay(self, results: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        """构建全局视角回测回放时间轴。

        与单品种回放（逐根 K 线）不同，全局回放以统一时间网格为时钟：
        - 网格范围取实际数据（各品种 K 线/成交时间）的并集，频率取回测 interval；
          不能用配置的 start/end——实测回测实际数据范围可能与配置不一致
        - account：每个网格点的组合权益/余额/保证金（合并权益曲线 ffill 对齐），
          并派生累计盈亏、滚动回撤、当日盈亏
        - position_events：逐笔成交重建净持仓后的稀疏事件（带移动加权均价）
        - position_prices：仅在各品种净持仓非零的网格区间给出收盘价点，供前端算浮盈

        Args:
            results: 结果 JSON 的 results 字段
            config: 回测配置（取 interval / initial_cash）

        Returns:
            dict: 全局回放时间轴数据
        """
        entries = self.extract_instrument_entries(results)
        interval = str(config.get("interval") or "15m")
        init_cash = float(config.get("initial_cash") or 0.0)
        # 资金使用方式：shared=组合共享资金池。共享模式下各品种条目携带的是
        # 同一条单账户合并曲线，组合曲线直接取 portfolio.equity_curve，不能再对各品种求和
        capital_mode = str(config.get("capital_mode") or "per_symbol")
        shared_curve: list[dict[str, Any]] | None = None
        if capital_mode == "shared":
            portfolio = results.get("portfolio") if isinstance(results, dict) else None
            if isinstance(portfolio, dict) and portfolio.get("equity_curve"):
                shared_curve = list(portfolio["equity_curve"])

        # ---- 合并 round-trip 成交（秒级 timestamp 开仓时间），按时间排序 ----
        # 旧格式/中间版记录不迁移（被 filter 剔除），回放按空成交处理
        all_trades: list[dict[str, Any]] = []
        for entry in entries.values():
            all_trades.extend(BacktestService.filter_contract_trades(entry.get("trades")))
        all_trades.sort(key=lambda t: t.get("timestamp") or 0)

        # ---- 各品种 K 线 -> 有序毫秒时间戳与收盘价（供网格范围与持仓浮盈取值）----
        klines_ts: dict[str, list[int]] = {}
        klines_close: dict[str, list[float]] = {}
        for instrument_id, entry in entries.items():
            pairs = [
                (int(k["timestamp"]), float(k.get("close") or 0.0))
                for k in (entry.get("klines") or [])
                if isinstance(k, dict) and k.get("timestamp") is not None
            ]
            pairs.sort(key=lambda x: x[0])
            # K 线条目里的 symbol 是 raw；回放内部状态统一用完整 instrument_id。
            klines_ts[instrument_id] = [p[0] for p in pairs]
            klines_close[instrument_id] = [p[1] for p in pairs]

        # ---- 统一时间网格：实际数据时间并集 ----
        bounds = [ts for seq in klines_ts.values() for ts in (seq[0], seq[-1])]
        trade_bounds = [int(t["timestamp"]) * 1000 for t in all_trades] if all_trades else []
        bounds.extend(trade_bounds)
        if not bounds:
            return {
                "instrument_ids": list(entries.keys()),
                "interval": interval,
                "init_cash": init_cash,
                "capital_mode": capital_mode,
                "start_ms": 0,
                "end_ms": 0,
                "grid_count": 0,
                "grid_step_ms": 900_000,
                "account": [],
                "position_events": [],
                "position_prices": {},
                "trades": [],
            }
        start_ms, end_ms = min(bounds), max(bounds)
        # ponytail: 网格点数无上限保护，15m 频率可覆盖约 3 年；更细周期+超长区间会增大响应体
        # 不用 DatetimeIndex.asi8：pandas 2.x 起底层单位不再固定纳秒，直接取毫秒
        grid_start = pd.to_datetime(start_ms, unit="ms")
        grid_end = pd.to_datetime(end_ms, unit="ms")
        grid = [
            int(ts.timestamp() * 1000)
            for ts in pd.date_range(grid_start, grid_end, freq=self._GRID_FREQ.get(interval, "15min"))
        ]
        # 等距网格只回传起点/步长/点数，播放端按 索引 -> start+step*i 自行换算，避免 5 万点数组
        grid_step = grid[1] - grid[0] if len(grid) > 1 else 900_000

        # ---- 合并权益曲线：账户序列只保留权益实际变化点（播放端 ffill）----
        if shared_curve:
            # 共享模式：单账户曲线即组合曲线；各品种条目携带的是同一条曲线，
            # 若按并集求和会得到 N 倍假值
            merged = shared_curve
            total_initial = init_cash if init_cash > 0 else float(shared_curve[0].get("equity") or 0.0)
        else:
            merged = self._merge_equity_curves([entry.get("equity_curve") or [] for entry in entries.values()])
            total_initial = sum(
                float((entry.get("equity_curve") or [{}])[0].get("equity", init_cash) or init_cash)
                for entry in entries.values()
                if entry.get("equity_curve")
            )

        # 账户稀疏序列：累计盈亏 / 滚动回撤 / 当日盈亏（UTC 日界）
        account: list[list[float]] = []
        peak = total_initial
        day_first_equity: dict[str, float] = {}
        for p in merged:
            t, equity = int(p["timestamp"]), float(p["equity"])
            peak = max(peak, equity)
            drawdown = (equity - peak) / peak if peak > 0 else 0.0
            # utcfromtimestamp 已弃用（移除于未来版本），统一用 timezone-aware 构造
            day_key = datetime.fromtimestamp(t / 1000, UTC).strftime("%Y-%m-%d")
            if day_key not in day_first_equity:
                day_first_equity[day_key] = equity
            account.append(
                [
                    t,
                    round(equity, 4),
                    # balance / margin_used 用 get 兜底：共享模式下 merged 直接来自引擎的
                    # bar_nav_curve（只有 equity/timestamp），没有这两个键；非共享模式
                    # 经 _merge_equity_curves 会补上且恒为 0，两者取值一致
                    round(float(p.get("balance") or 0.0), 4),
                    round(float(p.get("margin_used") or 0.0), 4),
                    round(equity - total_initial, 4),
                    round(drawdown, 6),
                    round(equity - day_first_equity[day_key], 4),
                ]
            )

        # ---- 持仓重建：round-trip 展开为逐笔 fill 事件（时间轴/持仓需要逐笔粒度）----
        # 按 direction 定开平方向：long 开多平空，short 开空平多（写死 BUY/SELL 会让做空反号）。
        # pnl 归平仓事件；exit_timestamp 缺失时退化为开仓时刻
        fill_events: list[dict[str, Any]] = []
        for tr in all_trades:
            size = float(tr.get("quantity") or 0.0)
            if not tr.get("instrument_id") or size == 0.0:
                continue
            is_long = tr.get("direction") == "long"
            entry_side = "buy" if is_long else "sell"
            exit_side = "sell" if is_long else "buy"
            entry_ts = int(tr.get("timestamp") or 0)
            fill_events.append(
                {
                    "instrument_id": tr["instrument_id"],
                    "side": entry_side,
                    "quantity": size,
                    "price": float(tr.get("entry_price") or 0.0),
                    "timestamp": entry_ts,
                    "pnl": 0.0,
                }
            )
            fill_events.append(
                {
                    "instrument_id": tr["instrument_id"],
                    "side": exit_side,
                    "quantity": size,
                    "price": float(tr.get("exit_price") or 0.0),
                    "timestamp": int(tr.get("exit_timestamp") or 0) or entry_ts,
                    "pnl": float(tr.get("pnl") or 0.0),
                }
            )
        fill_events.sort(key=lambda e: e["timestamp"])

        position_events, positions = self._rebuild_positions(fill_events, grid, klines_ts, klines_close)

        # 新契约记录本身即展示所需全集，直接透传（无需再裁剪白名单）
        slim_trades = all_trades

        return {
            "instrument_ids": list(entries.keys()),
            "interval": interval,
            "init_cash": round(total_initial or init_cash, 4),
            "capital_mode": capital_mode,
            "start_ms": grid[0],
            "end_ms": grid[-1],
            "grid_count": len(grid),
            "grid_step_ms": grid_step,
            # [t, equity, balance, margin, cum_pnl, drawdown, day_pnl]
            "account": account,
            "position_events": position_events,
            # {symbol: [[t, close], ...]} 仅净持仓非零的网格点
            "position_prices": positions,
            "trades": slim_trades,
        }

    @staticmethod
    def _rebuild_positions(
        trades: list[dict[str, Any]],
        grid: list[int],
        klines_ts: dict[str, list[int]],
        klines_close: dict[str, list[float]],
    ) -> tuple[list[dict[str, Any]], dict[str, list[list[float]]]]:
        """从成交流重建净持仓序列，并给出持仓期间的收盘价点。

        现货允许双向：buy 记 +quantity、sell 记 -quantity。同方向加仓按
        移动加权计算均价；反向成交减仓时均价不变；穿越 0 翻仓后剩余部分以
        成交价为新开仓均价。

        Returns:
            (position_events, position_prices)
            - position_events：每笔成交一条，含成交后净持仓/均价/网格时刻
            - position_prices：{symbol: [[t, close], ...]}，仅净持仓非零的网格点
        """
        # 每笔成交归入其发生后的第一个网格点（该笔在该格末已成交）
        events: list[dict[str, Any]] = []
        events_by_grid: dict[int, list[dict[str, Any]]] = {}
        # 净持仓状态：instrument_id -> (qty, avg_cost)
        positions: dict[str, list[float]] = {}

        for tr in trades:
            # 输入为 service 层展开的 fill 事件（instrument_id/side/...）
            instrument_id = tr.get("instrument_id") or ""
            price = float(tr.get("price") or 0.0)
            qty = float(tr.get("quantity") or 0.0)
            # 方向入口经 vocab 归一（canonical 小写）；空/非法值不中断重建，按未知方向放行
            try:
                side = normalize_side(tr.get("side") or "")
            except ValueError:
                side = str(tr.get("side") or "")
                # 防御留痕：当前链路 side 恒为 canonical 小写，此处触发说明有新调用方
                # 传入了未归一方向（正按多头重建，做空会反号），需上游收口
                from utils.logger import LogType, get_logger

                get_logger("backtest.service", LogType.APPLICATION).warning(
                    f"rebuild_positions 遇到非法 side={side!r}, instrument_id={instrument_id}, 按正数量处理"
                )
            signed = qty if side == "buy" else -qty if side == "sell" else qty
            if not instrument_id or qty == 0.0 or price == 0.0:
                continue

            old_qty, old_avg = positions.get(instrument_id, [0.0, 0.0])
            new_qty = old_qty + signed
            if old_qty == 0.0:
                new_avg = price
            elif (old_qty > 0) == (signed > 0):
                # 同方向加仓：移动加权均价
                new_avg = (abs(old_qty) * old_avg + abs(signed) * price) / abs(new_qty)
            elif abs(signed) < abs(old_qty):
                # 反向减仓但未翻仓：均价不变
                new_avg = old_avg
            else:
                # 穿越 0 翻仓：反向剩余部分以成交价为均价
                new_avg = price
            positions[instrument_id] = [new_qty, new_avg]

            grid_idx = bisect_left(grid, int(tr["timestamp"]) * 1000)
            t = grid[min(grid_idx, len(grid) - 1)]
            event = {
                "t": t,
                "ts": int(tr["timestamp"]),
                "instrument_id": instrument_id,
                "side": side or tr.get("direction") or "",
                "quantity": round(new_qty, 10),
                "traded_quantity": round(signed, 10),
                "avg_cost": round(new_avg, 10),
                "price": price,
                "pnl": float(tr.get("pnl") or 0.0),
            }
            events.append(event)
            events_by_grid.setdefault(t, []).append(event)

        # ---- 扫描网格，维护持仓状态，仅在净持仓非零时记录收盘价点 ----
        position_prices: dict[str, list[list[float]]] = {s: [] for s in positions}
        state: dict[str, list[float]] = {}
        for t in grid:
            for ev in events_by_grid.get(t, []):
                state[ev["instrument_id"]] = [ev["quantity"], ev["avg_cost"]]
            for sym, qty_avg in state.items():
                qty = qty_avg[0]
                if qty == 0.0:
                    continue
                ts_seq = klines_ts.get(sym) or []
                idx = bisect_right(ts_seq, t) - 1
                if idx < 0:
                    continue  # 该品种此时尚无 K 线，无法取价
                position_prices[sym].append([t, klines_close[sym][idx]])

        return events, position_prices

    def get_latest_result(self) -> dict | None:
        """获取最新的回测结果"""
        results_files = sorted(
            list(self.results_dir.glob("result_*.json")),
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )

        if not results_files:
            return None

        latest_file = results_files[0]

        with open(latest_file, encoding="utf-8") as f:
            return json.load(f)

    def get_backtest_instrument_ids(self, backtest_id: str | None = None) -> dict[str, Any]:
        """
        获取指定回测涉及的货币对列表

        从回测结果 JSON 中提取所有有交易数据的品种，返回前端期望的字符串数组结构。
        （旧实现是扫描本地数据目录、忽略 backtest_id，语义错误已废弃。）

        Args:
            backtest_id: 回测ID（用于定位结果文件）

        Returns:
            dict: 标准响应格式 {
                "status": "success",
                "data": {"instrument_ids": ["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"]}
            }
        """
        instrument_ids: list[str] = []

        try:
            if not backtest_id:
                self.logger.warning("get_backtest_instrument_ids 缺少 backtest_id")
                return {"status": "success", "data": {"instrument_ids": instrument_ids}}

            json_result = self.get_result(backtest_id)
            if not isinstance(json_result, dict):
                self.logger.warning(f"回测结果文件不存在: {backtest_id}")
                return {"status": "success", "data": {"instrument_ids": instrument_ids}}

            results = json_result.get("results") or {}
            instrument_ids = list(self.extract_instrument_entries(results).keys())

            self.logger.info(f"回测 {backtest_id} 涉及 {len(instrument_ids)} 个标的: {instrument_ids}")

        except Exception as e:
            self.logger.error(f"获取回测标的列表失败: {e}")

        return {"status": "success", "data": {"instrument_ids": instrument_ids}}

    def get_result_list(
        self,
        limit: int = 20,
        offset: int = 0,
        status_filter: str | None = None,
        keyword: str | None = None,
        strategy: str | None = None,
        source: str | None = None,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        *,
        start_time: str | None = None,
        end_time: str | None = None,
        kind: str | None = None,
    ) -> tuple[list[dict], int]:
        """
        获取回测结果列表（服务端筛选 + 排序 + 分页）

        Args:
            limit: 每页数量
            offset: 偏移量
            status_filter: 状态过滤 (pending/running/completed/failed)，'running' 同时匹配 in_progress
            keyword: 关键字，模糊匹配策略名称或任务ID（不区分大小写）
            strategy: 精确匹配策略名称
            source: 来源过滤，'rl' 匹配 rl_model:/rl_ensemble: 前缀策略；其他值忽略不过滤
            sort_by: 排序字段 (created_at/total_return/max_drawdown/strategy_name)，非法值回落 created_at
            sort_order: 排序方向 (asc/desc)
            start_time: 创建日期过滤起（含），"YYYY-MM-DD"
            end_time: 创建日期过滤止（含），"YYYY-MM-DD"
            kind: 策略类型过滤 (rule/rl/llm)，由策略文件 AST 判定，见 strategy_kinds()

        Returns:
            (分页后的任务列表, 过滤后的总数)
        """
        tasks_dir = self.results_dir.parent / "backtest_tasks"
        if not tasks_dir.exists():
            return [], 0

        rows: list[dict] = []

        # ponytail: 真分页需要 total + 任意字段排序，只能全量扫描 task JSON（当前 <5000 个
        # 小文件，单次请求约百毫秒级别）；量大时的升级路径是落库或维护内存索引
        for task_file in tasks_dir.glob("task_*.json"):
            try:
                with open(task_file, encoding="utf-8") as f:
                    task = json.load(f)
            except (json.JSONDecodeError, OSError) as e:
                self.logger.warning(f"读取回测任务文件失败 {task_file.name}: {e}")
                continue

            status = task.get("status")
            # 'running' 在展示上包含 in_progress（与前端运行中标记口径一致）
            if (
                status_filter
                and status != status_filter
                and not (status_filter == "running" and status == "in_progress")
            ):
                continue

            if keyword:
                kw = keyword.lower()
                if (
                    kw not in str(task.get("strategy_name") or "").lower()
                    and kw not in str(task.get("id") or "").lower()
                ):
                    continue

            if strategy and task.get("strategy_name") != strategy:
                continue

            # RL 来源过滤：rl_model:{model_id} / rl_ensemble:{ensemble_id} 前缀都算 RL 回测；
            # 其他 source 值忽略（当前只有一个合法值，不设白名单报错）
            if source == "rl" and not str(task.get("strategy_name") or "").startswith(("rl_model:", "rl_ensemble:")):
                continue

            # 创建日期过滤（含端点）：created_at 为 ISO 串，取前 10 位日期段与
            # 日粒度边界做字典序比较（日粒度下等价于数值比较，且对历史杂格式更稳）
            if start_time or end_time:
                day = str(task.get("created_at") or "")[:10]
                if (start_time and day < start_time) or (end_time and day > end_time):
                    continue

            summary = task.get("metrics_summary")
            if status == "completed" and "metrics_summary" not in task:
                # 旧任务文件没有摘要指标：从结果 JSON 提取并回写，之后列表零大文件 IO
                # ponytail: 首次刷新会对每个无摘要的旧任务完整读一次结果 JSON（最大可达几十 MB），
                # 仅发生一次（回写含空摘要的哨兵值）；不做后台批量回填
                task["metrics_summary"] = self._extract_summary_from_result_file(task.get("id"))
                self._save_task_file(task_file, task)
                summary = task["metrics_summary"]

            config = task.get("config") or {}
            rows.append(
                {
                    "id": task.get("id"),
                    "strategy_name": task.get("strategy_name"),
                    # 数组直出（合约改版：不再 join 成逗号串）；intervals 为 canonical 键，
                    # task 文件内部历史键名仍为 timeframes，此处做投影转换
                    "instrument_ids": task.get("instrument_ids", []),
                    "intervals": task.get("timeframes", []),
                    "engine_type": task.get("engine_type"),
                    "status": status,
                    "created_at": task.get("created_at"),
                    "updated_at": task.get("updated_at"),
                    "total_return": (summary or {}).get("total_return"),
                    "max_drawdown": (summary or {}).get("max_drawdown"),
                    # 「区间」列：起止直接取任务行 config（与 DB 行同源，/summary 也从这里补），
                    # 老任务无 config 时如实为 None，由前端显示「—」
                    "start_time": config.get("start_time"),
                    "end_time": config.get("end_time"),
                    # 「订单」列：v2 摘要的 metrics 字典里已有 total_trades；
                    # v1 旧摘要只有两键 → None（不读大结果文件、不造 0）
                    "total_trades": ((summary or {}).get("metrics") or {}).get("total_trades"),
                    # 自选组来源：发起回测时 config.pool_id 原样入库（见 routes.run_backtest），
                    # 老任务/非自选组任务无此键 → None（列表据此区分「自选组」形态）
                    "pool_id": config.get("pool_id"),
                }
            )

        total = len(rows)

        # 「类型」列 + 类型筛选：一次算全量策略名 → kind（strategy_kinds 内部按 mtime
        # 缓存解析结果，常态只有 stat 开销）；已删策略为 None，既不显示类型也不被任何
        # kind 筛中 —— 不按名字前缀猜
        if rows:
            from strategy.service import StrategyService

            if self._kind_service is None:
                self._kind_service = StrategyService()
            kinds = self._kind_service.strategy_kinds({r["strategy_name"] for r in rows if r["strategy_name"]})
            for row in rows:
                row["strategy_kind"] = kinds.get(row["strategy_name"])
            if kind:
                rows = [r for r in rows if r["strategy_kind"] == kind]
            total = len(rows)

        # 基线次序：创建时间倒序。glob 枚举顺序随文件系统变化（本地 APFS ≠ CI ext4），
        # 先固定基线再做业务排序：指标相同的记录 share tie-break、无值垫底的组内顺序都完全确定
        rows.sort(key=lambda r: str(r["created_at"] or ""), reverse=True)

        if sort_by == "total_return":
            value_of = lambda r: r["total_return"]  # noqa: E731
        elif sort_by == "max_drawdown":
            value_of = lambda r: r["max_drawdown"]  # noqa: E731
        elif sort_by == "strategy_name":
            value_of = lambda r: str(r["strategy_name"] or "")  # noqa: E731
        else:
            value_of = lambda r: str(r["created_at"] or "")  # noqa: E731

        # 无指标值的记录（旧任务/失败任务）始终垫底，不参与升降序
        with_value = [r for r in rows if value_of(r) is not None]
        no_value = [r for r in rows if value_of(r) is None]
        with_value.sort(key=value_of, reverse=sort_order != "asc")
        ordered = with_value + no_value

        return ordered[offset : offset + limit], total

    def delete_task(self, task_id: Any) -> bool:
        """
        删除回测任务及其结果

        Args:
            task_id: 任务ID

        Returns:
            bool: 是否成功删除
        """
        task_file = self._get_task_file(task_id)
        result_file = self._get_result_file(task_id)

        deleted = False

        if task_file.exists():
            task_file.unlink()
            deleted = True

        if result_file.exists():
            result_file.unlink()
            deleted = True

        if deleted:
            self.logger.info(f"删除回测任务: {task_id}")

        return deleted

    def delete_backtest_result(self, backtest_id: str) -> bool:
        """
        删除回测结果（路由层兼容接口）

        Args:
            backtest_id: 回测ID

        Returns:
            bool: 是否成功删除
        """
        try:
            task_id = int(backtest_id) if backtest_id.isdigit() else backtest_id
        except (ValueError, AttributeError):
            task_id = backtest_id
        return self.delete_task(task_id)

    def request_stop(self, task_id: str) -> dict[str, Any]:
        """
        置停（不等待退出）：校验任务并把任务表 / 进度记录同步为 stopped

        进程池路径由 BacktestJobManager 复用本方法，再自己等待作业结束或强杀，
        因此把「置停」与「等待确认」拆开，避免两套路径各写一份置停逻辑。

        Returns:
            dict: {"status": "success", "numeric_id": 任务主键} 或
            {"status": "error", "message": 错误信息}
        """
        try:
            numeric_id = int(task_id) if task_id.isdigit() else task_id
        except (ValueError, AttributeError):
            numeric_id = task_id

        task = self._load_task(numeric_id)
        if not task:
            return {"status": "error", "message": "回测任务不存在"}

        if task.get("status") not in ("running", "pending"):
            return {"status": "error", "message": "回测任务不在运行中"}

        # 立即落盘 stopped，让列表/详情马上呈现终止态；completed 竞态防护由执行侧处理
        self._update_task_status(numeric_id, "stopped")
        # 进度记录必须与任务表同步置为 stopped 终态：/progress 是前端轮询的
        # 数据源，只置任务表时进度记录仍为 running，前端轮询收不到任何终止
        # 信号，会一直保持运行态并持续刷新进度（终止后进度条仍在更新的根因）。
        # update_progress 的 key 是创建进度时的原始 task_id 字符串
        get_progress_tracker().update_progress(task_id, "overall", {"status": "stopped"})
        return {"status": "success", "numeric_id": numeric_id}

    def stop_backtest(self, task_id: str, confirm_timeout: float = 8.0) -> dict[str, Any]:
        """
        终止回测任务

        置停后同步等待执行线程退出确认（限时 confirm_timeout），给前端明确的
        「终止成功 / 超时强制终止」反馈。daemon 线程无法被安全强杀（见
        stop_control 模块注释）：超时的强制终止 = 任务记录已置 stopped + 取消
        令牌已置位，引擎在下一品种边界/收尾点自动退出，后续结果写入被竞态
        防护挡住。

        Args:
            task_id: 任务ID
            confirm_timeout: 等待执行线程退出确认的秒数（须小于前端 axios 30s 超时）

        Returns:
            dict: 终止结果，status ∈ success（线程确认退出）/ forced（超时，
            已强制标记终止）/ error
        """
        prepared = self.request_stop(task_id)
        if prepared["status"] == "error":
            return prepared

        # 投递协作式取消令牌并等待执行线程退出确认：下一品种边界生效，
        # 线程退出（无论取消收尾还是跑完）即唤醒等待器
        confirmed = stop_control.cancel_and_wait(prepared["numeric_id"], timeout=confirm_timeout)
        if confirmed:
            return {"status": "success", "message": "回测已终止"}
        return {
            "status": "forced",
            "message": "终止超时：当前品种无法立即中断，已强制标记终止，引擎将在品种边界自动退出",
        }

    def analyze_backtest(self, backtest_id: str) -> dict[str, Any]:
        """
        分析回测结果

        读取结果文件并用 ResultAnalyzer 做统计分析，
        兼容传统单品种与 axon 单/多品种结果格式。

        Args:
            backtest_id: 回测ID

        Returns:
            dict: 分析结果
        """
        result = self.get_result(backtest_id)
        if not result:
            return {"status": "error", "message": "回测结果不存在"}

        raw_result = result.get("results")
        if not isinstance(raw_result, dict) or not raw_result:
            return {"status": "error", "message": "回测结果为空或格式无效"}

        try:
            analysis = ResultAnalyzer().analyze(raw_result)
        except Exception as e:
            self.logger.error(f"回测结果分析失败: {e}")
            return {"status": "error", "message": f"回测结果分析失败: {e}"}

        return {"status": "success", "backtest_id": backtest_id, "analysis": analysis}

    def upload_strategy_file(self, strategy_name: str, file_content: str) -> bool:
        """
        上传策略文件

        Args:
            strategy_name: 策略名称
            file_content: 策略文件内容

        Returns:
            bool: 是否上传成功
        """
        strategies_dir = Path(__file__).resolve().parent.parent / "strategies"
        strategies_dir.mkdir(parents=True, exist_ok=True)

        file_path = strategies_dir / f"{strategy_name}.py"
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(file_content)
            self.logger.info(f"策略文件已保存: {file_path}")
            return True
        except Exception as e:
            self.logger.error(f"保存策略文件失败: {e}")
            return False

    def _load_task(self, task_id: Any) -> dict | None:
        """加载任务配置"""
        task_file = self._get_task_file(task_id)

        if not task_file.exists():
            return None

        with open(task_file, encoding="utf-8") as f:
            return json.load(f)

    def _update_task_status(self, task_id: Any, status: str):
        """更新任务状态（持锁读改写，避免与摘要/停止写入互相覆盖）。"""
        task_file = self._get_task_file(task_id)
        with _task_file_lock(task_file):
            task = self._load_task(task_id)
            if task:
                task["status"] = status
                task["updated_at"] = datetime.now().isoformat()
                atomic_write_json(task_file, task)

    def _metrics_summary_from_result(self, result: dict) -> dict:
        """提取列表页摘要指标（total_return / max_drawdown）+ 完整指标字典 metrics。

        所有回测模式（单品种/独立多品种/共享资金池）的账户级统一口径都放在
        results.portfolio.metrics（[{key, value}] 数组），列表页取这里即可。
        `metrics`（v2 起附带）是同一来源的 key→value 字典，供 GET
        /backtest/{id}/summary 行内摘要直出；旧任务文件只有前两个键（v1），
        由 summary 端点按需升级，不在列表加载时批量回填大结果文件。
        单品种结果无 portfolio 视图时退化取第一个品种条目的指标（与详情页
        缺省视图同口径）。
        """
        portfolio = (result.get("results") or {}).get("portfolio") or {}
        metrics = portfolio.get("metrics") or []
        if not metrics:
            entries = self.extract_instrument_entries(result.get("results") or {})
            metrics = (next(iter(entries.values()), {}) or {}).get("metrics") or []
        values = {m.get("key"): m.get("value") for m in metrics if isinstance(m, dict)}
        return {
            "total_return": values.get("total_return"),
            "max_drawdown": values.get("max_drawdown"),
            "metrics": values,
        }

    @staticmethod
    def _sample_equity_curve(curve: Any, max_points: int = 200) -> list[list[float]]:
        """把结果 JSON 的 equity_curve（[{timestamp, equity}]，ms 时间戳）降采样为
        [[ts_ms, equity], ...] 用于行内摘要：均匀取点、保首尾，≤max_points 直出。

        ponytail: 采样为均匀索引而非分桶聚合——摘要卡只画趋势，不追求替代表
        全分辨率曲线（那仍是详情页整包的事）；真分桶聚合是升级路径。
        """
        if not isinstance(curve, list):
            return []
        pairs: list[tuple[float, float]] = []
        for point in curve:
            if not isinstance(point, dict):
                continue
            ts = point.get("timestamp")
            value = point.get("equity")
            if ts is None or value is None:
                continue
            try:
                pairs.append((float(ts), float(value)))
            except (TypeError, ValueError):
                continue
        if len(pairs) <= max_points:
            return [[t, v] for t, v in pairs]
        stride = (len(pairs) - 1) / (max_points - 1)
        sampled = [[pairs[0][0], pairs[0][1]]]
        for i in range(1, max_points - 1):
            t, v = pairs[round(i * stride)]
            sampled.append([t, v])
        sampled.append([pairs[-1][0], pairs[-1][1]])
        return sampled

    def get_inline_summary(self, task_id: Any) -> dict | None:
        """列表行内「部分详情」数据源（GET /backtest/{id}/summary）。

        任务级字段与列表行完全同源（任务文件）；metrics 优先取 v2 摘要
        （含完整指标字典），只有 v1（旧文件仅 total_return/max_drawdown）时才
        从结果 JSON 重建并回写 —— 单任务一次性慢路径（结果文件可达几百 MB），
        回写后同任务后续请求毫秒级。completed 任务附带 `equity`：行内权益曲线
        采样点 [[ts_ms, equity], ...]，首次同样走一次结果 JSON 读并回写为
        任务文件 `equity_sampled`（空列表 = 已查无曲线的哨兵，避免重复大 IO）；
        running/failed 不给 equity。失败/运行中任务无结果文件时 metrics 退化为
        v1 两键或空 dict，前端按「—」渲染。不加载 trades/fills 等其余大字段。

        Returns:
            dict or None: None = 任务文件不存在
        """
        task_file = self._get_task_file(task_id)
        if not task_file.exists():
            return None
        try:
            with open(task_file, encoding="utf-8") as f:
                task = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            self.logger.warning(f"读取回测任务文件失败 {task_file.name}: {e}")
            return None

        summary = task.get("metrics_summary")
        needs_equity = task.get("status") == "completed" and not isinstance(task.get("equity_sampled"), list)
        if not (isinstance(summary, dict) and isinstance(summary.get("metrics"), dict)) or needs_equity:
            result = self.get_result(task_id)
            if isinstance(result, dict):
                dirty = False
                if not (isinstance(summary, dict) and isinstance(summary.get("metrics"), dict)):
                    upgraded = self._metrics_summary_from_result(result)
                    if upgraded.get("metrics"):
                        summary = upgraded
                        task["metrics_summary"] = summary
                        dirty = True
                if needs_equity:
                    portfolio = (result.get("results") or {}).get("portfolio") or {}
                    # 曲线口径与详情页组合视图一致：无 portfolio 条目时退化取品种条目曲线
                    curve = portfolio.get("equity_curve")
                    if not curve:
                        entries = self.extract_instrument_entries(result.get("results") or {})
                        curve = (next(iter(entries.values()), {}) or {}).get("equity_curve")
                    task["equity_sampled"] = self._sample_equity_curve(curve)
                    dirty = True
                if dirty:
                    self._save_task_file(task_file, task)

        # 指标字典：v2 直出；v1 退化为两键；仍无 → 空 dict（前端渲染「—」）
        metrics: dict = {}
        if isinstance(summary, dict):
            if isinstance(summary.get("metrics"), dict):
                metrics = summary["metrics"]
            else:
                metrics = {
                    key: summary[key] for key in ("total_return", "max_drawdown") if summary.get(key) is not None
                }

        data = {
            "id": task.get("id"),
            "strategy_name": task.get("strategy_name"),
            "status": task.get("status"),
            "instrument_ids": task.get("instrument_ids", []),
            "intervals": task.get("timeframes", []),
            "engine_type": task.get("engine_type"),
            "created_at": task.get("created_at"),
            "updated_at": task.get("updated_at"),
            "metrics": metrics,
        }
        # completed 才带权益采样（[] = 查过但无曲线；running/failed 整个字段不给）
        if task.get("status") == "completed":
            data["equity"] = task.get("equity_sampled", [])
        return data

    def _write_metrics_summary(self, task_id: Any, summary: dict) -> None:
        """把列表页摘要指标写入任务文件，get_result_list 直接读任务级摘要"""
        task = self._load_task(task_id)
        if not task:
            return
        task["metrics_summary"] = summary
        self._save_task_file(self._get_task_file(task_id), task)

    def _extract_summary_from_result_file(self, task_id: Any) -> dict:
        """旧任务文件没有摘要：从结果 JSON 提取（结果文件可能高达几十 MB，仅供回退）"""
        result_file = self._get_result_file(task_id)
        if not result_file.exists():
            return {}
        try:
            with open(result_file, encoding="utf-8") as f:
                result = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            self.logger.warning(f"读取回测结果提取摘要指标失败 task={task_id}: {e}")
            return {}
        return self._metrics_summary_from_result(result)

    def _save_task_file(self, task_file: Path, task: dict) -> None:
        with _task_file_lock(task_file):
            atomic_write_json(task_file, task)

    def _save_result(self, task_id: Any, result: dict):
        """保存回测结果（原子替换，避免进程中断留下截断 JSON）"""
        result_file = self._get_result_file(task_id)
        atomic_write_json(result_file, result)
        self.logger.info(f"保存回测结果: {result_file}")

    def complete_task(self, task_id: Any, result: dict) -> None:
        """任务完成后的标准收尾：落盘结果 + 写列表页摘要 + 置状态 completed。

        供 RL 模型回测等外部服务复用同一套落盘口径（与 /backtest/run 的
        异步线程收尾序列一致），避免外部直接调私有方法。
        """
        self._save_result(task_id, result)
        self._write_metrics_summary(task_id, self._metrics_summary_from_result(result))
        self._update_task_status(task_id, "completed")

    def _get_task_file(self, task_id: Any) -> Path:
        """获取任务文件路径"""
        tasks_dir = self.results_dir.parent / "backtest_tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        return tasks_dir / f"task_{task_id}.json"

    def get_task_file(self, task_id: Any) -> dict:
        """读取任务文件内容（详情接口对无 DB 行任务的兜底数据源）。

        历史上存在只落任务文件未写 backtest_tasks 表的任务，详情页不应因此 404。
        无文件或解析失败返回 {}（详情侧按"任务不存在"处理）。
        """
        task_file = self._get_task_file(task_id)
        if not task_file.exists():
            return {}
        try:
            with open(task_file, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            self.logger.warning(f"读取回测任务文件失败 任务ID: {task_id}: {e}")
            return {}

    def _get_result_file(self, result_id: Any) -> Path:
        """获取结果文件路径"""
        return self.results_dir / f"result_{result_id}.json"
