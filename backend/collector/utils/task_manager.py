# 任务管理器，用于管理下载任务和进度追踪

import asyncio
import json
import threading
import time
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from utils.logger import LogType, get_logger

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)
from collector.db.models import Task
from common.notifications.task_notices import (
    TASK_STATUS_FAILED,
    TASK_STATUS_INTERRUPTED,
    TASK_STATUS_SUCCEEDED,
    notify_task_event,
)
from websocket.manager import manager


class TaskStatus(StrEnum):
    """任务状态枚举"""

    PENDING = "pending"  # 等待中
    RUNNING = "running"  # 运行中
    COMPLETED = "completed"  # 已完成
    FAILED = "failed"  # 失败


# 通知详情行的用户可读中文名（与前端 DATA_KIND_LABEL 同口径）：内部类型标识
# （download_crypto / archive_*）直接给用户看不懂，发通知前先翻译
_DATA_TYPE_LABELS = {
    "kline": "K线数据",
    "aggTrades": "归集交易",
    "trades": "逐笔交易",
    "bookDepth": "深度快照",
    "bookTicker": "最优挂单",
    "markPriceKlines": "标记价格K线",
    "indexPriceKlines": "指数价格K线",
    "premiumIndexKlines": "溢价指数K线",
    "fundingRate": "资金费率",
    "openInterest": "持仓量",
}
_ARCHIVE_TASK_LABELS = {
    "archive_agg_trades": "归集交易下载",
    "archive_trades": "逐笔交易下载",
    "archive_book_depth": "深度快照下载",
    "archive_book_ticker": "最优挂单下载",
    "archive_mark_klines": "标记价格K线下载",
    "archive_index_klines": "指数价格K线下载",
    "archive_premium_klines": "溢价指数K线下载",
}
_MARKET_LABELS = {
    "spot": "现货",
    "um": "U本位合约",
    "cm": "币本位合约",
    "cffex_if": "中金所股指期货",
    "cn_futures": "商品期货",
    "cn_a": "A 股",
    "us": "美股",
}


def _describe_task(task_type: str, params: dict[str, Any]) -> str:
    """把任务类型 + params 拼成通知详情行

    例：「K线数据 · BTCUSDT ETHUSDT · 现货 · 1h · 2025-11-01 → 2025-11-30」。
    标的超过 3 个收敛为「前 3 个 + 等 N 个标的」，避免通知渲染成超长串。
    params 缺失时退化为纯类型名，保证 content 可读（不再裸显内部标识）。
    """
    if task_type == "download_us":
        # 美股采集固定 qfq 日线 + 全历史覆盖，通知行直接用可读标签，不暴露内部类型名
        label = "美股日线（qfq 前复权）"
        interval_text = "1d"
    elif task_type == "download_futures":
        # 六所期货：交易所官方结算价口径（DCE 新浪兜底），不暴露内部类型名
        label = "期货日线（交易所结算价）"
        interval_text = "1d"
    elif task_type == "download_stock":
        label = "股票日线（不复权）"
        interval_text = "1d"
    elif task_type == "download_crypto":
        label = _DATA_TYPE_LABELS.get(params.get("data_type", "kline"), "K线数据")
        # download_crypto 的 interval 是 list（['1m','5m']）；旧记录可能是字符串
        intervals = params.get("interval") or []
        interval_text = "/".join(map(str, intervals)) if isinstance(intervals, list) else str(intervals)
    else:
        label = _ARCHIVE_TASK_LABELS.get(task_type, task_type or "数据采集任务")
        interval_text = str(params.get("interval") or "")

    parts = [label]
    symbols = params.get("symbols") or []
    if symbols:
        if len(symbols) <= 3:
            parts.append(" ".join(symbols))
        else:
            parts.append(f"{' '.join(symbols[:3])} 等 {len(symbols)} 个标的")
    market = params.get("market")
    # 美股任务的 label 已含市场语义，不再追加裸 market 码
    if market and task_type != "download_us":
        parts.append(_MARKET_LABELS.get(market, market))
    if interval_text:
        parts.append(interval_text)
    start = params.get("start_date") or params.get("start")
    end = params.get("end_date") or params.get("end")
    if start and end:
        parts.append(f"{str(start)[:10]} → {str(end)[:10]}")
    return " · ".join(parts)


