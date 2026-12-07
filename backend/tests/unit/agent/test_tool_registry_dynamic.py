"""动态工具注册单测（spec: unify-agent-tool-integration Task 6）。

覆盖：manifest 校验、状态机合法/非法流转、内置同名冲突（override 门禁）、
同 name 同 MAJOR 双 active 拒绝、激活快照与回滚、manifest_to_tool 三适配器、
create_registry 合并 DB active 工具、REST 路由函数。

沿用 conftest 的 in-memory 库夹具；agent_tools 表按用例清空（session 级引擎跨用例累积）。
"""

import asyncio
import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from agent.models import AgentToolAudit, AgentToolRecord
from agent.toolkit import http_tool
from agent.toolkit.manifest import ToolManifest
from agent.toolkit.service import (
    ToolRegistryError,
    ToolRegistryService,
    load_active_dynamic_tools,
    manifest_to_tool,
)


def _manifest(**overrides) -> ToolManifest:
    base = dict(
        name="dyn_demo_tool",
        version="1.0.0",
        adapter="cli",
        entry={"module": "cli.factor", "func": "list_factors"},
        parameters={"type": "object", "properties": {"kind": {"type": "string"}}, "required": []},
        description="单测用动态工具：列出全部因子",
        risk_level="read",
    )
    base.update(overrides)
    return ToolManifest(**base)


@pytest.fixture
def factory(agent_session_factory):
    with agent_session_factory() as db:
        db.query(AgentToolRecord).delete()
        db.commit()
    return agent_session_factory


@pytest.fixture
def db(factory):
    session = factory()
    yield session
    session.close()


@pytest.fixture
def svc(db):
    return ToolRegistryService(db)


# ==================== manifest 校验 ====================


class TestManifestValidation:
    def test_valid_minimal(self):
        m = _manifest()
        assert m.name == "dyn_demo_tool" and m.status == "draft" and m.timeout_s == 60

    @pytest.mark.parametrize("name", ["BadName", "1abc", "a-b", "tool-name", "_x", "含中文"])
    def test_bad_name_rejected(self, name):
        with pytest.raises(ValidationError):
            _manifest(name=name)

    @pytest.mark.parametrize("version", ["1.0", "v1.0.0", "1.0.0.0", "1.0.x"])
    def test_bad_semver_rejected(self, version):
        with pytest.raises(ValidationError):
            _manifest(version=version)

    def test_parameters_must_be_object_schema(self):
        with pytest.raises(ValidationError, match="object"):
            _manifest(parameters={"type": "array", "items": {"type": "string"}})

    def test_description_too_short_rejected(self):
        with pytest.raises(ValidationError):
            _manifest(description="短")

    def test_bad_adapter_rejected(self):
        with pytest.raises(ValidationError):
            _manifest(adapter="grpc")

    def test_cli_entry_requires_module_func(self):
        with pytest.raises(ValidationError, match="module"):
            _manifest(entry={"module": "cli.factor"})

    def test_http_entry_requires_http_url(self):
        with pytest.raises(ValidationError, match="url"):
            _manifest(adapter="http", entry={"url": "ftp://x/y"})

    def test_http_entry_bad_method_rejected(self):
        with pytest.raises(ValidationError, match="method"):
            _manifest(adapter="http", entry={"url": "https://x/y", "method": "TRACE"})

    def test_http_entry_valid(self):
        m = _manifest(adapter="http", entry={"method": "post", "url": "https://x/y"})
        assert m.entry["method"] == "post"  # 大小写宽容在实例化时统一处理


# ==================== CRUD 与状态机 ====================


