"""HTTP 适配器工具（spec: unify-agent-tool-integration Task 6）。

把 manifest(adapter=http) 包装为 Tool：进程内 httpx 调用外部 HTTP 端点。
定位是"轻量"——只做参数透传 + 超时 + 文本截断，不做认证/重试/流式；
需要复杂 HTTP 语义的能力应先封装成 CLI/函数再注册。
"""

from typing import Any

import httpx

from utils.logger import LogType, get_logger

from ..tools.base import Tool
from .manifest import ToolManifest

logger = get_logger(__name__, LogType.APPLICATION)

# 返回文本上限：与 AsyncJobTool 结果截断同口径，防止外部响应撑爆 LLM 上下文
_MAX_RESULT_CHARS = 8000


class HTTPTool(Tool):
    """manifest.adapter == "http" 的执行器。"""

    # 自动发现机制跳过：无无参构造，仅由 manifest_to_tool 工厂装配
    _is_abstract = True

    def __init__(self, manifest: ToolManifest):
        self._manifest = manifest
        self._url: str = manifest.entry["url"]
        self._method: str = str(manifest.entry.get("method", "GET")).upper()
        self.risk_level = manifest.risk_level
        self.category = manifest.category
        self.version = manifest.version
        self.timeout_s = manifest.timeout_s
        self.long_running = manifest.long_running

    @property
    def name(self) -> str:
        return self._manifest.name

    @property
    def description(self) -> str:
        return self._manifest.description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._manifest.parameters

    async def execute(self, **kwargs: Any) -> str:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=True) as client:
                # GET/HEAD/DELETE 无请求体语义，参数走 query；其余动词参数走 JSON body
                if self._method in ("GET", "HEAD", "DELETE"):
                    resp = await client.request(self._method, self._url, params=kwargs or None)
                else:
                    resp = await client.request(self._method, self._url, json=kwargs)
        except httpx.TimeoutException:
            logger.warning(f"[HTTPTool] {self.name} 请求超时（{self.timeout_s}s）: {self._url}")
            return f"错误[internal]: HTTP 工具 {self.name} 请求超时（{self.timeout_s}s）"
        except httpx.HTTPError as exc:
            logger.warning(f"[HTTPTool] {self.name} 请求失败: {type(exc).__name__}: {exc}")
            return f"错误[internal]: HTTP 工具 {self.name} 请求失败: {type(exc).__name__}"
        except Exception as exc:
            logger.error(f"[HTTPTool] {self.name} 执行异常: {type(exc).__name__}: {exc}")
            return f"错误[internal]: HTTP 工具 {self.name} 执行异常: {type(exc).__name__}"

        if resp.status_code >= 400:
            # 4xx/5xx 视为对端业务性拒绝（参数/数据问题由调用方修正），截断响应体便于排查
            return f"错误[business]: HTTP {self._method} {self._url} 返回 {resp.status_code}: {resp.text[:500]}"
        return resp.text[:_MAX_RESULT_CHARS]