def _collector_display(task_type: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """把任务 params 收敛为语言中立的 display 载荷（前端按界面语言渲染详情）

    全部为机器值 / 原文透传，不做任何翻译或拼装（拼接与截断由前端按语言
    完成）；未知任务类型返回 None，前端回退 content 中文详情。
    """
    common = {
        "symbols": params.get("symbols"),
        "market": params.get("market"),
        "start": params.get("start_date") or params.get("start"),
        "end": params.get("end_date") or params.get("end"),
    }
    if task_type in ("download_crypto", "download_us"):
        return {
            "key": "notifications.collector_task.detail.kline",
            "params": {
                "data_type": params.get("data_type", "kline"),
                "interval": params.get("interval"),
                **common,
            },
        }
    if task_type in _ARCHIVE_TASK_LABELS:
        return {
            "key": "notifications.collector_task.detail.archive",
            "params": {"archive_type": task_type, "interval": params.get("interval"), **common},
        }
    return None


def _notify_terminal(task: dict[str, Any], status: str, *, error: str | None = None) -> None:
    """采集任务终态唯一通知出口；complete_task/fail_task 各调一次

    双轨内容：content 仍由 _describe_task 拼中文详情（企微/飞书外发与
    display 缺失回退共用），display 是新增的语言中立渲染载荷。
    """
    params = task.get("params") or {}
    notify_task_event(
        "collector_task",
        task["task_id"],
        status,
        name=_describe_task(task.get("task_type", ""), params),
        error=error,
        display=_collector_display(task.get("task_type", ""), params),
    )


class TaskManager:
    """任务管理器，用于管理下载任务和进度追踪

    实现单例模式，确保全局只有一个任务管理器实例
    同时更新内存和数据库
    """

    _instance = None
    # update_progress 内含 DB 写与 WS 广播；下载链路并发化后会出现多线程调用
    _progress_lock = threading.Lock()
    # 取消请求集合的读写锁（与 _progress_lock 分开，避免进度写入被取消检查阻塞）
    _cancel_lock = threading.Lock()

    def __new__(cls):
        """创建单例实例

        Returns:
            TaskManager: 任务管理器实例
        """
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._tasks = {}
            cls._instance._loaded = False  # 添加加载标志
            cls._instance._cancel_requests = set()
        return cls._instance

    def __init__(self):
        """初始化任务管理器"""
        if not hasattr(self, "_tasks"):
            self._tasks = {}
            self._loaded = False
        if not hasattr(self, "_cancel_requests"):
            self._cancel_requests: set[str] = set()

    def init(self):
        """初始化任务管理器，从数据库加载任务

        应用启动后调用此方法，确保数据库表已创建
        """
        if not self._loaded:
            self._load_tasks_from_db()
            self._loaded = True

    def _load_tasks_from_db(self):
        """从数据库加载任务数据

        当表不存在时，只记录警告而不抛出异常
        """
        try:
            from ..db.models import TaskBusiness

            # 从数据库获取所有任务
            tasks_from_db = TaskBusiness.get_all()

            # 更新内存中的任务字典
            self._tasks.update(tasks_from_db)

            logger.info(f"从数据库加载了 {len(tasks_from_db)} 个任务")
        except Exception as e:
            # 当表不存在时，只记录警告而不抛出异常
            logger.warning(f"从数据库加载任务失败: {e}")
            # 不抛出异常，允许应用继续运行
            logger.debug(f"加载任务失败详情: {e}")

    def create_task(self, task_type: str, **kwargs) -> str:
        """创建新任务

        Args:
            task_type: 任务类型，如"crypto_download"
            **kwargs: 任务参数

        Returns:
            str: 任务ID
        """
        # 生成唯一任务ID
        task_id = str(uuid.uuid4())

        # 创建任务信息
        task_info = {
            "task_id": task_id,
            "task_type": task_type,
            "status": TaskStatus.PENDING,
            "progress": {
                "total": 0,
                "completed": 0,
                "failed": 0,
                "current": "",
                "percentage": 0,
            },
            "params": kwargs,
            "start_time": None,
            "end_time": None,
            "error_message": None,
        }

        # 添加到任务字典
        self._tasks[task_id] = task_info

        # 保存到数据库
        try:
            from ..db.models import TaskBusiness

            TaskBusiness.create(task_id, task_type, kwargs)
        except Exception as e:
            logger.error(f"保存任务到数据库失败: task_id={task_id}, error={e}")

        logger.info(f"创建新任务: {task_id}, 类型: {task_type}")

        return task_id

    def start_task(self, task_id: str) -> bool:
        """开始任务

        Args:
            task_id: 任务ID

        Returns:
            bool: 成功返回True，失败返回False
        """
        if task_id not in self._tasks:
            logger.error(f"任务不存在: {task_id}")
            return False

        # 更新内存中的任务状态
        self._tasks[task_id]["status"] = TaskStatus.RUNNING
        self._tasks[task_id]["start_time"] = datetime.now()

        # 更新数据库中的任务状态
        try:
            from ..db.models import TaskBusiness

            TaskBusiness.start(task_id)
        except Exception as e:
            logger.error(f"更新数据库任务状态失败: task_id={task_id}, error={e}")

        logger.info(f"开始任务: {task_id}")
        return True

    def update_progress(
        self,
        task_id: str,
        current: str,
        completed: int,
        total: int,
        failed: int = 0,
        status: str = "",
        symbol_progress: float | None = None,
        is_per_symbol: bool = False,
        interval: str = "",
        detail: bool = True,
    ) -> bool:
        """更新任务进度 - 只推送单个任务进度，不计算总体进度

        Args:
            task_id: 任务ID
            current: 当前正在处理的项目（货币对名称）
            completed: 已完成的项目数
            total: 总项目数
            failed: 失败的项目数，默认为0
            status: 详细的状态描述，例如"Downloaded 2025-11-01"
            symbol_progress: 该货币对的独立进度百分比（0-100）
            is_per_symbol: 是否为按货币对进度
            interval: 时间周期（如 "15m", "1h"）
            detail: 是否写入子任务明细。阶段性哨兵状态（如"正在下载 15m"、"完成"）
                不是真实的货币对子任务，传 False 只更新任务表和任务级状态，
                避免在明细里出现 "15m/完成" 这类伪子任务行

        Returns:
            bool: 成功返回True，失败返回False
        """
        # 整体串行：进度计算、内存更新、DB 写、WS 广播不是原子操作，
        # 并发交错会导致进度回退/明细行错乱
        with self._progress_lock:
            if task_id not in self._tasks:
                logger.error(f"任务不存在: {task_id}")
                return False

            # 计算进度百分比，确保不超过100%
            if symbol_progress is not None:
                percentage = min(100, max(0, float(symbol_progress)))
            else:
                percentage = 0.0
                if total > 0:
                    percentage = min(100.0, float((completed + failed) / total * 100))

            symbol = current
            # detail=False 的哨兵更新不产生子任务键：前端按 task_key 累计明细行，
            # 空键的推送只会更新任务级状态行，不会变成一条伪子任务
            task_key = f"{interval}:{symbol}" if (detail and interval) else (symbol if detail else "")

            # 保留完整的进度信息（包含统计字段）
            progress_info = {
                "symbol": symbol,
                "interval": interval,
                "task_key": task_key,
                "percentage": percentage,
                "status": status,
                # 新增：统计字段，用于显示任务完成情况
                "completed": completed,
                "total": total,
                "failed": failed,
            }

            self._tasks[task_id]["progress"] = progress_info

            # 更新数据库中的进度信息
            try:
                from ..db.models import TaskBusiness, TaskDetailBusiness

                TaskBusiness.update_progress(task_id, current, completed, total, failed, status)
                # 更新任务明细表（哨兵状态不写入明细）
                if detail:
                    TaskDetailBusiness.upsert(
                        task_id=task_id,
                        symbol=symbol,
                        interval=interval,
                        percentage=percentage,
                        completed=completed,
                        total=total,
                        failed=failed,
                        status_text=status,
                    )
            except Exception as e:
                logger.error(f"更新数据库任务进度失败: task_id={task_id}, error={e}")

            # 通过WebSocket推送进度更新 - 使用与 complete_task 相同的方式
            try:
                # 检查消息队列是否已初始化（命令行模式下可能未初始化）
                if not manager.message_queue:
                    logger.debug(f"WebSocket未连接，跳过进度推送: task_id={task_id}, 进度={percentage}%")
                    return True

                # 推送进度更新
                message = {
                    "type": "task:progress",
                    "id": f"progress_{task_id}_{int(time.time() * 1000)}",
                    "timestamp": int(time.time() * 1000),
                    "data": {"task_id": task_id, "progress": progress_info},
                }

                # 在任何线程中执行异步操作（与 complete_task/fail_task 相同的方式）
                try:
                    loop = asyncio.get_event_loop()
                    if loop.is_running():
                        loop.create_task(manager.queue_message(message, topic="task:progress"))
                    else:
                        loop.run_until_complete(manager.queue_message(message, topic="task:progress"))
                except RuntimeError:
                    asyncio.run(manager.queue_message(message, topic="task:progress"))
            except Exception as e:
                logger.error(f"WebSocket推送进度失败: {e}")

            logger.debug(f"更新任务进度: {task_id}, 当前: {current}, 进度: {percentage}%, 状态: {status}")
            return True

    def complete_task(self, task_id: str) -> bool:
        """完成任务

        Args:
            task_id: 任务ID

        Returns:
            bool: 成功返回True，失败返回False
        """
        if task_id not in self._tasks:
            logger.error(f"任务不存在: {task_id}")
            return False

        # 更新内存中的任务状态
        self._tasks[task_id]["status"] = TaskStatus.COMPLETED
        self._tasks[task_id]["end_time"] = datetime.now()
        self._clear_cancel(task_id)

        # 计算总体统计信息
        total_completed = 0
        total_failed = 0
        total_tasks = 0

        # 将所有子任务进度更新为100%
        try:
            if "symbols_progress" in self._tasks[task_id]:
                for task_key, progress_info in self._tasks[task_id]["symbols_progress"].items():
                    # 更新内存中的进度
                    self._tasks[task_id]["symbols_progress"][task_key]["percentage"] = 100.0
                    self._tasks[task_id]["symbols_progress"][task_key]["status"] = "completed"

                    # 累加统计信息
                    total_completed += progress_info.get("completed", 0)
                    total_failed += progress_info.get("failed", 0)
                    total_tasks += progress_info.get("total", 0)

                    # 更新数据库中的进度
                    from ..db.models import TaskDetailBusiness

                    TaskDetailBusiness.upsert(
                        task_id=task_id,
                        symbol=progress_info["symbol"],
                        interval=progress_info["interval"],
                        percentage=100.0,
                        completed=progress_info.get("total", 0),
                        total=progress_info.get("total", 0),
                        failed=progress_info.get("failed", 0),
                        status_text="completed",
                    )

                    # 推送每个子任务的完成进度
                    progress_info = {
                        "symbol": progress_info["symbol"],
                        "interval": progress_info["interval"],
                        "task_key": task_key,
                        "percentage": 100.0,
                        "status": "completed",
                    }

                    # 检查消息队列是否已初始化（命令行模式下可能未初始化）
                    if manager.message_queue:
                        message = {
                            "type": "task:progress",
                            "id": f"progress_{task_id}_{int(time.time() * 1000)}",
                            "timestamp": int(time.time() * 1000),
                            "data": {"task_id": task_id, "progress": progress_info},
                        }
                        try:
                            loop = asyncio.get_event_loop()
                            if loop.is_running():
                                loop.create_task(manager.queue_message(message, topic="task:progress"))
                            else:
                                loop.run_until_complete(manager.queue_message(message, topic="task:progress"))
                        except Exception as e:
                            logger.warning(f"推送子任务完成进度失败: {e}")

                logger.info(
                    f"已将所有子任务进度更新为100%: task_id={task_id}, 子任务数={len(self._tasks[task_id]['symbols_progress'])}"
                )

                # 更新总体进度统计
                if "progress" not in self._tasks[task_id]:
                    self._tasks[task_id]["progress"] = {}
                self._tasks[task_id]["progress"]["completed"] = total_completed
                self._tasks[task_id]["progress"]["failed"] = total_failed
                self._tasks[task_id]["progress"]["total"] = total_tasks

        except Exception as e:
            logger.error(f"更新子任务进度失败: task_id={task_id}, error={e}")

        # 更新数据库中的任务状态
        try:
            from ..db.models import TaskBusiness

            TaskBusiness.complete(task_id)
        except Exception as e:
            logger.error(f"更新数据库任务状态失败: task_id={task_id}, error={e}")

        # 终态通知（WS 未连接的提前 return 在其后，不影响本挂钩）
        _notify_terminal(self._tasks[task_id], TASK_STATUS_SUCCEEDED)

        # 通过WebSocket推送状态更新
        try:
            # 检查消息队列是否已初始化（命令行模式下可能未初始化）
            if not manager.message_queue:
                logger.debug(f"WebSocket未连接，跳过状态推送: task_id={task_id}, 状态=completed")
                return True

            # 推送状态更新
            message = {
                "type": "task:status",
                "id": f"status_{task_id}_{int(time.time() * 1000)}",
                "timestamp": int(time.time() * 1000),
                "data": {
                    "task_id": task_id,
                    "status": TaskStatus.COMPLETED,
                    "end_time": self._tasks[task_id]["end_time"],
                },
            }

            # 在任何线程中执行异步操作
            try:
                # 尝试获取当前事件循环
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    # 在运行的事件循环中执行
                    loop.create_task(manager.queue_message(message, topic="task:status"))
                else:
                    # 事件循环存在但未运行，运行直到完成
                    loop.run_until_complete(manager.queue_message(message, topic="task:status"))
            except RuntimeError:
                # 没有当前事件循环，使用run_coroutine_threadsafe
                # 创建新的事件循环并运行
                asyncio.run(manager.queue_message(message, topic="task:status"))
        except Exception as e:
            logger.debug(f"WebSocket推送失败: {e}")

        logger.info(f"任务完成: {task_id}")
        return True

    def fail_task(self, task_id: str, error_message: str) -> bool:
        """标记任务失败

        Args:
            task_id: 任务ID
            error_message: 错误信息

        Returns:
            bool: 成功返回True，失败返回False
        """
        if task_id not in self._tasks:
            logger.error(f"任务不存在: {task_id}")
            return False

        # 更新内存中的任务状态
        self._tasks[task_id]["status"] = TaskStatus.FAILED
        self._tasks[task_id]["end_time"] = datetime.now()
        self._tasks[task_id]["error_message"] = error_message
        self._clear_cancel(task_id)

        # 更新数据库中的任务状态
        try:
            from ..db.models import TaskBusiness

            TaskBusiness.fail(task_id, error_message)
        except Exception as e:
            logger.error(f"更新数据库任务状态失败: task_id={task_id}, error={e}")

        _notify_terminal(
            self._tasks[task_id],
            TASK_STATUS_FAILED,
            error=error_message,
        )

        # 通过WebSocket推送状态更新
        try:
            # 检查消息队列是否已初始化（命令行模式下可能未初始化）
            if not manager.message_queue:
                logger.debug(f"WebSocket未连接，跳过状态推送: task_id={task_id}, 状态=failed")
                return True

            # 推送状态更新
            message = {
                "type": "task:status",
                "id": f"status_{task_id}_{int(time.time() * 1000)}",
                "timestamp": int(time.time() * 1000),
                "data": {
                    "task_id": task_id,
                    "status": TaskStatus.FAILED,
                    "end_time": self._tasks[task_id]["end_time"],
                    "error_message": error_message,
                },
            }

            # 在任何线程中执行异步操作
            try:
                # 尝试获取当前事件循环
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    # 在运行的事件循环中执行
                    loop.create_task(manager.queue_message(message, topic="task:status"))
                else:
                    # 事件循环存在但未运行，运行直到完成
                    loop.run_until_complete(manager.queue_message(message, topic="task:status"))
            except RuntimeError:
                # 没有当前事件循环，使用run_coroutine_threadsafe
                # 创建新的事件循环并运行
                asyncio.run(manager.queue_message(message, topic="task:status"))
        except Exception as e:
            logger.debug(f"WebSocket推送失败: {e}")

        logger.error(f"任务失败: {task_id}, 错误信息: {error_message}")
        return True

    def request_cancel(self, task_id: str) -> bool:
        """登记取消请求（协作式停止）：任务不存在返回 False。

        只置内存标志，由任务循环在每个标的开始前检查并自行收口，
        不直接改任务状态，避免与执行线程的进度写入互相覆盖。
        """
        if task_id not in self._tasks:
            return False
        with self._cancel_lock:
            self._cancel_requests.add(task_id)
        logger.info(f"收到任务取消请求: {task_id}")
        return True

    def is_cancelled(self, task_id: str) -> bool:
        """任务是否已被请求取消（任务循环每步检查一次）。"""
        with self._cancel_lock:
            return task_id in self._cancel_requests

    def _clear_cancel(self, task_id: str) -> None:
        """任务终态/删除时清掉取消标记，防止集合无限增长。"""
        with self._cancel_lock:
            self._cancel_requests.discard(task_id)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """获取任务信息

        Args:
            task_id: 任务ID

        Returns:
            Optional[Dict[str, Any]]: 任务信息，如果任务不存在则返回None
        """
        # 先从内存获取
        task = self._tasks.get(task_id)

        if not task:
            # 内存中没有，从数据库获取
            try:
                from ..db.models import TaskBusiness

                task = TaskBusiness.get(task_id)
                if task:
                    # 更新内存
                    self._tasks[task_id] = task
            except Exception as e:
                logger.error(f"从数据库获取任务失败: task_id={task_id}, error={e}")

        # 确保进度信息中包含status字段
        if task and "progress" in task and "status" not in task["progress"]:
            # 如果progress字典中没有status字段，添加它
            task["progress"]["status"] = task["progress"].get("current", "")

        return task

    def get_all_tasks(self) -> dict[str, Any]:
        """获取所有任务信息

        Returns:
            Dict[str, Any]: 所有任务信息
        """
        # 确保任务已加载
        if not self._loaded:
            self._load_tasks_from_db()
            self._loaded = True
        # 先从数据库更新最新任务
        try:
            self._load_tasks_from_db()
        except Exception as e:
            logger.warning(f"更新任务列表失败: {e}")
            # 继续返回内存中的任务列表，不影响应用运行

        # 确保所有任务的进度信息中包含status字段
        for task in self._tasks.values():
            if "progress" in task and "status" not in task["progress"]:
                # 如果progress字典中没有status字段，添加它
                task["progress"]["status"] = task["progress"].get("current", "")

        return self._tasks

    def delete_task(self, task_id: str) -> bool:
        """删除任务

        Args:
            task_id: 任务ID

        Returns:
            bool: 成功返回True，失败返回False
        """
        if task_id not in self._tasks:
            logger.error(f"任务不存在: {task_id}")
            return False

        # 从内存中删除
        del self._tasks[task_id]
        self._clear_cancel(task_id)

        # 从数据库中删除
        try:
            Task.delete(task_id)
        except Exception as e:
            logger.error(f"从数据库删除任务失败: task_id={task_id}, error={e}")

        logger.info(f"删除任务: {task_id}")
        return True


# 创建全局任务管理器实例
task_manager = TaskManager()


def _collector_db_session():
    """采集任务库 session 工厂（补偿扫描用；测试注入内存库工厂）"""
    from collector.db.database import SessionLocal, init_database_config

    init_database_config()
    return SessionLocal()


def compensate_interrupted_tasks() -> int:
    """重启补偿：tasks 表残留 pending/running 的行置 failed 并补发中断通知

    采集链路无租约（单进程内存 dict 驱动），重启即中断。
    业务表没有 interrupted 状态值，落库置 failed 避免前端枚举失配；
    通知级别用 INTERRUPTED（warning，见 Hub 的 level 映射）。
    """
    try:
        db = _collector_db_session()
        try:
            rows = db.query(Task).filter(Task.status.in_(("pending", "running"))).all()
            # params 落库为 JSON 字符串；事务内只读原文不解析（解析挪到事务外
            # 循环，统一走 _notify_terminal 出口发通知），损坏的 JSON 退回空 dict，
            # 通知退化为纯类型名
            stale = [(r.task_id, r.task_type, r.params) for r in rows]
            for row in rows:
                row.status = "failed"
                row.error_message = "服务重启，任务被中断"
                row.end_time = datetime.now(UTC)
            db.commit()
        finally:
            db.close()
    except Exception:
        logger.exception("[采集] 启动补偿扫描失败")
        return 0
    for task_id, task_type, params_raw in stale:
        try:
            params = json.loads(params_raw) if params_raw else {}
        except TypeError, ValueError:
            params = {}
        _notify_terminal(
            {"task_id": task_id, "task_type": task_type or "", "params": params},
            TASK_STATUS_INTERRUPTED,
            error="服务重启，任务被中断",
        )
    return len(stale)
