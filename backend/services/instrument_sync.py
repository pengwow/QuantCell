"""
标的目录同步服务模块

提供标的目录同步的管理功能，包括：
- 主动同步与定时同步协调（crypto / stock:cn_a / stock:us / futures 统一入口，per-target 状态隔离）
- 数据完整性检查（按资产类别查各自的标的表，stock 再按市场拆）
- 错误重试和告警机制
"""

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any

from utils.logger import LogType, get_logger

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)
from collector.db.database import SessionLocal, init_database_config
from collector.db.models import CryptoInstrument, FuturesInstrument, StockInstrument
from collector.services.data_service import sync_crypto_symbols
from collector.services.futures_sync import sync_futures
from collector.services.stock_sync import sync_stock
from market.us.share import US_VENUES

if TYPE_CHECKING:
    from apscheduler.schedulers.background import BackgroundScheduler

#: 统一分发入口支持的资产类别（API 参数取值集合）
ASSET_CLASSES: tuple[str, ...] = ("crypto", "stock", "futures")

#: stock 资产支持的市场（与 API 的 market 参数取值一致）
STOCK_MARKETS: tuple[str, ...] = ("cn_a", "us")

#: 同步目标键：asset_class[:market]。stock 按市场隔离状态（两个市场源/表/退市口径都不同），
#: crypto / futures 没有 market 段
SYNC_TARGETS: tuple[str, ...] = ("crypto", "stock:cn_a", "stock:us", "futures")

#: asset_class → 标的物理表模型（check_symbols_exist 按类查表）
_MODELS = {"crypto": CryptoInstrument, "stock": StockInstrument, "futures": FuturesInstrument}


def resolve_target(asset_class: str, market: str | None = None) -> str:
    """asset_class + market → 同步目标键；非 stock 传 market 直接拒绝（不给假参数）。"""
    if asset_class not in ASSET_CLASSES:
        raise ValueError(f"未知资产类别: {asset_class!r}（可选 {', '.join(ASSET_CLASSES)}）")
    if asset_class != "stock":
        if market:
            raise ValueError(f"{asset_class} 不支持 market 参数: {market!r}")
        return asset_class
    resolved = market or "cn_a"  # 缺省沿用 A 股口径，与 /data/instruments 默认一致
    if resolved not in STOCK_MARKETS:
        raise ValueError(f"未知股票市场: {resolved!r}（可选 {', '.join(STOCK_MARKETS)}）")
    return f"stock:{resolved}"


class SyncStatus(Enum):
    """同步状态枚举"""

    IDLE = "idle"  # 空闲状态
    RUNNING = "running"  # 正在同步
    FAILED = "failed"  # 同步失败
    SUCCESS = "success"  # 同步成功


@dataclass
class _AssetSyncState:
    """单个同步目标的状态（per-target 隔离，如 stock:cn_a 与 stock:us 互不阻塞）。"""

    status: SyncStatus = SyncStatus.IDLE
    consecutive_failures: int = 0
    last_sync_time: datetime | None = None


