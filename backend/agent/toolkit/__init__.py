"""动态工具接入包（spec: unify-agent-tool-integration Task 6）。

manifest 规范 + ToolRegistryService（agent_tools 表 CRUD / 状态机 / 快照回滚）
+ manifest→Tool 适配器实例化，供 create_registry 合并与 REST 管理端点复用。
"""

from .manifest import ToolManifest
from .service import (
    ToolRegistryError,
    ToolRegistryService,
    load_active_dynamic_tools,
    manifest_to_tool,
    refresh_agent_dynamic_tools,
)

__all__ = [
    "ToolManifest",
    "ToolRegistryError",
    "ToolRegistryService",
    "load_active_dynamic_tools",
    "manifest_to_tool",
    "refresh_agent_dynamic_tools",
]
