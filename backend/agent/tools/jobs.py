"""AsyncJobTool 长任务模式（spec: unify-agent-tool-integration Task 5）。

三个 submit 工具（回测 / RL 训练 / 归档下载）+ 两个配套只读轮询工具：
- submit_backtest / submit_rl_train / submit_archive_download：复用既有任务创建
  与调度入口，立即返回 job_id，不等待任务完成；
- job_status / job_result：从对应任务表 / task_manager 读状态与结果，
  状态归一化为 pending/running/success/failed/cancelled，结果超长截断防撑爆上下文。

函数内 import 的统一原因：agent.tools 包在 registry 构建时由 _discover_tool_classes
动态扫描导入，顶层 import backtest/rl/collector 会把 FastAPI 路由、DB、训练重依赖
拖进工具发现链路（单测 / CLI 场景下这些子系统未必就绪）。全部在调用点惰性导入
（与 cli_adapter.py 同口径）。
"""

import asyncio
import json
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from utils.logger import LogType, get_logger

from .base import Tool

logger = get_logger(__name__, LogType.APPLICATION)

# job_result 结果 JSON 截断阈值：回测摘要 / 训练快照可能带大字段，
# 超过即截断并标注，完整结果引导走 REST 详情接口
RESULT_MAX_CHARS = 4000

# 长任务类型枚举（submit 工具与 job_status/job_result 共用）
JOB_KINDS = ["backtest", "rl_train", "archive_download"]

# 各任务域自有状态 → 归一化状态；未列出的值原样返回（payload 里保留 raw_status 可观测）
_STATUS_ALIASES = {
    "pending": "pending",
    "queued": "pending",
    "running": "running",
    "completed": "success",
    "succeeded": "success",
    "success": "success",
    "done": "success",
    "failed": "failed",
    "error": "failed",
    "stopped": "cancelled",
    "cancelled": "cancelled",
    "interrupted": "cancelled",
}


def _normalize_status(raw: str | None) -> str:
    return _STATUS_ALIASES.get(raw or "", raw or "unknown")


def _dump(payload: Any) -> str:
    # default=str 兜住 datetime/Path 等 JSON 原生不支持但可打印的对象
    return json.dumps(payload, ensure_ascii=False, default=str)


def _truncate(text: str) -> str:
    if len(text) <= RESULT_MAX_CHARS:
        return text
    return text[:RESULT_MAX_CHARS] + f"\n[结果超长已截断，原长度 {len(text)} 字符，完整结果请走 REST 详情接口]"


class AsyncJobTool(Tool):
    """长任务提交工具基类：子类实现 submit(**params) -> job_id（或错误串）。

    自动发现机制（tools/__init__._discover_tool_classes）按 _is_abstract 跳过本类，
    具体子类必须显式声明 _is_abstract = False 才会被注册。
    """

    _is_abstract = True
    long_running = True
    risk_level = "write"
    # 重复 submit 会创建多个任务，非幂等，上层不得自动重试
    idempotent = False
    category = "jobs"
    # 对应 job_status/job_result 的 kind 取值
    job_kind: str = ""

    def submit(self, **params: Any) -> str:
        """提交任务并立即返回 job_id；业务失败返回 `错误[business]/[internal]:` 串。"""
        raise NotImplementedError

    async def execute(self, **kwargs: Any) -> str:
        try:
            # submit 是同步函数（DB 写 + 池投递），to_thread 避免阻塞事件循环
            result = await asyncio.to_thread(self.submit, **kwargs)
        except Exception as exc:
            logger.error(f"[AsyncJobTool] {self.name} 提交异常: {type(exc).__name__}: {exc}")
            return f"错误[internal]: 提交 {self.name} 任务失败: {type(exc).__name__}: {exc}"
        if result.startswith("错误"):
            return result
        return _dump(
            {
                "job_id": result,
                "kind": self.job_kind,
                "status": "pending",
                "message": (
                    f'任务已提交。用 job_status(kind="{self.job_kind}", job_id) 轮询进度，'
                    "status=success 后用 job_result 取结果。"
                ),
            }
        )


