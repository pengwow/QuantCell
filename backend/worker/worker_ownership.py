"""Worker 跨进程所有权锁。

每个 Worker 对应 data/worker_locks/worker_<id>.lock。锁由持有它的后端进程
一直持有，进程崩溃后由操作系统释放；不要用 PID 是否存在判断归属，因为 PID
可能被复用。只适用于同一主机、同一 QUANTCELL_DATA_DIR 的多后端进程；
跨主机共享数据库需要外部租约，不能依赖本地文件锁。
"""

from pathlib import Path

from filelock import FileLock, Timeout

from utils.paths import get_persistent_dir

_BACKEND_ROOT = Path(__file__).resolve().parent.parent


class WorkerOwnership:
    """单个 Worker 的非阻塞所有权句柄；同一实例不可重复 acquire。"""

    def __init__(self, worker_id: int, *, data_dir: Path | None = None) -> None:
        base = data_dir or get_persistent_dir("data", _BACKEND_ROOT / "data")
        lock_path = Path(base) / "worker_locks" / f"worker_{worker_id}.lock"
        self.worker_id = worker_id
        self._lock: FileLock | None = None
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            # start/stop 可能由不同工作线程执行，锁上下文必须跨线程共享。
            self._lock = FileLock(str(lock_path), timeout=0, thread_local=False)
        except OSError:
            # 无法建立锁目录时保持“未持有”，acquire/release 均安全失败。
            pass
        self._held = False

    @property
    def held(self) -> bool:
        return self._held

    def acquire(self) -> bool:
        if self._held:
            return True
        if self._lock is None:
            return False
        try:
            self._lock.acquire()
        except Timeout:
            return False
        except OSError:
            # 无权创建/打开锁文件时无法证明独占归属，调用方必须 fail closed。
            return False
        self._held = True
        return True

    def release(self) -> None:
        if not self._held:
            return
        self._lock.release()
        self._held = False