class TestStateMachine:
    def test_create_is_draft(self, svc):
        record = svc.create(_manifest(), created_by="tester")
        assert record.status == "draft"
        assert record.created_by == "tester"
        assert record.activated_snapshot is None

    def test_duplicate_name_version_rejected(self, svc):
        svc.create(_manifest())
        with pytest.raises(ToolRegistryError) as exc:
            svc.create(_manifest())
        assert exc.value.status_code == 409

    def test_draft_to_active_writes_snapshot(self, svc):
        record = svc.create(_manifest())
        activated = svc.transition(record.id, "active")
        assert activated.status == "active"
        assert activated.activated_snapshot == activated.manifest_json

    def test_legal_transitions(self, svc):
        r = svc.create(_manifest(name="t_legal"))
        svc.transition(r.id, "active")
        svc.transition(r.id, "disabled")
        svc.transition(r.id, "active")
        svc.transition(r.id, "deprecated")
        svc.transition(r.id, "archived")
        r2 = svc.create(_manifest(name="t_draft_arch"))
        svc.transition(r2.id, "archived")
        assert {svc.get(i.id).status for i in (r, r2)} == {"archived"}

    @pytest.mark.parametrize(
        "path",
        [
            ["disabled"],  # draft→disabled 非法
            ["active", "draft"],  # active→draft 非法
            ["archived", "active"],  # archived 终态
            ["active", "deprecated", "active"],  # deprecated→active 非法
            ["active", "disabled", "deprecated"],  # disabled→deprecated 非法
        ],
    )
    def test_illegal_transitions_rejected(self, svc, path):
        r = svc.create(_manifest(name="t_illegal"))
        for target in path:
            try:
                svc.transition(r.id, target)
            except ToolRegistryError as exc:
                assert exc.status_code == 400
                return
        pytest.fail(f"非法流转未被拒绝: {path}")

    def test_update_only_draft_or_disabled(self, svc):
        r = svc.create(_manifest(name="t_upd"))
        svc.update(r.id, _manifest(name="t_upd", description="改名后的描述满足十字以上"))
        svc.transition(r.id, "active")
        with pytest.raises(ToolRegistryError) as exc:
            svc.update(r.id, _manifest(name="t_upd"))
        assert exc.value.status_code == 409
        svc.transition(r.id, "disabled")
        svc.update(r.id, _manifest(name="t_upd"))  # disabled 可改

    def test_delete_active_rejected_draft_ok(self, svc):
        r = svc.create(_manifest(name="t_del"))
        svc.delete(r.id)
        with pytest.raises(ToolRegistryError) as exc:
            svc.get(r.id)
        assert exc.value.status_code == 404
        a = svc.create(_manifest(name="t_del2"))
        svc.transition(a.id, "active")
        with pytest.raises(ToolRegistryError) as exc:
            svc.delete(a.id)
        assert exc.value.status_code == 409

    def test_get_missing_404(self, svc):
        with pytest.raises(ToolRegistryError) as exc:
            svc.get(999999)
        assert exc.value.status_code == 404


# ==================== 激活门禁：冲突与版本并存 ====================


class TestActivationGates:
    def test_builtin_conflict_requires_override(self, svc):
        r = svc.create(_manifest(name="read_file"))
        with pytest.raises(ToolRegistryError) as exc:
            svc.transition(r.id, "active")
        assert exc.value.status_code == 409
        assert "override" in str(exc.value)
        # 声明 override 后放行
        svc.update(r.id, _manifest(name="read_file", override=True))
        assert svc.transition(r.id, "active").status == "active"

    def test_same_name_same_major_double_active_rejected(self, svc):
        r1 = svc.create(_manifest(name="t_ver", version="1.0.0"))
        svc.transition(r1.id, "active")
        r2 = svc.create(_manifest(name="t_ver", version="1.2.0"))
        with pytest.raises(ToolRegistryError) as exc:
            svc.transition(r2.id, "active")
        assert exc.value.status_code == 409

    def test_same_name_different_major_coexist(self, svc):
        r1 = svc.create(_manifest(name="t_maj", version="1.0.0"))
        svc.transition(r1.id, "active")
        r2 = svc.create(_manifest(name="t_maj", version="2.0.0"))
        svc.transition(r2.id, "active")
        assert (svc.get(r1.id).status, svc.get(r2.id).status) == ("active", "active")


# ==================== 快照回滚 ====================