class SubmitBacktestTool(AsyncJobTool):
    """提交回测任务：复用 /api/v1/backtest/run 的创建+调度入口。"""

    _is_abstract = False
    name = "submit_backtest"
    job_kind = "backtest"
    description = (
        "提交回测任务（长任务）：立即返回 job_id，不等待回测完成。"
        '提交后用 job_status(kind="backtest", job_id) 轮询进度，status=success 后用 job_result 取指标摘要。'
    )
    parameters = {
        "type": "object",
        "properties": {
            "strategy_name": {"type": "string", "description": "策略名称，如 SmaCross"},
            "strategy_params": {
                "type": "object",
                "description": '策略参数字典，如 {"n1": 10, "n2": 20}',
                "default": {},
            },
            "instrument_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": '完整标的 ID 列表，如 ["BTCUSDT.BINANCE"]',
            },
            "interval": {"type": "string", "description": "K线周期，如 1h / 1d", "default": "1d"},
            "start_time": {"type": "string", "description": "开始时间，如 2023-01-01 00:00:00"},
            "end_time": {"type": "string", "description": "结束时间，如 2023-12-31 23:59:59"},
            "initial_cash": {"type": "number", "description": "初始资金", "default": 10000.0},
        },
        "required": ["strategy_name", "instrument_ids", "start_time", "end_time"],
    }

    def submit(
        self,
        strategy_name: str,
        instrument_ids: list[str],
        start_time: str,
        end_time: str,
        interval: str = "1d",
        initial_cash: float = 10000.0,
        strategy_params: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> str:
        # 函数内 import：registry 扫描链路保持轻量，见模块 docstring
        from backtest.markets import MarketSelectionError, infer_asset_class
        from backtest.routes import run_backtest
        from backtest.schemas import BacktestConfig, BacktestRunRequest, StrategyConfig
        from instrument_ids import InstrumentId

        try:
            normalized_ids = [str(InstrumentId(value)) for value in instrument_ids]
            venue = InstrumentId(normalized_ids[0]).venue
            request = BacktestRunRequest(
                strategy_config=StrategyConfig(strategy_name=strategy_name, params=dict(strategy_params or {})),
                backtest_config=BacktestConfig(
                    asset_class=infer_asset_class(venue),
                    venue=venue,
                    instrument_ids=normalized_ids,
                    interval=interval,
                    start_time=start_time,
                    end_time=end_time,
                    initial_cash=float(initial_cash),
                ),
            )
        except (ValidationError, ValueError, MarketSelectionError) as exc:
            return f"错误[business]: 回测参数不合法: {exc}"

        try:
            # 直调路由层内部函数：LLM replay 校验、任务落库、进程池/线程分发
            # 全部复用 /api/v1/backtest/run 唯一入口，不复制业务逻辑
            resp = run_backtest(request)
        except HTTPException as exc:
            # 路由层的业务拒绝（缺 replay 记录、作业池满等）detail 已是可读文案
            return f"错误[business]: {exc.detail}"
        task_id = (resp.data or {}).get("task_id")
        if not task_id:
            return "错误[internal]: 回测任务创建成功但未返回 task_id"
        return str(task_id)


class SubmitRlTrainTool(AsyncJobTool):
    """提交 RL 训练任务：复用 rl_task_runner 的任务化训练入口。"""

    _is_abstract = False
    name = "submit_rl_train"
    job_kind = "rl_train"
    description = (
        "提交 RL 模型训练任务（长任务）：立即返回 job_id，不等待训练完成。"
        '提交后用 job_status(kind="rl_train", job_id) 轮询进度，status=success 后用 job_result 取模型路径等结果。'
    )
    parameters = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string", "description": "训练目标交易对，如 BTCUSDT"},
            "interval": {"type": "string", "description": "K线周期，如 1h", "default": "1h"},
            "candle_type": {"type": "string", "description": "行情类型：spot 现货 / future 合约", "default": "spot"},
            "start": {"type": "string", "description": "训练数据开始时间（可选），如 2023-01-01"},
            "end": {"type": "string", "description": "训练数据结束时间（可选），如 2023-12-31"},
            "algorithm": {"type": "string", "description": "训练算法，如 ppo", "default": "ppo"},
            "total_timesteps": {"type": "integer", "description": "训练总步数", "default": 100000},
            "reward_type": {"type": "string", "description": "奖励类型，如 sharpe / pnl", "default": "sharpe"},
            "walk_forward": {"type": "boolean", "description": "是否做 walk-forward OOS 验证", "default": True},
            "wf_splits": {"type": "integer", "description": "walk-forward 折数", "default": 5},
        },
        "required": ["symbol"],
    }

    def submit(
        self,
        symbol: str,
        interval: str = "1h",
        candle_type: str = "spot",
        start: str | None = None,
        end: str | None = None,
        algorithm: str = "ppo",
        total_timesteps: int = 100000,
        reward_type: str = "sharpe",
        walk_forward: bool = True,
        wf_splits: int = 5,
        **kwargs: Any,
    ) -> str:
        # 函数内 import：避免把训练重依赖（SB3/torch 链路）拖进工具发现，见模块 docstring
        from api.rl_routes import TrainRequest, _to_train_config
        from services.rl_task_runner import submit_train_task

        try:
            # 复用 REST /rl/train/async 同款请求模型与映射，参数默认值口径一致
            config = _to_train_config(
                TrainRequest(
                    symbol=symbol,
                    interval=interval,
                    candle_type=candle_type,
                    start=start,
                    end=end,
                    algorithm=algorithm,
                    total_timesteps=int(total_timesteps),
                    reward_type=reward_type,
                    walk_forward=bool(walk_forward),
                    wf_splits=int(wf_splits),
                )
            )
        except ValidationError as exc:
            return f"错误[business]: RL 训练参数不合法: {exc.errors()}"
        except ValueError as exc:
            # RLTrainConfig.__post_init__ 的配置校验（未知 obs_mode / reward term 等）
            return f"错误[business]: {exc}"

        try:
            # 提交即返回 task_id，训练在作业池/后台线程执行
            return submit_train_task(config)
        except ValueError as exc:
            return f"错误[business]: {exc}"


