"""启动选主：其他进程持有锁时本进程必须跳过补偿。"""

import fcntl

import pytest

from utils import process_leader


@pytest.fixture(autouse=True)
def reset_leader():
    yield
    if process_leader._handle is not None:
        process_leader._handle.close()
    process_leader._handle = None
    process_leader._held = False


def test_acquire_and_reenter(tmp_path, monkeypatch):
    monkeypatch.setattr(process_leader, "_handle", None)
    monkeypatch.setattr(process_leader, "_held", False)

    assert process_leader.try_acquire_startup_leadership(tmp_path) is True
    # 同进程重复调用幂等
    assert process_leader.try_acquire_startup_leadership(tmp_path) is True


def test_other_holder_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(process_leader, "_handle", None)
    monkeypatch.setattr(process_leader, "_held", False)

    lock_path = tmp_path / ".startup_leader.lock"
    with open(lock_path, "a+") as other:
        fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert process_leader.try_acquire_startup_leadership(tmp_path) is False
        fcntl.flock(other.fileno(), fcntl.LOCK_UN)
