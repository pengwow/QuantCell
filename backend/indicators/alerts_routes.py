"""指标信号提醒路由：规则 CRUD + 手动测试发送（P2-07）。

路由只做参数校验与会话编排，评估逻辑在 indicators/alerts.py；
通知投递复用 common/notifications 统一服务（websocket/email/feishu/wecom）。
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from common.notifications.models import (
    NotificationCategory,
    NotificationChannel,
    NotificationLevel,
)
from common.notifications.service import notification_service
from common.schemas import ApiResponse
from indicators import alerts
from indicators.builtin_alerts import BUILTIN_ALERT_INDICATORS, builtin_definitions
from indicators.executor import IndicatorExecutor
from indicators.models import CustomIndicator, CustomIndicatorBusiness, IndicatorAlertRule
from utils.auth import get_current_user
from utils.db_session import get_db_session
from utils.logger import LogType, get_logger
from utils.rbac import is_guest_user

logger = get_logger(__name__, LogType.APPLICATION)

router = APIRouter(
    prefix="/api/v1/indicators/alerts",
    tags=["指标信号提醒"],
    # router 级统一认证，避免再依赖逐端点声明（此前全部端点匿名可访问）
    dependencies=[Depends(get_current_user)],
)

# 频率上限放宽到 30 天（分钟）：支持前端"小时/天"单位的组合控件
FREQUENCY_MIN = 1
FREQUENCY_MAX = 30 * 24 * 60


class AlertRuleUpsert(BaseModel):
    """创建提醒规则的请求体（只收 instrument_id）。"""

    # 旧字段（symbol/market_type/crypto_type）由服务端从 ID 派生；客户端再传直接 422
    model_config = ConfigDict(extra="forbid")

    # 自定义指标 ID；builtin_id 非空时忽略（存 0）
    indicator_id: int = Field(default=0, description="自定义指标 ID，与 builtin_id 二选一")
    builtin_id: str | None = Field(
        default=None, max_length=50, description="系统内置指标标识（builtin_alerts.py 的 key），与 indicator_id 二选一"
    )
    name: str = Field(default="", max_length=100, description="规则名称")
    instrument_id: str = Field(
        min_length=1, max_length=64, description="标的 ID，如 BTCUSDT.BINANCE / BTCUSDT-PERP.OKX"
    )
    interval: str = Field(min_length=1, max_length=20, description="K线周期，如 1h")
    params: dict[str, Any] = Field(default_factory=dict, description="指标参数")
    plot_name: str = Field(default="", max_length=100, description="监控的 plot 线名，空=第一个")
    op: str = Field(default="gt", pattern="^(gt|lt|cross_up|cross_down)$", description="条件类型")
    threshold: float = Field(default=0.0, description="阈值")
    channels: list[str] = Field(default_factory=lambda: ["websocket"], description="通知渠道")
    frequency: int = Field(default=30, ge=FREQUENCY_MIN, le=FREQUENCY_MAX, description="触发去重窗口（分钟）")
    enabled: bool = Field(default=True, description="是否启用")

    def resolve_target(self) -> tuple[int, str | None]:
        """校验并返回 (indicator_id, builtin_id)：二者互斥且必须有其一。"""
        builtin_id = self.builtin_id or None
        if builtin_id and builtin_id not in BUILTIN_ALERT_INDICATORS:
            raise HTTPException(status_code=400, detail=f"未知内置指标: {builtin_id}")
        if builtin_id and self.indicator_id:
            raise HTTPException(status_code=400, detail="indicator_id 与 builtin_id 只能指定其一")
        if not builtin_id and not self.indicator_id:
            raise HTTPException(status_code=400, detail="必须指定 indicator_id 或 builtin_id")
        return (self.indicator_id if not builtin_id else 0), builtin_id


class AlertRuleUpdate(BaseModel):
    """更新提醒规则：全字段可选，仅更新显式传入的字段。"""

    name: str | None = Field(default=None, max_length=100)
    instrument_id: str | None = Field(default=None, min_length=1, max_length=64)
    interval: str | None = Field(default=None, min_length=1, max_length=20)
    params: dict[str, Any] | None = None
    plot_name: str | None = Field(default=None, max_length=100)
    op: str | None = Field(default=None, pattern="^(gt|lt|cross_up|cross_down)$")
    threshold: float | None = None
    channels: list[str] | None = None
    frequency: int | None = Field(default=None, ge=FREQUENCY_MIN, le=FREQUENCY_MAX)
    enabled: bool | None = None


def validate_channels(channels: list[str]) -> list[NotificationChannel]:
    """渠道名转枚举，非法值统一 400。"""
    try:
        return [NotificationChannel(c) for c in channels]
    except ValueError as e:
        valid = [c.value for c in NotificationChannel]
        raise HTTPException(status_code=400, detail=f"无效通知渠道: {e}，可选值: {valid}") from e


def _resolve_alert_identity(instrument_id: str) -> dict[str, str]:
    """校验标的并派生 legacy 字段（symbol/market_type/crypto_type）。

    只放行能力矩阵 ready 的加密组合；股票/期货提醒未接（指标沙箱按加密 OHLCV 口径）。
    """
    from collector.db.models import CryptoInstrument
    from instrument_ids import InstrumentId, crypto_identity
    from markets.capabilities import ensure_supported
    from markets.catalog import MarketSelectionError

    try:
        raw_symbol, venue, instrument_class = crypto_identity(instrument_id)
        canonical = str(InstrumentId(instrument_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"instrument_id 非法: {exc}") from exc

    with get_db_session() as db:
        row = db.get(CryptoInstrument, canonical)
    if row is None:
        raise HTTPException(status_code=400, detail=f"标的目录里没有 {canonical}")
    if row.status != "active":
        raise HTTPException(status_code=400, detail=f"{canonical} 状态为 {row.status}，不能建提醒")

    try:
        ensure_supported("alert", "crypto", venue, instrument_class)
    except MarketSelectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "instrument_id": canonical,
        # symbol 保留 compact 口径（BTCUSDT），图表/通知深链仍按它回退
        "symbol": raw_symbol,
        "market_type": "crypto",
        "crypto_type": "future" if instrument_class == "swap" else "spot",
    }


def _rule_to_dict(row: IndicatorAlertRule) -> dict[str, Any]:
    """ORM 行转 API dict（JSON 文本字段解包）。"""
    return {
        "id": row.id,
        "indicator_id": row.indicator_id,
        "builtin_id": row.builtin_id,
        "name": row.name or "",
        "instrument_id": row.instrument_id,
        "symbol": row.symbol,
        "interval": row.interval,
        "market_type": row.market_type,
        "crypto_type": row.crypto_type,
        "params": json.loads(row.params) if row.params else {},
        "plot_name": row.plot_name or "",
        "op": row.op,
        "threshold": float(row.threshold) if row.threshold is not None else 0.0,
        "channels": json.loads(row.channels) if row.channels else [],
        "frequency": row.frequency,
        "enabled": bool(row.enabled),
        "last_fired_at": row.last_fired_at.isoformat() + "Z" if row.last_fired_at else None,
        "created_at": row.created_at.isoformat() + "Z" if row.created_at else None,
    }


def _get_rule_row_or_404(db, rule_id: int) -> IndicatorAlertRule:
    row = db.get(IndicatorAlertRule, rule_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"提醒规则不存在: {rule_id}")
    return row


def _assert_indicator_exists(indicator_id: int) -> None:
    with get_db_session() as db:
        if db.get(CustomIndicator, indicator_id) is None:
            raise HTTPException(status_code=404, detail=f"指标不存在: {indicator_id}")


def _resolve_rule_code(rule: dict) -> str | None:
    """按规则目标取沙箱代码：内置指标走 builtin_alerts 模板，否则查自定义指标。"""
    builtin_code = BUILTIN_ALERT_INDICATORS.get(rule.get("builtin_id") or "", {}).get("code")
    if builtin_code:
        return builtin_code
    return CustomIndicatorBusiness.get_code(rule["indicator_id"])


@router.get(
    "/builtins",
    summary="内置指标定义",
    description="返回可创建提醒规则的系统内置指标（key/名称/描述/plot 线/默认参数）。",
)
async def list_builtin_indicators():
    return ApiResponse(code=0, message="ok", data=builtin_definitions())


# 下列 4 个端点为纯同步 ORM 操作，用 def 让 FastAPI 调度到线程池执行，
# 避免同步 DB 往返阻塞事件循环（async def 内跑同步 Session 会挂起整个 loop）


@router.get(
    "", summary="提醒规则列表", description="按 indicator_id 或 builtin_id 过滤（可选），返回指标信号提醒规则。"
)
def list_alert_rules(indicator_id: int | None = None, builtin_id: str | None = None):
    with get_db_session() as db:
        stmt = select(IndicatorAlertRule).order_by(IndicatorAlertRule.id.desc())
        if indicator_id is not None:
            stmt = stmt.where(IndicatorAlertRule.indicator_id == indicator_id)
        if builtin_id:
            stmt = stmt.where(IndicatorAlertRule.builtin_id == builtin_id)
        rows = db.scalars(stmt).all()
        return ApiResponse(code=0, message="ok", data=[_rule_to_dict(r) for r in rows])


@router.post("", summary="创建提醒规则", description="为指定指标创建信号提醒规则，校验指标存在性与通知渠道合法性。")
def create_alert_rule(request_body: AlertRuleUpsert, http_request: Request):
    if is_guest_user(http_request):
        raise HTTPException(status_code=403, detail="访客无权创建提醒规则")
    validate_channels(request_body.channels)
    indicator_id, builtin_id = request_body.resolve_target()
    if not builtin_id:
        _assert_indicator_exists(indicator_id)
    identity = _resolve_alert_identity(request_body.instrument_id)
    with get_db_session() as db:
        row = IndicatorAlertRule(
            indicator_id=indicator_id,
            builtin_id=builtin_id,
            name=request_body.name,
            **identity,
            interval=request_body.interval,
            params=json.dumps(request_body.params, ensure_ascii=False),
            plot_name=request_body.plot_name,
            op=request_body.op,
            threshold=request_body.threshold,
            channels=json.dumps(request_body.channels),
            frequency=request_body.frequency,
            enabled=request_body.enabled,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        logger.info(
            f"创建提醒规则: id={row.id} indicator_id={row.indicator_id} {row.instrument_id} {row.interval} {row.op}"
        )
        return ApiResponse(code=0, message="已创建", data=_rule_to_dict(row))


@router.put("/{rule_id}", summary="更新提醒规则", description="更新规则字段；enabled=false 即暂停提醒。")
def update_alert_rule(rule_id: int, request_body: AlertRuleUpdate, http_request: Request):
    if is_guest_user(http_request):
        raise HTTPException(status_code=403, detail="访客无权更新提醒规则")
    updates = request_body.model_dump(exclude_unset=True)
    if "channels" in updates:
        validate_channels(updates["channels"])
    identity = _resolve_alert_identity(updates.pop("instrument_id")) if "instrument_id" in updates else {}
    with get_db_session() as db:
        row = _get_rule_row_or_404(db, rule_id)
        for field, value in identity.items():
            setattr(row, field, value)
        for field, value in updates.items():
            if field == "params":
                row.params = json.dumps(value, ensure_ascii=False)
            elif field == "channels":
                row.channels = json.dumps(value)
            else:
                setattr(row, field, value)
        db.commit()
        db.refresh(row)
        return ApiResponse(code=0, message="已更新", data=_rule_to_dict(row))


@router.delete("/{rule_id}", summary="删除提醒规则")
def delete_alert_rule(rule_id: int, http_request: Request):
    if is_guest_user(http_request):
        raise HTTPException(status_code=403, detail="访客无权删除提醒规则")
    with get_db_session() as db:
        row = _get_rule_row_or_404(db, rule_id)
        db.delete(row)
        db.commit()
        logger.info(f"删除提醒规则: id={rule_id}")
        return ApiResponse(code=0, message="已删除", data={"id": rule_id})


@router.post(
    "/{rule_id}/test", summary="测试发送提醒", description="按当前数据评估一次并强制发送测试通知（不写入去重窗口）。"
)
async def test_alert_rule(rule_id: int):
    with get_db_session() as db:
        row = _get_rule_row_or_404(db, rule_id)
        rule = alerts._rule_snapshot(row)
    # 内置指标走 builtin_alerts 模板，其余从 Business 侧取（与执行器同一读取口径）
    code = _resolve_rule_code(rule)
    if not code:
        raise HTTPException(status_code=404, detail=f"指标不存在或已删除: {rule['indicator_id']}")

    # fetch_kline_bars 同步读 parquet，放线程池避免阻塞事件循环
    bars = await asyncio.to_thread(alerts.fetch_kline_bars, rule)
    executor = IndicatorExecutor(timeout=10.0)
    try:
        evaluation = await alerts.evaluate_rule(rule, code, executor, bars)
    finally:
        await executor.close()
    title, message = alerts.build_alert_texts(rule, evaluation)
    channels = validate_channels(rule["channels"])
    send_result = await notification_service.send_notification(
        title=f"[测试] {title}",
        content=message,
        level=NotificationLevel.WARNING,
        category=NotificationCategory.ALERT,
        channels=channels,
        metadata={"rule_id": rule_id, "triggered": bool(evaluation.get("triggered")), "test": True},
    )
    return ApiResponse(
        code=0,
        message="测试发送完成",
        data={"evaluation": evaluation, "send_result": send_result, "notified_at": datetime.now(UTC).isoformat()},
    )


class AlertPreviewRequest(BaseModel):
    """预演请求：规则尚未保存，直接携带 Upsert 载荷评估。"""

    rule: AlertRuleUpsert = Field(description="未保存的规则载荷（与创建接口同 schema）")
    send: bool = Field(default=False, description="true=按所选渠道真实发送；false=仅返回消息预览")


def _upsert_to_snapshot(rule_in: AlertRuleUpsert, identity: dict[str, str]) -> dict[str, Any]:
    """未落库的 Upsert 载荷转评估快照（字段口径与 alerts._rule_snapshot 对齐）。"""
    return {
        "id": 0,
        "indicator_id": rule_in.indicator_id,
        "builtin_id": rule_in.builtin_id,
        "name": rule_in.name,
        "symbol": identity["symbol"],
        "instrument_id": identity["instrument_id"],
        "interval": rule_in.interval,
        "market_type": identity["market_type"],
        "crypto_type": identity["crypto_type"],
        "params": rule_in.params,
        "plot_name": rule_in.plot_name,
        "op": rule_in.op,
        "threshold": rule_in.threshold,
        "channels": rule_in.channels,
        "frequency": rule_in.frequency,
        "last_fired_at": None,
    }


@router.post(
    "/preview",
    summary="预演提醒规则（新建弹窗用）",
    description="按当前K线评估一次未保存的规则：send=false 返回消息预览；send=true 按所选渠道真实发送测试通知。",
)
async def preview_alert_rule(request_body: AlertPreviewRequest, http_request: Request):
    if is_guest_user(http_request):
        raise HTTPException(status_code=403, detail="访客无权预演提醒规则")
    rule_in = request_body.rule
    # 与创建接口同一目标校验口径（互斥 + 内置 key 合法）
    rule_in.resolve_target()
    identity = _resolve_alert_identity(rule_in.instrument_id)
    rule = _upsert_to_snapshot(rule_in, identity)
    # 内置指标走 builtin_alerts 模板，其余从 Business 侧取（与执行器/测试发送同一读取口径）
    code = _resolve_rule_code(rule)
    if not code:
        raise HTTPException(status_code=404, detail=f"指标不存在或已删除: {rule['indicator_id']}")

    # fetch_kline_bars 同步读 parquet，放线程池避免阻塞事件循环
    bars = await asyncio.to_thread(alerts.fetch_kline_bars, rule)
    executor = IndicatorExecutor(timeout=10.0)
    try:
        evaluation = await alerts.evaluate_rule(rule, code, executor, bars)
    finally:
        await executor.close()
    title, message = alerts.build_alert_texts(rule, evaluation)
    data: dict[str, Any] = {
        "evaluation": evaluation,
        "preview": {"title": title, "content": message, "channels": rule["channels"]},
    }
    if request_body.send:
        channels = validate_channels(rule["channels"])
        data["send_result"] = await notification_service.send_notification(
            title=f"[测试] {title}",
            content=message,
            level=NotificationLevel.WARNING,
            category=NotificationCategory.ALERT,
            channels=channels,
            metadata={"rule_id": 0, "triggered": bool(evaluation.get("triggered")), "preview": True},
        )
    return ApiResponse(code=0, message="预演完成" if request_body.send else "预览生成", data=data)
