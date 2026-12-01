"""工具 Schema 合规门禁（spec: unify-agent-tool-integration / 工具测试门禁）。

对 create_registry() 自动装配的全量内置工具做静态断言：
name / description / parameters / risk_level / version / to_schema()。
每项检查逐工具收集失败信息后统一报错，便于一次定位所有不合规工具。
并行开发中的新工具若不合规，由对应任务修复工具本身，本测试不改生产代码。
"""

import re
from typing import Any

import pytest

from agent.tools import create_registry

# snake_case：小写字母开头，仅小写字母/数字/下划线
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
# 合法 Semver（MAJOR.MINOR.PATCH，参数破坏性变更靠它驱动 manifest 生命周期）
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
ALLOWED_RISK_LEVELS = {"read", "write", "dangerous"}


@pytest.fixture(scope="module")
def builtin_tools() -> list[Any]:
    """create_registry() 装配出的全部内置工具实例（含 registry key，用于唯一性交叉校验）。"""
    registry = create_registry()
    tools = list(registry._tools.values())
    # 空 registry 会让下面所有断言空转通过，门禁本身必须先有东西可测
    assert tools, "create_registry() 未装配任何工具，Schema 门禁失去意义"
    return tools


def _fail(tool: Any, msg: str) -> str:
    """统一失败信息格式：带工具类名与 name，定位到具体工具。"""
    return f"[{type(tool).__name__} name={getattr(tool, 'name', '?')!r}] {msg}"


def _assert_no_failures(failures: list[str]) -> None:
    assert not failures, "以下工具不合规:\n" + "\n".join(failures)


def test_names_unique_and_snake_case(builtin_tools: list[Any]) -> None:
    """1. name 全局唯一且为 snake_case。"""
    failures: list[str] = []
    seen: dict[str, str] = {}
    for tool in builtin_tools:
        name = tool.name
        if not isinstance(name, str) or not NAME_RE.match(name):
            failures.append(_fail(tool, f"name={name!r} 不符合 snake_case 正则 ^[a-z][a-z0-9_]*$"))
        if name in seen:
            failures.append(_fail(tool, f"name={name!r} 与 {seen[name]} 重复"))
        else:
            seen[name] = type(tool).__name__
    _assert_no_failures(failures)


def test_description_meaningful(builtin_tools: list[Any]) -> None:
    """2. description 非空且长度 >= 10（过短对 LLM 选型无用）。"""
    failures: list[str] = []
    for tool in builtin_tools:
        desc = tool.description
        if not isinstance(desc, str) or not desc.strip():
            failures.append(_fail(tool, f"description 为空: {desc!r}"))
        elif len(desc.strip()) < 10:
            failures.append(_fail(tool, f"description 过短({len(desc.strip())} < 10): {desc!r}"))
    _assert_no_failures(failures)


def test_parameters_json_schema(builtin_tools: list[Any]) -> None:
    """3. parameters 为 dict、顶层 type == object、properties 存在且每个参数有 type 与 description。"""
    failures: list[str] = []
    for tool in builtin_tools:
        params = tool.parameters
        if not isinstance(params, dict):
            failures.append(_fail(tool, f"parameters 不是 dict，得到 {type(params).__name__}"))
            continue
        if params.get("type") != "object":
            failures.append(_fail(tool, f"parameters 顶层 type={params.get('type')!r}，应为 'object'"))
        props = params.get("properties")
        if props is None:
            failures.append(_fail(tool, "parameters 缺少 properties 键（无参工具也应给空 dict）"))
            continue
        if not isinstance(props, dict):
            failures.append(_fail(tool, f"properties 不是 dict，得到 {type(props).__name__}"))
            continue
        for prop_name, prop_schema in props.items():
            if not isinstance(prop_schema, dict):
                failures.append(_fail(tool, f"properties.{prop_name} 不是 dict"))
                continue
            if "type" not in prop_schema:
                failures.append(_fail(tool, f"properties.{prop_name} 缺少 type"))
            if not str(prop_schema.get("description", "")).strip():
                failures.append(_fail(tool, f"properties.{prop_name} 缺少 description"))
    _assert_no_failures(failures)


def test_risk_level_valid(builtin_tools: list[Any]) -> None:
    """4. risk_level ∈ {read, write, dangerous}（registry 拦截逻辑依赖该枚举）。"""
    failures: list[str] = []
    for tool in builtin_tools:
        if tool.risk_level not in ALLOWED_RISK_LEVELS:
            failures.append(_fail(tool, f"risk_level={tool.risk_level!r} 不在 {sorted(ALLOWED_RISK_LEVELS)}"))
    _assert_no_failures(failures)


def test_version_semver(builtin_tools: list[Any]) -> None:
    """5. version 为合法 Semver（^\\d+\\.\\d+\\.\\d+$）。"""
    failures: list[str] = []
    for tool in builtin_tools:
        if not isinstance(tool.version, str) or not SEMVER_RE.match(tool.version):
            failures.append(_fail(tool, f"version={tool.version!r} 不是合法 Semver"))
    _assert_no_failures(failures)


def test_to_schema_openai_function_format(builtin_tools: list[Any]) -> None:
    """6. to_schema() 输出符合 OpenAI function 格式，且与工具自身元数据一致。"""
    failures: list[str] = []
    for tool in builtin_tools:
        schema = tool.to_schema()
        if not isinstance(schema, dict):
            failures.append(_fail(tool, f"to_schema() 不是 dict，得到 {type(schema).__name__}"))
            continue
        if schema.get("type") != "function":
            failures.append(_fail(tool, f"to_schema()['type']={schema.get('type')!r}，应为 'function'"))
        fn = schema.get("function")
        if not isinstance(fn, dict):
            failures.append(_fail(tool, "to_schema() 缺少 function 字典"))
            continue
        for key in ("name", "description", "parameters"):
            if key not in fn:
                failures.append(_fail(tool, f"to_schema()['function'] 缺少 {key}"))
        if fn.get("name") != tool.name:
            failures.append(_fail(tool, f"to_schema()['function']['name']={fn.get('name')!r} 与 tool.name 不一致"))
        if fn.get("description") != tool.description:
            failures.append(_fail(tool, "to_schema()['function']['description'] 与 tool.description 不一致"))
        if fn.get("parameters") != tool.parameters:
            failures.append(_fail(tool, "to_schema()['function']['parameters'] 与 tool.parameters 不一致"))
    _assert_no_failures(failures)
