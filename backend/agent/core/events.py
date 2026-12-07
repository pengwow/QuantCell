"""Agent 流式事件定义(原 agent/providers/base.py 的 StreamEvent 搬家)"""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class StreamEvent:
    """流式事件 - 用于 Agent Loop 向上层传递事件"""

    event_type: str  # start | content | reasoning | tool_calls | tool_start | tool_result
    # | approval_required | approval_resolved | complete | error
    # approval_* 为 dangerous 工具人工确认回路事件（spec: unify-agent-tool-integration Task 7）
    data: dict  # 事件数据
    timestamp: float = field(default_factory=lambda: __import__("time").time())


# 请求级流式事件发射器（async 回调 (StreamEvent) -> None）。
# AgentLoop 流式入口注入，ToolRegistry 经它推送 approval_required /
# approval_resolved，避免给 execute() 加 emitter 参数污染所有调用方；
# 非流式调用方（CLI / 单测 / 普通 chat）读到 None，dangerous 分支退回
# 原拦截文案而不是挂死等待。
stream_emitter: ContextVar[Callable[[StreamEvent], Awaitable[None]] | None] = ContextVar("stream_emitter", default=None)