class InstrumentSyncManager:
    """标的目录同步管理器（SYNC_TARGETS 统一入口）

    状态按目标键隔离：任一目标同步中不阻塞其他目标触发；
    同一目标重复触发直接拒绝，避免并发写同一张表/同一个市场。
    """

    def __init__(self):
        self._states: dict[str, _AssetSyncState] = {target: _AssetSyncState() for target in SYNC_TARGETS}
        self._locks: dict[str, threading.Lock] = {target: threading.Lock() for target in SYNC_TARGETS}
        self._max_retries = 3
        self._scheduler: BackgroundScheduler | None = None
        # 定时任务 pause/resume 引用计数：异类同步可能同时 pause，
        # 只有计数归零（最后一个同步结束）才真正 resume，防止先完成者提前唤醒定时任务
        self._pause_count = 0
        self._pause_count_lock = threading.Lock()
        self._proxy_config = {
            "enabled": False,
            "url": "",
            "username": "",
            "password": "",
        }

    def _state(self, target: str) -> _AssetSyncState:
        state = self._states.get(target)
        if state is None:
            raise ValueError(f"未知同步目标: {target}，可选 {', '.join(SYNC_TARGETS)}")
        return state

    def status(self, target: str) -> SyncStatus:
        """获取某同步目标的同步状态"""
        state = self._state(target)  # 先校验取值，非法目标抛 ValueError 而非 KeyError
        with self._locks[target]:
            return state.status

    def is_syncing(self, target: str) -> bool:
        """检查某同步目标是否正在同步"""
        state = self._state(target)
        with self._locks[target]:
            return state.status == SyncStatus.RUNNING

    def consecutive_failures(self, target: str) -> int:
        """获取某同步目标的连续失败次数"""
        state = self._state(target)
        with self._locks[target]:
            return state.consecutive_failures

    def last_sync_time(self, target: str) -> datetime | None:
        """获取某同步目标的最后同步时间"""
        state = self._state(target)
        with self._locks[target]:
            return state.last_sync_time

    def set_scheduler(self, scheduler: BackgroundScheduler):
        """设置调度器引用"""
        self._scheduler = scheduler

    def set_proxy_config(self, enabled: bool, url: str, username: str, password: str):
        """设置代理配置"""
        self._proxy_config = {
            "enabled": enabled,
            "url": url,
            "username": username,
            "password": password,
        }
        logger.info(f"代理配置已设置: enabled={enabled}, url={url}")

    def _pause_scheduled_sync(self) -> bool:
        """暂停即将执行的定时同步任务

        Returns:
            bool: 是否成功暂停
        """
        if not self._scheduler:
            return False

        try:
            # 获取同步任务
            job = self._scheduler.get_job("sync_instruments")
            if job and job.next_run_time:
                # 计算距离下次执行的时间
                # 使用带时区的当前时间进行比较
                now_aware = datetime.now(UTC)
                time_until_next = (job.next_run_time - now_aware).total_seconds()
                # 如果下次执行在5分钟内，暂停该任务
                if time_until_next < 300:
                    logger.info(f"暂停定时同步任务，距离下次执行还有 {time_until_next:.0f} 秒")
                    job.pause()
                    # 只有真正 pause 成功才计入引用计数，与 perform_sync 的 `if paused:` 配对
                    with self._pause_count_lock:
                        self._pause_count += 1
                    return True
        except Exception as e:
            logger.error(f"暂停定时同步任务失败: {e}")
        return False

    def _resume_scheduled_sync(self):
        """恢复定时同步任务（引用计数归零时才真正 resume）"""
        if not self._scheduler:
            return

        # 异类同步还在进行时只减计数不 resume，等最后一个调用方恢复
        with self._pause_count_lock:
            if self._pause_count == 0:
                return
            self._pause_count -= 1
            if self._pause_count > 0:
                return

        try:
            job = self._scheduler.get_job("sync_instruments")
            if job:
                job.resume()
                logger.info("恢复定时同步任务")
        except Exception as e:
            logger.error(f"恢复定时同步任务失败: {e}")

    def _send_alert(self, message: str):
        """发送系统告警通知

        Args:
            message: 告警消息内容
        """
        logger.error(f"【系统告警】{message}")
        # TODO: 可以在这里添加更多告警方式，如邮件、Webhook等

    def check_symbols_exist(self, target: str = "crypto") -> bool:
        """检查某同步目标的标的数据是否存在（默认 crypto 保持健康检查口径）。

        stock 按市场拆：stock:us 只数 XNYS/XNAS 行，stock:cn_a 数其余（沪/深/北）行。
        """
        self._state(target)  # 先校验取值
        asset_class, _, market = target.partition(":")
        model = _MODELS[asset_class]
        try:
            init_database_config()
            db = SessionLocal()
            try:
                query = db.query(model).filter(model.status == "active")
                if asset_class == "stock":
                    if market == "us":
                        query = query.filter(model.venue.in_(US_VENUES))
                    else:
                        query = query.filter(model.venue.notin_(US_VENUES))
                count = query.count()
                # debug 级：/sync-status 与 /health 会高频轮询，info 会刷屏
                logger.debug(f"{target} 当前有效标的数量: {count}")
                return count > 0
            finally:
                db.close()
        except Exception as e:
            logger.error(f"检查 {target} 标的数据存在性失败: {e}")
            return False

    def perform_sync(self, target: str) -> dict[str, Any]:
        """执行同步操作（带重试）；target 为 SYNC_TARGETS 之一。"""
        state = self._state(target)  # 先校验取值，非法目标立即抛错
        lock = self._locks[target]
        with lock:
            if state.status == SyncStatus.RUNNING:
                logger.warning(f"{target} 同步任务已在运行中，跳过本次请求")
                return {"success": False, "message": f"{target} 同步任务已在运行中"}
            state.status = SyncStatus.RUNNING

        # 暂停即将执行的定时同步任务（避免与手动同步打架）
        paused = self._pause_scheduled_sync()
        try:
            result = self._do_sync_with_retry(target)
            with lock:
                if result.get("success"):
                    state.status = SyncStatus.SUCCESS
                    state.consecutive_failures = 0
                    state.last_sync_time = datetime.now(UTC)
                else:
                    state.status = SyncStatus.FAILED
                    state.consecutive_failures += 1
                    if state.consecutive_failures >= 3:
                        self._send_alert(
                            f"{target} 标的同步连续失败 {state.consecutive_failures} 次，"
                            f"最后错误: {result.get('message', '未知错误')}"
                        )
            return result
        finally:
            if paused:
                self._resume_scheduled_sync()
            with lock:
                if state.status == SyncStatus.RUNNING:
                    # ponytail: 意外异常穿透时状态落 IDLE 且不计失败——触发条件仅剩编程错误
                    # （如 _sync_once 返回非 dict），天花板是静默一次失败；
                    # 升级路径：把返回值校验前移到 perform_sync
                    state.status = SyncStatus.IDLE

    def _sync_once(self, target: str) -> dict[str, Any]:
        """统一分发：各目标各自的同步实现。"""
        asset_class, _, market = target.partition(":")
        if asset_class == "crypto":
            return sync_crypto_symbols(
                exchange="binance",
                proxy_enabled=self._proxy_config["enabled"],
                proxy_url=self._proxy_config["url"],
                proxy_username=self._proxy_config["username"],
                proxy_password=self._proxy_config["password"],
            )
        # stock / futures 的同步实现接收 DB session，由调用方持有
        with SessionLocal() as db:
            if asset_class == "stock":
                return sync_stock(db, market or "cn_a")
            return sync_futures(db)

    def _do_sync_with_retry(self, target: str) -> dict[str, Any]:
        """执行同步（带重试）

        Args:
            target: 同步目标键

        Returns:
            Dict[str, Any]: 同步结果
        """
        last_error = None

        for attempt in range(1, self._max_retries + 1):
            try:
                logger.info(f"开始第 {attempt}/{self._max_retries} 次同步尝试({target})")
                logger.info(f"当前代理配置: enabled={self._proxy_config['enabled']}, url={self._proxy_config['url']}")

                result = self._sync_once(target)

                if result.get("success"):
                    logger.info(f"同步成功({target}): {result.get('message')}")
                    return result
                else:
                    last_error = result.get("message", "未知错误")
                    logger.warning(f"第 {attempt} 次同步失败({target}): {last_error}")

                    if attempt < self._max_retries:
                        wait_time = attempt * 2  # 线性退避（2s、4s…）
                        logger.info(f"等待 {wait_time} 秒后重试...")
                        time.sleep(wait_time)

            except Exception as e:
                last_error = str(e)
                logger.error(f"第 {attempt} 次同步异常({target}): {e}")

                if attempt < self._max_retries:
                    wait_time = attempt * 2
                    logger.info(f"等待 {wait_time} 秒后重试...")
                    time.sleep(wait_time)

        # 所有重试都失败
        error_msg = f"同步失败，已重试 {self._max_retries} 次，最后错误: {last_error}"
        logger.error(error_msg)
        return {"success": False, "message": error_msg}

    async def async_perform_sync(self, target: str) -> dict[str, Any]:
        """异步执行同步操作（target 为 SYNC_TARGETS 之一）。"""
        return await asyncio.to_thread(self.perform_sync, target)