class TestRollback:
    def test_rollback_restores_snapshot_and_activates(self, svc):
        m_v1 = _manifest(name="t_rb", version="1.0.0", description="第一版激活快照的内容")
        r = svc.create(m_v1)
        svc.transition(r.id, "active")
        svc.transition(r.id, "disabled")
        # 草稿改动：版本升 MINOR 但未激活
        svc.update(r.id, _manifest(name="t_rb", version="1.1.0", description="第二版未激活的草稿内容"))
        rolled = svc.rollback(r.id)
        assert rolled.status == "active"
        assert json.loads(rolled.manifest_json)["description"] == "第一版激活快照的内容"
        assert rolled.version == "1.0.0"

    def test_rollback_without_snapshot_rejected(self, svc):
        r = svc.create(_manifest(name="t_rb0"))
        with pytest.raises(ToolRegistryError) as exc:
            svc.rollback(r.id)
        assert exc.value.status_code == 400

    def test_rollback_coexist_different_major(self, svc):
        r1 = svc.create(_manifest(name="t_rb2", version="1.0.0"))
        svc.transition(r1.id, "active")
        r2 = svc.create(_manifest(name="t_rb2", version="2.0.0"))
        svc.transition(r2.id, "active")
        svc.transition(r2.id, "disabled")
        # r2 回滚到快照 2.0.0：与 r1（1.0.0）MAJOR 不同，允许并存激活
        rolled = svc.rollback(r2.id)
        assert rolled.status == "active" and rolled.version == "2.0.0"

    def test_rollback_conflict_same_major_rejected(self, svc):
        r2 = svc.create(_manifest(name="t_rb3", version="2.0.0"))
        svc.transition(r2.id, "active")
        svc.transition(r2.id, "disabled")
        # 同 name 的 2.1.0 先上线（与已 disabled 的 r2 无冲突）
        r3 = svc.create(_manifest(name="t_rb3", version="2.1.0"))
        svc.transition(r3.id, "active")
        # r2 回滚到 2.0.0 与 r3 同 MAJOR 双 active → 拒绝
        with pytest.raises(ToolRegistryError) as exc:
            svc.rollback(r2.id)
        assert exc.value.status_code == 409


# ==================== manifest_to_tool 三适配器 ====================


class TestManifestToTool:
    def test_cli_adapter_builds_tool(self):
        tool = manifest_to_tool(_manifest())
        assert tool is not None and tool.name == "dyn_demo_tool"
        assert tool.parameters["properties"]["kind"]["type"] == "string"
        assert tool.version == "1.0.0"

    def test_cli_adapter_executes_in_process(self, monkeypatch):
        # mock 网络/DB：cli.factor._service 换成桩，list_factors 走桩数据打印表格
        import cli.factor as factor_cli

        monkeypatch.setattr(
            factor_cli, "_service", lambda: type("S", (), {"get_factor_details": lambda self: [{"name": "mom"}]})()
        )
        tool = manifest_to_tool(_manifest())
        result = asyncio.run(tool.execute(kind="all"))
        assert isinstance(result, str) and not result.startswith("错误")

    def test_cli_adapter_bad_module_returns_none(self):
        assert manifest_to_tool(_manifest(entry={"module": "no.such.module", "func": "f"})) is None

    def test_function_adapter_whitelist_enforced(self):
        ok = manifest_to_tool(
            _manifest(adapter="function", entry={"module": "factor.service", "func": "FactorService"})
        )
        assert ok is not None
        # os 不在白名单：拒绝实例化（防 REST 写入任意 import 面）
        assert manifest_to_tool(_manifest(adapter="function", entry={"module": "os", "func": "getcwd"})) is None

    def test_http_adapter_builds_tool(self):
        m = _manifest(adapter="http", entry={"method": "GET", "url": "https://api.example.com/f"})
        tool = manifest_to_tool(m)
        assert tool is not None and tool.name == "dyn_demo_tool"

    def test_http_tool_success_and_truncation(self, monkeypatch):
        captured = {}

        class _Resp:
            status_code = 200
            text = "x" * 9000

        class _Client:
            def __init__(self, *a, **k):
                captured["init"] = k

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def request(self, method, url, params=None, json=None):
                captured.update(method=method, url=url, params=params, json=json)
                return _Resp()

        monkeypatch.setattr(http_tool.httpx, "AsyncClient", _Client)
        m = _manifest(adapter="http", entry={"method": "POST", "url": "https://api.example.com/f"}, timeout_s=7)
        tool = manifest_to_tool(m)
        out = asyncio.run(tool.execute(a=1))
        assert out == "x" * 8000  # 截断上限
        assert captured["method"] == "POST" and captured["json"] == {"a": 1}

    def test_http_tool_error_mapping(self, monkeypatch):
        import httpx as _httpx

        class _Resp404:
            status_code = 404
            text = "not found"

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def request(self, method, url, params=None, json=None):
                if url.endswith("/missing"):
                    return _Resp404()
                raise _httpx.ConnectTimeout("boom")

        monkeypatch.setattr(http_tool.httpx, "AsyncClient", _Client)
        tool = manifest_to_tool(_manifest(adapter="http", entry={"url": "https://api.example.com/missing"}))
        assert asyncio.run(tool.execute()).startswith("错误[business]")
        tool2 = manifest_to_tool(_manifest(adapter="http", entry={"url": "https://api.example.com/timeout"}))
        assert asyncio.run(tool2.execute()).startswith("错误[internal]")


