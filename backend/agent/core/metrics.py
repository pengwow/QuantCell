"""Agent 工具指标聚合（spec: unify-agent-tool-integration Task 9）。

基于 agent_tool_audit 审计表，按「工具 × 日」聚合调用量、成功率、拦截次数与
耗时分位数，供 GET /api/v1/agent/tools/metrics 端点做工具健康度观测。
"""

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agent.models import AgentToolAudit

#: 聚合窗口上限（天），与路由参数校验同口径，防止误传大值触发全表扫描
MAX_DAYS = 90


def _percentile(sorted_values: list[int], p: float) -> float | None:
    """最近秩（nearest-rank）分位数：取升序列表中第 ceil(p% × n) 个值。

    ponytail: SQLite 无原生分位数函数，这里把每组（工具×日）的 duration 列表
    取回 Python 再排序统计。前提是单工具单日审计量在数千行内（当前审计写入
    频率远达不到该量级）；若未来量级上来，应改为 SQL 侧分桶近似或引入
    percentile 扩展，而不是继续加大内存排序。
    """
    if not sorted_values:
        return None
    k = max(1, math.ceil(p / 100 * len(sorted_values)))
    return float(sorted_values[k - 1])


def get_tool_metrics(db: Session, tool_name: str | None = None, days: int = 7) -> dict:
    """按「工具 × 日」聚合最近 ``days`` 天的工具调用审计。

    参数:
        db: 数据库会话（路由层注入，便于单测直接传测试库 session）
        tool_name: 精确工具名；None 表示聚合全部工具
        days: 聚合窗口天数，越界时截断到 [1, MAX_DAYS]

    返回结构化 dict::

        {
          "days": 7, "tool_name": None,
          "items": [
            {"date": "2026-12-03", "tool": "get_klines", "calls": 10,
             "success_rate": 0.8, "blocked": 1, "p50_ms": 50.0, "p95_ms": 100.0},
            ...
          ]
        }

    口径说明:
    - success_rate = result_status == "success" 的行数 / calls，保留 4 位小数；
    - blocked = result_status 以 "blocked" 开头（blocked_approval / blocked_scope）；
    - p50/p95 仅统计 duration_ms 非 NULL 的行；当日无有效耗时则为 None；
    - items 按工具名升序、日期降序；无数据时 items 为空列表。
    """
    days = max(1, min(days, MAX_DAYS))
    # 库列 created_at 为 UTC naive（SQLite func.now()），窗口边界同口径
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)

    conds = [AgentToolAudit.created_at >= cutoff]
    if tool_name:
        conds.append(AgentToolAudit.tool == tool_name)

    rows = db.execute(
        select(
            func.date(AgentToolAudit.created_at),
            AgentToolAudit.tool,
            AgentToolAudit.result_status,
            AgentToolAudit.duration_ms,
        ).where(*conds)
    ).all()

    # (tool, date) -> [calls, success, blocked, durations]
    groups: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0, 0, []])
    for day, tool, status, duration in rows:
        g = groups[(tool, day)]
        g[0] += 1
        if status == "success":
            g[1] += 1
        elif status and status.startswith("blocked"):
            g[2] += 1
        if duration is not None:
            g[3].append(duration)

    items = [
        {
            "date": day,
            "tool": tool,
            "calls": calls,
            "success_rate": round(success / calls, 4) if calls else 0.0,
            "blocked": blocked,
            "p50_ms": _percentile(durations, 50),
            "p95_ms": _percentile(durations, 95),
        }
        for (tool, day), (calls, success, blocked, durations) in groups.items()
    ]
    # 两次稳定排序：先日期降序（近→远），再工具升序
    items.sort(key=lambda it: it["date"], reverse=True)
    items.sort(key=lambda it: it["tool"])

    return {"days": days, "tool_name": tool_name, "items": items}