# 全局同步管理器实例
instrument_sync_manager = InstrumentSyncManager()


async def sync_missing_asset_classes() -> list[str]:
    """启动兜底：逐个同步目标检查标的目录，缺失的才触发；返回被同步的目标键。"""
    synced: list[str] = []
    for target in SYNC_TARGETS:
        if instrument_sync_manager.check_symbols_exist(target):
            logger.info(f"{target} 标的目录数据已存在，跳过启动同步")
            continue
        logger.warning(f"{target} 标的目录缺失，触发启动同步...")
        result = await instrument_sync_manager.async_perform_sync(target)
        if result.get("success"):
            synced.append(target)
            logger.info(f"{target} 启动同步成功: {result.get('message')}")
        else:
            logger.error(f"{target} 启动同步失败: {result.get('message')}")
    return synced


def require_symbols_data(func):
    """装饰器：要求货币对数据必须存在

    如果数据不存在，返回友好的错误提示
    """

    async def wrapper(*args, **kwargs):
        if not instrument_sync_manager.check_symbols_exist():
            return {
                "code": 503,
                "message": "货币对数据尚未初始化，请稍后重试",
                "data": None,
                "sync_status": instrument_sync_manager.status("crypto").value,
            }
        return await func(*args, **kwargs)

    return wrapper
