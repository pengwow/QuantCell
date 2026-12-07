"""工具指标聚合单测（spec: unify-agent-tool-integration Task 9）。

沿用 conftest.py 的 in-memory 库夹具（agent_db_engine 为 session 级，行会跨用例累积），
每个用例先清表。created_at 用相对「现在」的时间，配合 service 的 days 窗口语义。
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from agent.core.metrics import get_tool_metrics
from agent.models import AgentToolAudit


@pytest.fixture
def audit_factory(agent_session_factory):
    """清空审计表，返回 sessionmaker（service 测试直接传 db session）。"""
    with agent_session_factory() as db:
        db.query(AgentToolAudit).delete()
        db.commit()
    return agent_session_factory


_NOW = datetime.now(UTC).replace(tzinfo=None)


def _add(
    factory,
    tool: str,
    *,
    status: str = "success",
    age_days: float = 1.0,
    duration_ms: int | None = None,
) -> None:
    with factory() as db:
        db.add(
            AgentToolAudit(
                tool=tool,
                result_status=status,
                duration_ms=duration_ms,
                created_at=_NOW - timedelta(days=age_days),
            )
        )
        db.commit()


def _day_key(age_days: float) -> str:
    """service 侧 func.date(created_at) 的期望值（UTC 日期串）。"""
    return (_NOW - timedelta(days=age_days)).date().isoformat()


class TestGetToolMetrics:
    def test_aggregation_by_tool_and_day(self, audit_factory):
        # 同工具同日：8 success + 1 error + 1 blocked_scope = 10 calls
        durations = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
        for i, d in enumerate(durations):
            status = "success" if i < 8 else ("error" if i == 8 else "blocked_scope")
            _add(audit_factory, "get_klines", status=status, duration_ms=d)
        # 另一工具同日一条，验证分组隔离
        _add(audit_factory, "get_balance", duration_ms=5)

        result = get_tool_metrics(audit_factory(), days=7)
        assert result["days"] == 7
        assert result["tool_name"] is None
        assert len(result["items"]) == 2
        # 工具名升序
        assert [it["tool"] for it in result["items"]] == ["get_balance", "get_klines"]

        k = result["items"][1]
        assert k["date"] == _day_key(1)
        assert k["calls"] == 10
        assert k["success_rate"] == 0.8
        assert k["blocked"] == 1
        # 最近秩：n=10，p50 取第 5 个、p95 取第 10 个
        assert k["p50_ms"] == 50.0
        assert k["p95_ms"] == 100.0

    def test_blocked_covers_all_blocked_statuses(self, audit_factory):
        _add(audit_factory, "exec", status="blocked_approval")
        _add(audit_factory, "exec", status="blocked_scope")
        _add(audit_factory, "exec", status="invalid_params")
        _add(audit_factory, "exec", status="success")

        item = get_tool_metrics(audit_factory())["items"][0]
        assert item["calls"] == 4
        assert item["blocked"] == 2
        assert item["success_rate"] == 0.25

    def test_null_duration_excluded_from_percentiles(self, audit_factory):
        _add(audit_factory, "t", duration_ms=None)
        _add(audit_factory, "t", duration_ms=None)

        item = get_tool_metrics(audit_factory())["items"][0]
        assert item["calls"] == 2
        assert item["p50_ms"] is None
        assert item["p95_ms"] is None

    def test_days_window_excludes_old_rows(self, audit_factory):
        _add(audit_factory, "t", age_days=1)
        _add(audit_factory, "t", age_days=10)

        # 7 天窗口只看到昨天的行
        items = get_tool_metrics(audit_factory(), days=7)["items"]
        assert [it["calls"] for it in items] == [1]
        # 15 天窗口两天各一组
        items = get_tool_metrics(audit_factory(), days=15)["items"]
        assert len(items) == 2

    def test_tool_name_filter(self, audit_factory):
        _add(audit_factory, "get_klines")
        _add(audit_factory, "get_balance")

        result = get_tool_metrics(audit_factory(), tool_name="get_klines")
        assert result["tool_name"] == "get_klines"
        assert [it["tool"] for it in result["items"]] == ["get_klines"]

    def test_empty_returns_empty_list(self, audit_factory):
        result = get_tool_metrics(audit_factory())
        assert result["items"] == []

    def test_multiple_days_sorted_desc(self, audit_factory):
        _add(audit_factory, "t", age_days=3)
        _add(audit_factory, "t", age_days=1)

        items = get_tool_metrics(audit_factory())["items"]
        assert [it["date"] for it in items] == [_day_key(1), _day_key(3)]


class TestMetricsRoute:
    """直接调用路由函数（绕过 FastAPI 依赖注入，参数显式传入）。"""

    def test_route_wraps_service(self, audit_factory):
        from agent.api.routes import query_tool_metrics

        _add(audit_factory, "get_klines", duration_ms=42)
        with audit_factory() as db:
            body = asyncio.run(query_tool_metrics(tool_name=None, days=7, db=db))
        assert body["success"] is True
        assert body["items"][0]["tool"] == "get_klines"
        assert body["items"][0]["p50_ms"] == 42.0
