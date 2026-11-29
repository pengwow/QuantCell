"""进程内存哨兵：周期采样 RSS，超阈值告警，CRIT 时应急泄压。

背景（2026-11-29）：uvicorn WS send 无背压 + 半死连接 + re-subscribe 风暴把
进程 RSS 灌到 15G（16G 机器），全机换页抖动、事件循环慢动作，表现为
"后端假活"（HTTP 全部超时但进程还在）。哨兵做三件事：
- 每 30s 采样一次本进程 RSS（psutil，自身开销可忽略），info 日志留基线证据；
- 超过 WARN 阈值打 warning 提前示警；
- 超过 CRIT 阈值打 error 并调用 manager.emergency_drain() 踢掉全部 WS 连接，
  让 uvloop 释放无界 socket 缓冲；带冷却期防止反复踢。

ponytail: 阈值是本机 16G 内存的静态值。多 worker / 大内存部署时应改为
按物理内存百分比（psutil.virtual_memory().percent）计算。
"""

import asyncio
import time

import psutil

from utils.logger import LogType, get_logger
from websocket.manager import manager

logger = get_logger(__name__, LogType.SYSTEM)

_SAMPLE_INTERVAL = 30  # 采样周期（秒）
_WARN_RSS_BYTES = 4 * 1024**3  # 4GB：开始关注
_CRIT_RSS_BYTES = 8 * 1024**3  # 8GB：应急泄压（事故时 15G 才察觉，8G 留足余量）
_DRAIN_COOLDOWN = 300  # 泄压冷却（秒）：给前端重连和水位回落留时间


async def memory_sentinel_loop() -> None:
    process = psutil.Process()
    last_drain_at = 0.0
    while True:
        try:
            await asyncio.sleep(_SAMPLE_INTERVAL)
            rss = process.memory_info().rss
            gb = rss / 1024**3
            if rss >= _CRIT_RSS_BYTES:
                now = time.monotonic()
                if now - last_drain_at >= _DRAIN_COOLDOWN:
                    logger.error(f"[内存哨兵] RSS {gb:.2f}GB 超过 CRIT 阈值 8GB，执行 WS 应急泄压")
                    await manager.emergency_drain()
                    last_drain_at = now
                else:
                    logger.warning(f"[内存哨兵] RSS {gb:.2f}GB 仍超 CRIT，冷却期内不重复泄压")
            elif rss >= _WARN_RSS_BYTES:
                logger.warning(f"[内存哨兵] RSS {gb:.2f}GB 超过 WARN 阈值 4GB")
            else:
                logger.info(f"[内存哨兵] RSS {gb:.2f}GB")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"[内存哨兵] 采样异常: {e}")