class SubmitArchiveDownloadTool(AsyncJobTool):
    """提交 Binance 归档数据下载任务：复用 collector ArchiveService/task_manager。"""

    _is_abstract = False
    name = "submit_archive_download"
    job_kind = "archive_download"
    description = (
        "提交 Binance 历史归档数据下载任务（长任务）：立即返回 job_id，不等待下载完成。"
        "K线类（markPriceKlines/indexPriceKlines/premiumIndexKlines）必须传 interval。"
        '提交后用 job_status(kind="archive_download", job_id) 轮询进度。'
    )
    parameters = {
        "type": "object",
        "properties": {
            "symbols": {
                "type": "array",
                "items": {"type": "string"},
                "description": '待下载交易对列表，如 ["BTCUSDT"]',
            },
            "kind": {
                "type": "string",
                "enum": [
                    "aggTrades",
                    "trades",
                    "bookDepth",
                    "bookTicker",
                    "markPriceKlines",
                    "indexPriceKlines",
                    "premiumIndexKlines",
                ],
                "description": "归档数据种类",
            },
            "market": {
                "type": "string",
                "enum": ["spot", "um", "cm"],
                "description": "市场：spot 现货 / um U本位合约 / cm 币本位合约",
            },
            "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD，如 2024-01-01"},
            "end_date": {"type": "string", "description": "结束日期 YYYY-MM-DD，如 2024-01-31"},
            "mode": {
                "type": "string",
                "enum": ["inc", "full"],
                "description": "inc=增量 / full=全量",
                "default": "inc",
            },
            "interval": {
                "type": "string",
                "description": "K线类数据必填的周期（1m/3m/5m/15m/30m/1h/2h/1d），其余种类忽略",
            },
        },
        "required": ["symbols", "kind", "market", "start_date", "end_date"],
    }

    def submit(
        self,
        symbols: list[str],
        kind: str,
        market: str,
        start_date: str,
        end_date: str,
        mode: str = "inc",
        interval: str | None = None,
        **kwargs: Any,
    ) -> str:
        # 函数内 import：collector 链路带 websocket/DB 依赖，见模块 docstring
        from collector.config import get_archive_base_dir, get_binance_proxy
        from collector.services.archive_service import ArchiveService
        from exchange.binance.archive.kinds import ArchiveKind, MarketType

        try:
            kind_e = ArchiveKind(kind)
            market_e = MarketType(market)
        except ValueError as exc:
            return f"错误[business]: 非法 kind/market: {exc}"

        svc = ArchiveService(base_dir=get_archive_base_dir(), proxy=get_binance_proxy())
        try:
            # 复用 REST /data/archive/download 同一服务入口；任务由采集 worker 异步执行
            return svc.create_download_task(
                symbols=list(symbols),
                kind=kind_e,
                market=market_e,
                start_date=start_date,
                end_date=end_date,
                mode=mode,
                interval=interval,
            )
        except ValueError as exc:
            # K线类缺 interval / 非法 interval
            return f"错误[business]: {exc}"