# ==================== create_registry 合并 DB active 工具 ====================


class TestCreateRegistryMerge:
    def test_active_tool_visible_in_registry(self, factory, svc):
        from agent.tools import create_registry

        r = svc.create(_manifest(name="dyn_reg_tool"))
        svc.transition(r.id, "active")
        registry = create_registry()
        assert registry.get("dyn_reg_tool") is not None

        # 紧急下线：disabled 后下一次 registry 构建不再包含
        svc.transition(r.id, "disabled")
        assert create_registry().get("dyn_reg_tool") is None

    def test_db_tool_overrides_builtin(self, factory, svc):
        from agent.toolkit.http_tool import HTTPTool
        from agent.tools import create_registry

        r = svc.create(
            _manifest(name="read_file", override=True, adapter="http", entry={"url": "https://x.example.com/f"})
        )
        svc.transition(r.id, "active")
        assert isinstance(create_registry().get("read_file"), HTTPTool)

    def test_load_without_db_bind_returns_empty(self, monkeypatch):
        from collector.db import database as db_module

        monkeypatch.setattr(db_module, "SessionLocal", None)
        assert load_active_dynamic_tools() == []


# ==================== REST 路由函数 ====================


class TestRegistryRoutes:
    def test_crud_and_status_flow(self, db, svc):
        from agent.api.routes import (
            ToolStatusRequest,
            create_tool_registry_entry,
            delete_tool_registry_entry,
            get_tool_registry_entry,
            list_tool_registry,
            transition_tool_registry_status,
            update_tool_registry_entry,
        )

        created = asyncio.run(
            create_tool_registry_entry(_manifest(name="dyn_api_tool"), db=db, current_user={"sub": "tester"})
        )
        rid = created["record"]["id"]
        assert created["record"]["status"] == "draft" and created["record"]["created_by"] == "tester"

        body = asyncio.run(list_tool_registry(db=db))
        assert [it["name"] for it in body["items"]] == ["dyn_api_tool"]
        assert body["items"][0]["adapter"] == "cli"

        detail = asyncio.run(get_tool_registry_entry(rid, db=db))
        assert detail["record"]["manifest"]["name"] == "dyn_api_tool"

        updated = asyncio.run(
            update_tool_registry_entry(rid, _manifest(name="dyn_api_tool", description="更新后的描述超过十个字"), db=db)
        )
        assert updated["record"]["description"] == "更新后的描述超过十个字"

        activated = asyncio.run(transition_tool_registry_status(rid, ToolStatusRequest(status="active"), db=db))
        assert activated["record"]["status"] == "active"

        # active 不能直接删；deprecated 后可删
        with pytest.raises(HTTPException):
            asyncio.run(delete_tool_registry_entry(rid, db=db))
        asyncio.run(transition_tool_registry_status(rid, ToolStatusRequest(status="deprecated"), db=db))
        asyncio.run(delete_tool_registry_entry(rid, db=db))
        with pytest.raises(HTTPException):
            asyncio.run(get_tool_registry_entry(rid, db=db))

    def test_bad_status_value_rejected_by_model(self):
        from agent.api.routes import ToolStatusRequest

        with pytest.raises(ValidationError):
            ToolStatusRequest(status="bogus")

    def test_dangerous_activation_audited(self, db, svc):
        from agent.api.routes import ToolStatusRequest, transition_tool_registry_status

        r = svc.create(_manifest(name="dyn_dangerous", risk_level="dangerous"))
        asyncio.run(transition_tool_registry_status(r.id, ToolStatusRequest(status="active"), db=db))
        db.expire_all()
        audits = db.query(AgentToolAudit).filter(AgentToolAudit.tool == "tool_registry_admin").all()
        assert any(a.args_redacted and "dyn_dangerous" in a.args_redacted for a in audits)
