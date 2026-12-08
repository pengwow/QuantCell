"""
Worker API数据模型定义

定义Pydantic请求和响应模型
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from markets.catalog import AssetClass, InstrumentClass

from .vocab import PositionSide, Side


class InstrumentsConfig(BaseModel):
    """统一合约身份配置。"""

    type: str = Field(default="instruments", description="配置类型: instruments-直接标的, pool-自选组")
    instrument_ids: list[str] = Field(default_factory=list, description="完整标的 ID 列表，如 BTCUSDT.BINANCE")
    pool_id: int | None = Field(None, description="自选组ID")
    pool_name: str | None = Field(None, description="自选组名称")


class TradingConfig(BaseModel):
    """交易配置：市场身份与执行环境分离。"""

    model_config = ConfigDict(extra="forbid")

    asset_class: AssetClass = Field(..., description="资产类别: crypto/stock/futures")
    venue: str = Field(..., description="交易所 Venue，如 BINANCE")
    instrument_class: InstrumentClass = Field(..., description="合约类别: spot/swap/equity/futures")
    instruments_config: InstrumentsConfig = Field(
        default_factory=lambda: InstrumentsConfig(type="instruments", instrument_ids=[], pool_id=None, pool_name=None),
        description="统一标的配置",
    )
    interval: str = Field(default="1h", description="K线周期（canonical 键，旧名 timeframe 已废弃）")
    trading_mode: str = Field(default="paper", description="交易模式: paper/testnet/live")
    migration_status: str | None = Field(default=None, description="存量迁移标记；不参与执行")
    migration_error: str | None = Field(default=None, description="存量迁移失败原因；不参与执行")

    @field_validator("venue")
    @classmethod
    def _normalize_venue(cls, value: str) -> str:
        normalized = str(value or "").strip().upper()
        if not normalized:
            raise ValueError("venue 不能为空")
        return normalized

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_timeframe(cls, data):
        """API 双接受：旧客户端仍可发 timeframe，映射为 interval。双键期随迁移退役后移除。"""
        if isinstance(data, dict) and "timeframe" in data:
            data = dict(data)
            timeframe = data.pop("timeframe")
            data.setdefault("interval", timeframe)
        return data


class WorkerBase(BaseModel):
    """Worker基础模型"""

    name: str = Field(..., description="Worker名称", min_length=1, max_length=100)
    description: str | None = Field(None, description="Worker描述")
    strategy_id: int | None = Field(default=None, description="关联策略ID")


class WorkerCreate(WorkerBase):
    """创建Worker请求模型"""

    # extra="forbid"：拒绝任何未声明的扁平字段，防止旧协议字段被静默忽略
    model_config = ConfigDict(extra="forbid")

    # 策略相关字段
    strategy_file_name: str | None = Field(
        default=None,
        description="策略文件名称（如 grid_order_validation.py），当 strategy_id 在数据库中找不到时使用",
    )
    strategy_name: str | None = Field(
        default=None,
        description="策略名称（冗余存储，用于在 strategy_id 失效时通过名称查找策略）",
    )

    # 交易配置（唯一交易参数入口）。必填：缺省时请求直接 422，
    # 而不是静默落库空配置（symbols 为空）直到启动期才暴露问题。
    trading_config: TradingConfig = Field(..., description="交易配置")
    # 其他配置
    env_vars: dict[str, str] | None = Field(default=None, description="环境变量")
    config: dict[str, Any] | None = Field(default=None, description="Worker配置")
    # 创建时的策略参数覆盖，落库到 config['strategy_params']；合并序：策略行参数 < worker params（spec §6）
    params: dict[str, Any] | None = Field(default=None, description="创建时的策略参数覆盖（空值字段由调用方过滤掉）")
    params_by_instrument: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="按完整 instrument_id 的策略参数覆盖，落库到 config['strategy_params_by_instrument']",
    )

    @model_validator(mode="after")
    def _validate_param_override_membership(self) -> WorkerCreate:
        from instrument_ids import InstrumentId

        overrides = self.params_by_instrument or {}
        if not overrides:
            return self
        allowed = set(self.trading_config.instruments_config.instrument_ids)
        if not allowed:
            raise ValueError("配置参数覆盖前必须先展开明确的 instrument_ids，不能仅指定自选组")
        normalized = {str(InstrumentId(key)) for key in overrides}
        unknown = normalized - allowed
        if unknown:
            raise ValueError(f"参数覆盖标的 {sorted(unknown)} 不属于 trading_config 标的 {sorted(allowed)}")
        return self

    # 归属用户ID（P1-07 工人属地）：服务端创建时从 JWT sub 提取注入，前端无需传；
    # 声明在此是为了显式接受该字段（extra="forbid"），历史数据为 None
    owner_id: int | None = Field(default=None, description="归属用户ID（服务端注入）")


class WorkerUpdate(BaseModel):
    """更新Worker请求模型"""

    # extra="forbid"：拒绝任何未声明的扁平字段（trading_mode/symbols 等），防止静默失效
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, description="Worker名称")
    description: str | None = Field(None, description="Worker描述")
    strategy_id: int | None = Field(None, description="关联策略ID")
    strategy_file_name: str | None = Field(None, description="策略文件名称")
    strategy_name: str | None = Field(
        None,
        description="策略名称（冗余存储，用于在 strategy_id 失效时通过名称查找策略）",
    )
    # 交易配置（唯一交易参数入口）
    trading_config: TradingConfig | None = Field(None, description="交易配置")
    # 其他配置（config 是真实 ORM 列，前端编辑弹窗仍提交资金/杠杆等配置）
    config: dict[str, Any] | None = Field(None, description="Worker配置")


class WorkerConfigUpdate(BaseModel):
    """部分更新Worker配置"""

    config: dict[str, Any] = Field(..., description="更新的配置项")


class StrategyInfo(BaseModel):
    """策略信息"""

    id: int = Field(..., description="策略ID")
    name: str = Field(..., description="策略名称")
    description: str | None = Field(None, description="策略描述")
    strategy_type: str = Field(default="default", description="策略类型: default")
    version: str = Field(default="1.0.0", description="策略版本")


class WorkerResponse(WorkerBase):
    """Worker响应模型"""

    id: int = Field(..., description="Worker ID")
    status: str = Field(..., description="Worker状态")
    pid: int | None = Field(None, description="进程ID")
    # 交易配置
    trading_config: TradingConfig | None = Field(None, description="交易配置")
    config: dict[str, Any] | None = Field(None, description="Worker配置")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")
    started_at: datetime | None = Field(None, description="启动时间")
    stopped_at: datetime | None = Field(None, description="停止时间")
    total_profit: float | None = Field(None, description="总收益")
    strategy_info: StrategyInfo | None = Field(None, description="关联策略信息")

    class Config:
        from_attributes = True


class WorkerListResponse(BaseModel):
    """Worker列表响应"""

    items: list[WorkerResponse] = Field(..., description="Worker列表")
    total: int = Field(..., description="总数")
    page: int = Field(..., description="当前页")
    page_size: int = Field(..., description="每页大小")


class WorkerCommand(BaseModel):
    """Worker控制命令"""

    command: str = Field(..., description="命令: start/stop/pause/resume/restart")
    params: dict[str, Any] | None = Field(None, description="命令参数")


class WorkerStartRequest(BaseModel):
    """启动请求（POST /workers/{id}/start 的可选 body；无 body = 全默认启动）"""

    ref_price: float | None = Field(None, description="启动参考价（锚定并固化价格计划；缺省时计划落 pending）")
    # 多标的启动参考价（启动确认弹窗逐标的采集）；与 ref_price 并存，ref_prices 优先
    ref_prices: dict[str, float | None] | None = Field(
        None,
        description="多标的启动参考价 {instrument_id: price}，缺价标的传 null（该标的固化落 pending，不阻断其他标的）",
    )


class WorkerParamOverridesUpdate(BaseModel):
    """按标的参数覆盖更新（PUT /workers/{id}/strategy/param-overrides，整体替换）"""

    overrides: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="{instrument_id: {param: value}}，键由服务端校验为完整 SYMBOL.VENUE"
    )


class WorkerStatusResponse(BaseModel):
    """Worker状态响应"""

    worker_id: int = Field(..., description="Worker ID")
    status: str = Field(..., description="当前状态")
    pid: int | None = Field(None, description="进程ID")
    uptime: float | None = Field(None, description="运行时间(秒)")
    last_heartbeat: datetime | None = Field(None, description="最后心跳时间")
    is_healthy: bool = Field(..., description="是否健康")


class WorkerMetrics(BaseModel):
    """Worker性能指标"""

    worker_id: int = Field(..., description="Worker ID")
    network_in: int = Field(..., description="网络流入字节数")
    network_out: int = Field(..., description="网络流出字节数")
    active_tasks: int = Field(..., description="活跃任务数")
    timestamp: datetime = Field(..., description="采集时间")


class WorkerLogEntry(BaseModel):
    """Worker日志条目"""

    id: int = Field(..., description="日志ID")
    worker_id: int = Field(..., description="Worker ID")
    level: str = Field(..., description="日志级别")
    message: str = Field(..., description="日志内容")
    source: str | None = Field(None, description="日志来源")
    timestamp: datetime = Field(..., description="日志时间")

    class Config:
        from_attributes = True


class StrategyDeployRequest(BaseModel):
    """策略部署请求"""

    strategy_id: int = Field(..., description="策略ID")
    parameters: dict[str, Any] | None = Field(None, description="策略参数")
    auto_start: bool = Field(default=False, description="是否自动启动")


class StrategyParameter(BaseModel):
    """策略参数"""

    param_name: str = Field(..., description="参数名")
    param_value: Any = Field(..., description="参数值")
    param_type: str = Field(..., description="参数类型")
    description: str | None = Field(None, description="参数描述")
    min_value: float | None = Field(None, description="最小值")
    max_value: float | None = Field(None, description="最大值")
    editable: bool = Field(default=True, description="是否可编辑")


class StrategyParameterUpdate(BaseModel):
    """策略参数更新"""

    parameters: dict[str, Any] = Field(..., description="参数键值对")


class PositionInfo(BaseModel):
    """持仓信息"""

    instrument_id: str = Field(..., description="统一标的 ID")
    side: PositionSide = Field(..., description="持仓方向（canonical 小写）: long/short/both")
    quantity: float = Field(..., description="持仓数量")
    entry_price: float = Field(..., description="入场价格")
    current_price: float = Field(..., description="当前价格")
    unrealized_pnl: float = Field(..., description="未实现盈亏")
    unrealized_pnl_pct: float = Field(..., description="未实现盈亏百分比")
    timestamp: datetime = Field(..., description="时间")


class OrderInfo(BaseModel):
    """订单信息"""

    order_id: str = Field(..., description="订单ID")
    instrument_id: str = Field(..., description="统一标的 ID")
    side: Side = Field(..., description="方向（canonical 小写）: buy/sell")
    order_type: str = Field(..., description="订单类型")
    quantity: float = Field(..., description="数量")
    price: float | None = Field(None, description="价格")
    status: str = Field(..., description="订单状态")
    filled_quantity: float = Field(..., description="已成交数量")
    created_at: datetime = Field(..., description="创建时间")


class BatchOperationRequest(BaseModel):
    """批量操作请求"""

    worker_ids: list[int] = Field(..., description="Worker ID列表")
    operation: str = Field(..., description="操作: start/stop/restart")


class BatchOperationResponse(BaseModel):
    """批量操作响应"""

    success: list[int] = Field(..., description="成功的Worker ID")
    failed: dict[int, str] = Field(..., description="失败的Worker ID及原因")
    total: int = Field(..., description="总数")


class ApiResponse(BaseModel):
    """通用API响应"""

    code: int = Field(default=0, description="状态码: 0成功, 非0失败")
    message: str = Field(default="success", description="响应消息")
    data: Any | None = Field(None, description="响应数据")


class WorkerCloneRequest(BaseModel):
    """克隆Worker请求"""

    new_name: str = Field(..., description="新Worker名称")
    copy_config: bool = Field(default=True, description="是否复制配置")
    copy_parameters: bool = Field(default=True, description="是否复制参数")


class HealthCheckResponse(BaseModel):
    """健康检查响应"""

    worker_id: int = Field(..., description="Worker ID")
    status: str = Field(..., description="状态")
    is_healthy: bool = Field(..., description="是否健康")
    last_heartbeat: datetime | None = Field(None, description="最后心跳")
    uptime: float | None = Field(None, description="运行时间")
    checks: dict[str, bool] = Field(..., description="各项检查状态")


class TradingSummary(BaseModel):
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0
    total_pnl: float = 0.0
    total_profit: float = 0.0
    total_loss: float = 0.0
    profit_factor: float = 0.0
    average_profit: float = 0.0
    average_loss: float = 0.0
    largest_profit: float = 0.0
    largest_loss: float = 0.0
    total_volume: float = 0.0
    total_fees: float = 0.0
    trading_days: int = 0
    daily_average_trades: float = 0.0


class PositionSummary(BaseModel):
    total_positions: int = 0
    long_positions: int = 0
    short_positions: int = 0
    total_value: float = 0.0
    total_unrealized_pnl: float = 0.0
    total_margin_used: float = 0.0
    positions: list[dict[str, Any]] = []


class PnLDistribution(BaseModel):
    bins: list[float] = []
    counts: list[int] = []
    mean: float = 0.0
    median: float = 0.0
    std: float = 0.0


class TradeHistoryChart(BaseModel):
    dates: list[str] = []
    cumulative_pnl: list[float] = []
    daily_pnl: list[float] = []
    trade_count: list[int] = []


class OverviewMetrics(BaseModel):
    """Worker 总览（Overview）聚合指标
    合并自原 performance + trading_summary 字段。
    """

    # 基础收益
    total_pnl: float = 0.0
    total_profit: float = 0.0
    total_loss: float = 0.0
    net_profit: float = 0.0
    return_rate: float = 0.0  # 收益率（百分比），后续按窗口计算
    # 胜率与盈亏
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    profit_loss_ratio: float = 0.0
    average_profit: float = 0.0
    average_loss: float = 0.0
    largest_profit: float = 0.0
    largest_loss: float = 0.0
    # 风险指标
    max_drawdown: float = 0.0
    sharpe_ratio: float = 0.0
    # 规模指标
    total_volume: float = 0.0
    total_fees: float = 0.0
    trading_days: int = 0
    daily_average_trades: float = 0.0
    # 窗口元信息
    window: str = "30d"


class OverviewResponse(BaseModel):
    """Worker 总览响应：聚合指标 + 时间序列 + 分布"""

    metrics: OverviewMetrics
    cumulative_pnl_series: TradeHistoryChart
    pnl_distribution: PnLDistribution
    window: str = "30d"


class RiskControlUpsert(BaseModel):
    """Worker 人工风控配置 upsert。

    全部数值字段 Optional；调用方必须把用户「未填」以 None 显式传入——
    表内历史 ORM default 非零，靠缺省无法区分「用户清空」。
    """

    enabled: bool
    max_position_pct: float | None = Field(default=None, gt=0, le=1, description="仓位名义额占权益比例上限")
    max_position_size: float | None = Field(default=None, gt=0, description="仓位名义额绝对值上限")
    daily_loss_amount: float | None = Field(default=None, gt=0, description="日亏绝对额上限")
    daily_loss_limit: float | None = Field(default=None, gt=0, le=1, description="日亏比例上限（占初始权益）")
    max_drawdown: float | None = Field(default=None, gt=0, le=1, description="最大回撤比例上限")
    max_leverage: float | None = Field(default=None, ge=1, le=200, description="最大杠杆")
    circuit_breaker_cooldown_secs: int | None = Field(default=None, ge=0, le=604800, description="熔断冷却秒数")


class RiskControlOut(BaseModel):
    """风控配置查询/推送结果

    除状态元数据外必须携带全部 7 个数值字段：编辑弹窗打开时要按保存值回填表单，
    enabled=False 停用后「字段值保留、重开原值回填」的语义依赖这些列可读回。
    """

    worker_id: int
    enabled: bool
    max_position_pct: float | None = None
    max_position_size: float | None = None
    daily_loss_amount: float | None = None
    daily_loss_limit: float | None = None
    max_drawdown: float | None = None
    max_leverage: float | None = None
    circuit_breaker_cooldown_secs: int | None = None
    updated_at: datetime | None = None
    applied: Literal["hot", "on_start"] | None = None  # hot=运行中已热更；on_start=重启/启动时生效