# ----------------------------- 任务状态/结果读取 -----------------------------


def _get_backtest_task(job_id: str) -> dict | None:
    """读 backtest_tasks 表行（运行期读 SessionLocal 模块属性，与 agent.core.audit
    同口径，便于单测替换；数据库未初始化时视为任务不存在）。"""
    from collector.db.database import SessionLocal

    if SessionLocal is None or SessionLocal.kw.get("bind") is None:
        return None
    from backtest.models import BacktestTask

    with SessionLocal() as db:
        row = db.get(BacktestTask, job_id)
        return row.to_dict() if row is not None else None


def _get_backtest_result(job_id: str) -> dict | None:
    """回测结果摘要（行内口径：任务级字段 + metrics，不含 trades/fills 大字段）。"""
    from backtest.service import BacktestService

    return BacktestService().get_inline_summary(job_id)


def _get_rl_task_snapshot(job_id: str) -> dict | None:
    """RL 训练任务快照：优先内存任务表；进程重启后回退 async_task_records 影子表。"""
    from services.rl_task_runner import get_task

    task = get_task(job_id)
    if task is not None:
        return task.snapshot()

    from collector.db.database import SessionLocal

    if SessionLocal is None or SessionLocal.kw.get("bind") is None:
        return None
    from common.notifications.inbox_models import AsyncTaskRecord

    with SessionLocal() as db:
        row = (
            db.query(AsyncTaskRecord)
            .filter(AsyncTaskRecord.task_type == "rl_train", AsyncTaskRecord.task_id == job_id)
            .first()
        )
        if row is None:
            return None
        return {"task_id": row.task_id, "status": row.status, "error": row.error, "message": row.name}


def _get_archive_task(job_id: str) -> dict | None:
    """归档下载任务：task_manager 单例（内存优先，miss 自动回源 tasks 表）。"""
    from collector.utils.task_manager import task_manager

    return task_manager.get_task(job_id)


def _read_job_status(kind: str, job_id: str) -> str:
    if kind == "backtest":
        row = _get_backtest_task(job_id)
        if row is None:
            return f"错误[not_found]: backtest 任务不存在: {job_id}"
        return _dump(
            {
                "kind": kind,
                "job_id": job_id,
                "status": _normalize_status(row.get("status")),
                "raw_status": row.get("status"),
                "strategy_name": row.get("strategy_name"),
            }
        )
    if kind == "rl_train":
        snap = _get_rl_task_snapshot(job_id)
        if snap is None:
            return f"错误[not_found]: rl_train 任务不存在: {job_id}"
        return _dump(
            {
                "kind": kind,
                "job_id": job_id,
                "status": _normalize_status(snap.get("status")),
                "raw_status": snap.get("status"),
                "stage": snap.get("stage"),
                "progress": snap.get("progress"),
                "message": snap.get("message"),
                "error": snap.get("error"),
            }
        )
    if kind == "archive_download":
        task = _get_archive_task(job_id)
        if task is None:
            return f"错误[not_found]: archive_download 任务不存在: {job_id}"
        progress = task.get("progress") or {}
        return _dump(
            {
                "kind": kind,
                "job_id": job_id,
                "status": _normalize_status(task.get("status")),
                "raw_status": task.get("status"),
                "progress": progress.get("percentage"),
                "current": progress.get("current"),
                "error": task.get("error_message"),
            }
        )
    return f"错误[invalid_params]: 未知任务类型: {kind}（可选: {JOB_KINDS}）"


