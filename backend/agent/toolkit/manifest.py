"""动态工具 manifest 规范（spec: unify-agent-tool-integration Task 6）。

manifest 是 DB 动态工具的唯一事实描述：agent_tools.manifest_json 存的就是本模型的
序列化结果，REST 创建/更新、状态机激活校验、适配器实例化全部以它为输入。
校验尽量前置在 pydantic 层（name snake_case、Semver、parameters 顶层 object、
entry 与 adapter 匹配），让非法 manifest 在入口即 422，而不是等到实例化才失败。
"""

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# 工具名与内置工具同口径 snake_case（registry key / LLM function name 约束）
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
# 严格 Semver（不带预发布/构建元数据）：状态机按 MAJOR 判定同 name 版本并存
_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")

AdapterType = Literal["function", "cli", "http"]
RiskLevel = Literal["read", "write", "dangerous"]
ToolStatus = Literal["draft", "active", "deprecated", "archived", "disabled"]

# http adapter 允许的动词（大写比较）
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}


def parse_major(version: str) -> int:
    """取 Semver 的 MAJOR 段；非法版本按 0 处理（调用方已在 pydantic 层拦下）。"""
    m = _SEMVER_RE.match(version or "")
    return int(m.group(1)) if m else 0


class ToolManifest(BaseModel):
    """动态工具 manifest：一条 agent_tools 记录的完整声明。"""

    name: str = Field(description="工具名（snake_case，registry key / LLM function name）")
    version: str = Field("1.0.0", description="Semver；参数破坏性变更必须升 MAJOR")
    category: str = Field("general", description="分类标签，前端工具列表分组用")
    adapter: AdapterType = Field("cli", description="执行适配器：function|cli|http")
    # function/cli: {"module": "cli.factor", "func": "list_factors"}
    # http:         {"method": "GET", "url": "https://..."}
    entry: dict[str, Any] = Field(default_factory=dict, description="适配器入口坐标")
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}},
        description="JSON Schema，顶层必须 type=object",
    )
    risk_level: RiskLevel = Field("read")
    long_running: bool = Field(False, description="True 时预期走 submit→job_id 模式")
    timeout_s: int = Field(60, ge=1, le=3600)
    description: str = Field(min_length=10, description="给 LLM 的调用说明，≥10 字")
    # 同名覆盖内置工具必须显式声明，防止无意遮蔽 read_file/exec 等
    override: bool = Field(False, description="允许覆盖同名内置工具（激活时校验）")
    # 生命周期状态以 agent_tools.status 列为准；此字段仅为导出/导入 manifest 自描述
    status: ToolStatus = Field("draft")

    @field_validator("name")
    @classmethod
    def _name_snake_case(cls, v: str) -> str:
        if not _NAME_RE.match(v):
            raise ValueError(f"name 必须为 snake_case（^[a-z][a-z0-9_]*$）：{v!r}")
        return v

    @field_validator("version")
    @classmethod
    def _version_semver(cls, v: str) -> str:
        if not _SEMVER_RE.match(v):
            raise ValueError(f"version 必须为 Semver（x.y.z）：{v!r}")
        return v

    @field_validator("parameters")
    @classmethod
    def _parameters_object_schema(cls, v: dict[str, Any]) -> dict[str, Any]:
        # 缺 type 按 object 补全（与 Tool.validate_params 的宽容口径一致），显式非 object 拒绝
        if v.get("type", "object") != "object":
            raise ValueError(f"parameters 顶层 type 必须为 object，得到 {v.get('type')!r}")
        return v

    @model_validator(mode="after")
    def _entry_matches_adapter(self) -> ToolManifest:
        if self.adapter in ("function", "cli"):
            module, func = self.entry.get("module"), self.entry.get("func")
            if not (isinstance(module, str) and module) or not (isinstance(func, str) and func):
                raise ValueError(f"adapter={self.adapter} 的 entry 必须含非空 module 与 func：{self.entry!r}")
        else:  # http
            url = self.entry.get("url")
            if not (isinstance(url, str) and url.startswith(("http://", "https://"))):
                raise ValueError(f"adapter=http 的 entry.url 必须以 http(s):// 开头：{url!r}")
            method = self.entry.get("method")
            if method is not None and str(method).upper() not in HTTP_METHODS:
                raise ValueError(f"entry.method 必须是 {sorted(HTTP_METHODS)} 之一：{method!r}")
        return self
