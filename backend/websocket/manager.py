# WebSocket连接管理器

import asyncio
import contextlib
import json
import threading
import uuid
from datetime import datetime
from typing import Any

from utils.logger import LogType, get_logger

# 延迟导入 port_manager，避免循环依赖
# (在 start() 方法中按需导入)

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)


# 自定义JSON编码器，处理datetime对象
class DateTimeEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, datetime):
            return obj.isoformat()
        return super().default(obj)


class ConnectionManager:
    """WebSocket连接管理器 - 支持跨进程广播"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        """确保只有一个实例"""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """初始化连接管理器"""
        # 避免重复初始化
        if hasattr(self, "_initialized") and self._initialized:
            return

        self._initialized = True

        # 活跃连接映射: {client_id: websocket}
        self.active_connections: dict[str, Any] = {}
        # 订阅映射: {topic: set(client_ids)}
        self.subscriptions: dict[str, set[str]] = {}
        # 客户端信息映射: {client_id: client_info}
        self.client_info: dict[str, dict[str, Any]] = {}
        # 消息队列 - 延迟初始化，在 start() 中创建
        self.message_queue: asyncio.Queue | None = None
        # 有界队列上限：满时丢最旧语义不适用（丢新），慢消费时保护内存
        self.queue_maxsize: int = 1024
        # 消息处理任务
        self.processing_task: asyncio.Task | None = None
        # 死连接巡检任务：半死 WS（对端半开、谢了 FIN 不走 close 握手）收不到任何
        # 消息，process_messages 的"顺带巡检"在队列为空时永远轮不到它们，
        # 广播会持续往死 socket 缓冲里灌水（2026-11-29 内存爆掉的主通道之一）
        self.stale_evict_task: asyncio.Task | None = None
        # 消息批处理配置
        self.batch_size: int = 10  # 批处理大小
        self.batch_interval: float = 0.1  # 批处理间隔（秒）
        # 客户端消息速率限制配置
        self.rate_limit: int = 100  # 每秒最大消息数
        self.rate_limit_window: int = 1  # 速率限制窗口（秒）
        # 客户端消息计数器: {client_id: [timestamp, count]}
        self.message_counters: dict[str, list[float]] = {}
        # 批处理缓存: {client_id: List[Dict]}
        self.batch_cache: dict[str, list[dict[str, Any]]] = {}

    async def start(self):
        """启动消息处理任务"""
        # 延迟初始化消息队列，确保在事件循环中创建
        if self.message_queue is None:
            self.message_queue = asyncio.Queue(maxsize=self.queue_maxsize)
            logger.info("消息队列已初始化")

        self.processing_task = asyncio.create_task(self.process_messages())
        self.stale_evict_task = asyncio.create_task(self._stale_evictor_loop())
        logger.info("WebSocket连接管理器已启动")

    async def process_messages(self):
        """处理消息队列中的消息（优化版：批量处理）"""
        logger.info("消息处理循环已启动")
        while True:
            try:
                # 从队列获取消息
                if self.message_queue:
                    message = await self.message_queue.get()

                    # 批量收集消息
                    messages_batch = [message]
                    # 尝试获取更多消息（非阻塞）
                    for _ in range(self.batch_size - 1):
                        try:
                            msg = self.message_queue.get_nowait()
                            messages_batch.append(msg)
                        except asyncio.QueueEmpty:
                            break

                    # 逐条广播，不做"同 topic 只发最新"合并:
                    # 高频 K 线行情(lifespan.py)走 direct broadcast, 根本不经过本队列;
                    # 队列里的 task:progress/factor:job 等都是逐条有语义的事件,
                    # 合并发送会把子任务终值推送顶掉, 前端就卡在中间进度
                    # (后端 DB 明明已 100%), 见 2026-11-07 ETH 96.9% 问题
                    tasks = [self.broadcast(msg, msg.get("topic")) for msg in messages_batch]
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)

                    # 标记所有消息为已处理
                    for _ in messages_batch:
                        self.message_queue.task_done()
                else:
                    await asyncio.sleep(0.01)  # 减少等待时间
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"处理消息时出错: {e}")
                await asyncio.sleep(0.01)

    async def queue_message(self, message: dict[str, Any], topic: str | None = None):
        """将消息加入队列

        Args:
            message: 消息内容
            topic: 主题名称
        """
        message_with_topic = message.copy()
        if topic:
            message_with_topic["topic"] = topic

        if self.message_queue:
            if self.message_queue.full():
                # 有界队列打满：丢弃本条并告警，避免 put 阻塞业务线程
                logger.warning("WebSocket消息队列已满，丢弃消息: type=%s, topic=%s", message.get("type"), topic)
                return
            await self.message_queue.put(message_with_topic)
            logger.debug(f"消息加入队列: type={message.get('type')}, topic={topic}")
        else:
            logger.warning("消息队列未初始化，消息未加入队列")

    def update_last_ping(self, client_id: str):
        """更新客户端最后心跳时间

        Args:
            client_id: 客户端ID
        """
        if client_id in self.client_info:
            self.client_info[client_id]["last_ping"] = datetime.now()

    # ponytail: 90s 为协议 ping 间隔（30s）的 3 倍容错；更精确可改为指数退避探测
    _STALE_TIMEOUT_SECONDS = 90
    # 死连接巡检周期：独立性优先于人盯的实时性，15s 足够
    _STALE_SWEEP_INTERVAL = 15
    # 单连接发送缓冲上限：uvicorn 的 asgi_send 直接 transport.write，无 drain
    # 背压（2026-11-29 事故根因：depth 高频广播 + 半死连接 → 缓冲无界堆积 →
    # RSS 15G → 全机换页假死）。送出前查挂起字节，超限断连让前端自愈重连。
    # uvloop transport 默认高水位 64KB，8MB 足够容纳正常网络抖动。
    _MAX_PENDING_BYTES = 8 * 1024 * 1024

    async def _stale_evictor_loop(self):
        """独立周期巡检死连接。

        历史教训（2026-11-29）：原先只在 process_messages 收到消息后"顺带"巡检，
        队列长期为空时半死连接永远得不到清理，广播持续往死 socket 灌水。
        """
        while True:
            try:
                await asyncio.sleep(self._STALE_SWEEP_INTERVAL)
                await self._evict_stale_connections()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"死连接巡检异常: {e}")

    async def _evict_stale_connections(self):
        """踢除超时未心跳的死连接（TCP 半开/客户端假死）"""
        now = datetime.now()
        stale = [
            cid
            for cid, info in self.client_info.items()
            if (now - info.get("last_ping", now)).total_seconds() > self._STALE_TIMEOUT_SECONDS
        ]
        for cid in stale:
            logger.warning(f"客户端 {cid} 超过 {self._STALE_TIMEOUT_SECONDS}s 未心跳，踢除连接")
            await self.disconnect(cid)

    async def stop(self):
        """停止消息处理任务"""
        for task in (self.processing_task, self.stale_evict_task):
            if task:
                task.cancel()
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2.0)

        logger.info("WebSocket连接管理器已停止")

    async def connect(
        self,
        websocket: Any,
        client_id: str | None = None,
        topics: set[str] | None = None,
    ):
        """处理新连接

        Args:
            websocket: WebSocket连接对象
            client_id: 客户端ID
            topics: 初始订阅的主题列表

        Returns:
            str: 客户端ID
        """
        # 接受连接
        await websocket.accept()

        # 生成客户端ID
        if not client_id:
            client_id = str(uuid.uuid4())

        # 保存连接
        self.active_connections[client_id] = websocket

        # 保存客户端信息
        self.client_info[client_id] = {
            "connected_at": datetime.now(),
            "last_ping": datetime.now(),
            "topics": set(),
        }

        # 处理初始订阅
        if topics:
            for topic in topics:
                await self.subscribe(client_id, topic)

        # 发送欢迎消息
        await self.send_personal_message(
            {
                "type": "welcome",
                "id": f"welcome_{client_id}",
                "timestamp": int(datetime.now().timestamp() * 1000),
                "data": {
                    "client_id": client_id,
                    "topics": list(topics) if topics else [],
                },
            },
            client_id,
        )

        logger.info(f"客户端 {client_id} 已连接")
        return client_id

    async def disconnect(self, client_id: str):
        """处理连接断开

        Args:
            client_id: 客户端ID
        """
        if client_id in self.active_connections:
            with contextlib.suppress(Exception):
                await self.active_connections[client_id].close()
            del self.active_connections[client_id]

            # 从客户端信息中移除
            if client_id in self.client_info:
                del self.client_info[client_id]

            # 从所有订阅中移除
            topics_to_remove = []
            for topic, clients in list(self.subscriptions.items()):
                if client_id in clients:
                    clients.remove(client_id)
                    if not clients:
                        topics_to_remove.append(topic)

            # 删除空的主题订阅
            for topic in topics_to_remove:
                del self.subscriptions[topic]

            logger.info(f"客户端 {client_id} 已断开连接")

    async def subscribe(self, client_id: str, topic: str):
        """订阅主题

        Args:
            client_id: 客户端ID
            topic: 主题名称
        """
        # 幂等短路：重复订阅零成本跳过，不打日志、不发 ack。
        # 前端全库不处理 subscribe_ack，重发只是白白灌事件循环。
        if client_id in self.subscriptions.get(topic, set()):
            return

        # ponytail: 不要在事件循环线程上做 dict 全表序列化 + 同步日志 IO
        # uvloop 下 logger.debug 默认是阻塞 syscall，会让 HTTP 请求全部排队
        if topic not in self.subscriptions:
            self.subscriptions[topic] = set()

        self.subscriptions[topic].add(client_id)

        # 更新客户端订阅信息
        if client_id in self.client_info:
            self.client_info[client_id]["topics"].add(topic)

        logger.debug(f"subscribe: client={client_id} topic={topic}")

        # 发送订阅确认
        await self.send_personal_message(
            {
                "type": "subscribe_ack",
                "id": f"sub_ack_{topic}",
                "timestamp": int(datetime.now().timestamp() * 1000),
                "data": {"topic": topic},
            },
            client_id,
        )

    async def unsubscribe(self, client_id: str, topic: str):
        """取消订阅主题

        Args:
            client_id: 客户端ID
            topic: 主题名称
        """
        if topic in self.subscriptions and client_id in self.subscriptions[topic]:
            self.subscriptions[topic].remove(client_id)
            if not self.subscriptions[topic]:
                del self.subscriptions[topic]

            # 更新客户端订阅信息
            if client_id in self.client_info and topic in self.client_info[client_id]["topics"]:
                self.client_info[client_id]["topics"].remove(topic)

            logger.info(f"客户端 {client_id} 取消订阅了主题 {topic}")

    async def send_personal_message(self, message: dict[str, Any], client_id: str):
        """发送个人消息

        Args:
            message: 消息内容
            client_id: 客户端ID
        """
        if client_id in self.active_connections:
            ws = self.active_connections[client_id]
            # 背压闸门：读 uvloop transport 挂起字节数（starlette WebSocket 不暴露
            # transport，但 _send 是绑定方法，__self__ 即 uvicorn 协议实例）。
            # 取不到 transport 时静默跳过检查——检查只是自保手段，不能挡发送。
            send = getattr(ws, "_send", None)
            transport = getattr(getattr(send, "__self__", None), "transport", None)
            if transport is not None:
                pending = transport.get_write_buffer_size()
                if pending > self._MAX_PENDING_BYTES:
                    logger.warning(
                        f"客户端 {client_id} 发送缓冲堆积 {pending // 1024}KB 超过 "
                        f"{self._MAX_PENDING_BYTES // 1024}KB，断连保命（前端会自动重连）"
                    )
                    await self.disconnect(client_id)
                    return
            try:
                # 单次序列化：DateTimeEncoder 处理完直接 send_text，
                # 不再 dumps→loads→send_json 双重编码
                payload = json.dumps(message, cls=DateTimeEncoder)
                await ws.send_text(payload)
            except Exception as e:
                logger.error(f"发送消息到客户端 {client_id} 失败: {e}")
                # 尝试断开连接
                await self.disconnect(client_id)

    async def broadcast(self, message: dict[str, Any], topic: str | None = None):
        """广播消息（优化版：使用并发发送）

        Args:
            message: 消息内容
            topic: 主题名称，为None时广播给所有客户端
        """
        if topic and topic in self.subscriptions:
            # 只广播给订阅了该主题的客户端
            client_ids = list(self.subscriptions[topic])
            if len(client_ids) > 0:
                # 使用 asyncio.gather 并发发送消息
                tasks = [self.send_personal_message(message, client_id) for client_id in client_ids]
                await asyncio.gather(*tasks, return_exceptions=True)
        elif topic:
            # 有主题但没有客户端订阅
            logger.debug(f"主题 {topic} 没有客户端订阅，消息未发送")
        else:
            # 广播给所有客户端
            client_ids = list(self.active_connections.keys())
            if client_ids:
                # 使用 asyncio.gather 并发发送消息
                tasks = [self.send_personal_message(message, client_id) for client_id in client_ids]
                await asyncio.gather(*tasks, return_exceptions=True)

    async def emergency_drain(self):
        """应急泄压：踢除全部连接并清空订阅（内存哨兵 CRIT 时调用）

        背景（2026-11-29）：uvicorn WS send 无背压，半死连接 + 广播风暴把
        进程 RSS 灌到 15G。主动断连让 uvloop 释放 socket 缓冲，比等 OOM 可靠；
        前端有自动重连，健康连接会恢复，死连接由巡检挡在门外。
        """
        drained = list(self.active_connections.keys())
        for cid in drained:
            with contextlib.suppress(Exception):
                await self.disconnect(cid)
        logger.warning(f"应急泄压完成：踢除 {len(drained)} 个连接")


# 创建全局连接管理器实例
manager = ConnectionManager()
