"""WebSocketManager 自保机制守护测试（2026-11-29 内存事故加固）

覆盖两处事故修复逻辑：
1. subscribe 幂等短路 —— 重复订阅不再重发 ack/打日志；
2. 发送背压闸门 —— transport 挂起字节超限时断连而不是继续灌缓冲。
"""

import asyncio

import pytest

from websocket.manager import ConnectionManager


class FakeWebSocket:
    """最小化 WebSocket 替身：可注入伪造的 uvicorn 协议 transport 挂起量"""

    def __init__(self, pending_bytes: int = 0):
        self._pending = pending_bytes
        self.sent: list[str] = []
        self.closed = False

        class _Proto:  # 模拟 uvicorn WSProtocol：_send.__self__.transport 路径
            class transport:
                @staticmethod
                def get_write_buffer_size():
                    return pending_bytes

        async def _send(message):
            return None

        _send.__self__ = _Proto  # type: ignore[attr-defined]
        self._send = _send

    async def accept(self):
        return None

    async def send_text(self, text: str):
        self.sent.append(text)

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_subscribe_idempotent_skips_duplicate_ack():
    mgr = ConnectionManager()
    ws = FakeWebSocket()
    mgr.active_connections["c1"] = ws
    mgr.client_info["c1"] = {"connected_at": None, "last_ping": None, "topics": set()}

    await mgr.subscribe("c1", "depth")
    first_ack_count = len(ws.sent)

    await mgr.subscribe("c1", "depth")  # 重复订阅
    assert len(ws.sent) == first_ack_count  # 不重发 ack
    assert mgr.subscriptions["depth"] == {"c1"}  # 集合无重复


@pytest.mark.asyncio
async def test_backpressure_gate_kicks_congested_client():
    mgr = ConnectionManager()
    # 伪 transport 报告 9MB 挂起，超过 8MB 上限
    ws = FakeWebSocket(pending_bytes=9 * 1024 * 1024)
    mgr.active_connections["c1"] = ws
    mgr.client_info["c1"] = {"connected_at": None, "last_ping": None, "topics": set()}
    mgr.subscriptions["depth"] = {"c1"}

    await mgr.send_personal_message({"type": "x"}, "c1")

    assert ws.closed is True  # 拥塞连接被断开
    assert ws.sent == []  # 没有继续往死缓冲灌消息
    assert "c1" not in mgr.active_connections


@pytest.mark.asyncio
async def test_backpressure_gate_passes_normal_client():
    mgr = ConnectionManager()
    ws = FakeWebSocket(pending_bytes=0)
    mgr.active_connections["c1"] = ws
    mgr.client_info["c1"] = {"connected_at": None, "last_ping": None, "topics": set()}

    await mgr.send_personal_message({"type": "x", "id": "1", "timestamp": 0}, "c1")

    assert len(ws.sent) == 1
    assert "c1" in mgr.active_connections