def _read_job_result(kind: str, job_id: str) -> str:
    if kind == "backtest":
        row = _get_backtest_task(job_id)
        if row is None:
            return f"错误[not_found]: backtest 任务不存在: {job_id}"
        if _normalize_status(row.get("status")) != "success":
            return f"错误[business]: 回测任务尚未完成（当前状态: {row.get('status')}），请先用 job_status 轮询"
        summary = _get_backtest_result(job_id)
        if summary is None:
            return f"错误[business]: 回测结果不可用（任务文件缺失）: {job_id}"
        return _truncate(_dump(summary))
    if kind == "rl_train":
        snap = _get_rl_task_snapshot(job_id)
        if snap is None:
            return f"错误[not_found]: rl_train 任务不存在: {job_id}"
        status = _normalize_status(snap.get("status"))
        if status != "success":
            reason = snap.get("error") or snap.get("message") or ""
            suffix = f": {reason}" if reason else ""
            return f"错误[business]: RL 训练任务未成功（当前状态: {snap.get('status')}）{suffix}"
        return _truncate(
            _dump(
                {
                    "task_id": job_id,
                    "status": snap.get("status"),
                    "model_path": snap.get("model_path"),
                    "meta_path": snap.get("meta_path"),
                    "message": snap.get("message"),
                    "elapsed_ms": snap.get("elapsed_ms"),
                }
            )
        )
    if kind == "archive_download":
        task = _get_archive_task(job_id)
        if task is None:
            return f"错误[not_found]: archive_download 任务不存在: {job_id}"
        if _normalize_status(task.get("status")) != "success":
            return f"错误[business]: 归档下载任务尚未完成（当前状态: {task.get('status')}），请先用 job_status 轮询"
        return _truncate(
            _dump(
                {
                    "task_id": job_id,
                    "status": task.get("status"),
                    "task_type": task.get("task_type"),
                    "params": task.get("params"),
                    "progress": task.get("progress"),
                }
            )
        )
    return f"错误[invalid_params]: 未知任务类型: {kind}（可选: {JOB_KINDS}）"


class JobStatusTool(Tool):
    """查询长任务状态（只读轮询）。"""

    name = "job_status"
    risk_level = "read"
    category = "jobs"
    description = (
        "查询长任务当前状态（只读）。kind ∈ backtest|rl_train|archive_download，"
        "job_id 为对应 submit_* 工具返回的任务 ID。返回归一化 status（pending/running/success/failed/cancelled）与进度信息。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": JOB_KINDS, "description": "任务类型"},
            "job_id": {"type": "string", "description": "submit_* 工具返回的任务 ID"},
        },
        "required": ["kind", "job_id"],
    }

    async def execute(self, kind: str, job_id: str, **kwargs: Any) -> str:
        try:
            # DB 查询走 to_thread，不阻塞事件循环
            return await asyncio.to_thread(_read_job_status, kind, job_id)
        except Exception as exc:
            logger.error(f"[JobStatusTool] 查询失败 kind={kind} job_id={job_id}: {type(exc).__name__}: {exc}")
            return f"错误[internal]: 查询任务状态失败: {type(exc).__name__}: {exc}"


class JobResultTool(Tool):
    """获取长任务结果（只读，任务完成后调用）。"""

    name = "job_result"
    risk_level = "read"
    category = "jobs"
    description = (
        "获取长任务完成后的结果 JSON（只读，status=success 后调用；未完成返回业务错误）。"
        "kind ∈ backtest|rl_train|archive_download。结果超过 4000 字符会截断并标注。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": JOB_KINDS, "description": "任务类型"},
            "job_id": {"type": "string", "description": "submit_* 工具返回的任务 ID"},
        },
        "required": ["kind", "job_id"],
    }

    async def execute(self, kind: str, job_id: str, **kwargs: Any) -> str:
        try:
            return await asyncio.to_thread(_read_job_result, kind, job_id)
        except Exception as exc:
            logger.error(f"[JobResultTool] 查询失败 kind={kind} job_id={job_id}: {type(exc).__name__}: {exc}")
            return f"错误[internal]: 查询任务结果失败: {type(exc).__name__}: {exc}"
