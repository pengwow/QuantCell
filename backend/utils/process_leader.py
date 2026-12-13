"""跨进程启动选主：同一数据目录只允许一个进程执行启动补偿/定时装载。

锁文件由进程持有，退出或崩溃后由 OS 自动释放；不是分布式锁，只适合同机多 worker。
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows 无 fcntl
    fcntl = None  # type: ignore[assignment]

_handle = None
_held = False


def try_acquire_startup_leadership(data_dir: Path) -> bool:
    """非阻塞获取启动领导权；已被其他进程持有时返回 False。

    同进程重复调用幂等（已持有则恒 True）。Windows 无 flock 时退化为单进程语义，
    多 worker 部署需改用外部锁。
    """
    global _handle, _held

    if _held:
        return True

    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / ".startup_leader.lock"
    handle = open(lock_path, "a+")
    if fcntl is not None:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False

    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _handle = handle
    _held = True
    return True
