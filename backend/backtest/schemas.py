"""
回测模块数据模型

定义回测API的请求和响应数据结构。

包含模型:
    - 回测配置模型
    - 策略配置模型
    - 回测结果模型
    - 数据完整性检查模型

作者: QuantCell Team
版本: 1.0.0
日期: 2026-02-12
"""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from common.schemas import ApiResponse, PaginationRequest


class BaseSchema(BaseModel):
    """基础模型类"""

    class Config:
        from_attributes = True


class CffexIfAccountConfig(BaseSchema):
    """期货固定保证金/费用假设（CFFEX 股指与六所商品期货共用同一组字段）。

    费率/保证金率是用户显式给出的固定假设，不是历史逐日真实规则；合约乘数与
    最小跳动来自目录/合约规格，不在这里重复配置。
    """

    model_config = {"extra": "forbid"}

    margin_rate: float = Field(default=0.1, gt=0, le=1, description="开仓保证金率（固定假设）")
    maintenance_margin_rate: float = Field(default=0.1, gt=0, le=1, description="日终维持保证金率（固定假设）")
    open_fee_rate: float = Field(default=0.000023, ge=0, le=1, description="开仓费率（按成交名义价值）")
    close_fee_rate: float = Field(default=0.000023, ge=0, le=1, description="平昨费率")
    close_today_fee_rate: float = Field(default=0.00023, ge=0, le=1, description="平今费率")
    delivery_fee_rate: float = Field(default=0.000023, ge=0, le=1, description="现金交割费率")


class InstrumentMarginSpec(BaseSchema):
    """单合约保证金设置（仅加密永续回测生效）。"""

    # 旧 margin_specs[].symbol 不能被忽略后悄悄退回默认杠杆。
    model_config = {"extra": "forbid"}

    instrument_id: str = Field(
        ...,
        min_length=1,
        description="统一标的 ID（SYMBOL.VENUE），必须在 instrument_ids 列表内",
        json_schema_extra={"example": "BTCUSDT-PERP.BINANCE"},
    )
    leverage: float = Field(default=1.0, ge=1, le=125, description="杠杆倍数（1~125，服务层再按品种真实上限校验）")
    margin_mode: Literal["isolated", "cross"] = Field(
        default="cross", description="保证金模式：isolated 逐仓 / cross 全仓"
    )


class BacktestConfig(BaseSchema):
    """
    回测配置模型

    Attributes:
        instrument_ids: 回测统一标的 ID 列表（SYMBOL.VENUE）
        interval: K线周期
        start_time: 开始时间
        end_time: 结束时间
        initial_cash: 初始资金
        capital_mode: 资金使用方式（per_symbol 各品种独立资金池 / shared 组合共享资金池）
        commission: 手续费率
        exclusive_orders: 是否取消未完成订单
        engine_type: 回测引擎类型 (default/event)
        leverage: LEGACY 全局杠杆（保证金未启用时的总名义预算）
        margin_specs: 每品种杠杆与保证金模式（仅加密永续）
        asset_class: 资产类别 crypto / stock / futures
        venue: 交易所（BINANCE / XSHG / CFFEX 等），必须与标的 Venue 一致
        auto_download: 是否自动下载缺失数据
        ignore_missing: 是否忽略缺失数据
        show_progress: 是否显示进度
    """

    # 不接受 symbols= / trading_mode= 等旧请求别名；历史任务 JSON 只在迁移边界处理。
    model_config = {"extra": "forbid"}

    asset_class: Literal["crypto", "stock", "futures"] = Field(
        ...,
        description="资产类别：crypto / stock / futures；与 venue、instrument_ids 必须一致",
        json_schema_extra={"example": "crypto"},
    )
    venue: str = Field(
        ...,
        min_length=2,
        description="交易所：BINANCE / OKX / XSHG / XSHE / CFFEX 等；必须与所有标的的 Venue 一致",
        json_schema_extra={"example": "BINANCE"},
    )
    instrument_ids: list[str] = Field(
        default_factory=list,
        description="统一标的 ID 列表（SYMBOL.VENUE）；与 pool_id 必须且只能提供其一",
        json_schema_extra={"example": ["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"]},
    )
    pool_id: int | None = Field(
        default=None,
        ge=1,
        description="自选组 ID：给定后以组内当前成分作为回测标的，与 instrument_ids 二选一；成分在服务端映射为统一 ID",
        json_schema_extra={"example": None},
    )
    interval: str = Field(
        default="1d",
        description="K线周期",
        json_schema_extra={"example": "1d"},
    )
    start_time: str = Field(
        ...,
        description="开始时间",
        json_schema_extra={"example": "2023-01-01 00:00:00"},
    )
    end_time: str = Field(
        ...,
        description="结束时间",
        json_schema_extra={"example": "2023-12-31 23:59:59"},
    )
    initial_cash: float = Field(
        default=10000.0,
        ge=0,
        description="初始资金",
        json_schema_extra={"example": 10000.0},
    )
    capital_mode: Literal["per_symbol", "shared"] = Field(
        default="per_symbol",
        description="资金使用方式：per_symbol=各品种独立资金池（每品种各拿一份 initial_cash）；shared=组合共享资金池（单账户，总名义敞口受 initial_cash×leverage 约束）",
        json_schema_extra={"example": "per_symbol"},
    )
    commission: float = Field(
        default=0.001,
        ge=0,
        le=1,
        description="手续费率（兼容字段；A 股未单独配置 commission_rate 时作为券商佣金）",
        json_schema_extra={"example": 0.001},
    )
    exclusive_orders: bool = Field(
        default=True,
        description="是否取消未完成订单",
        json_schema_extra={"example": True},
    )
    engine_type: str = Field(
        default="event",
        description="回测引擎类型 (default/event)",
        json_schema_extra={"example": "event"},
    )
    leverage: float = Field(
        default=1.0,
        ge=1,
        description="LEGACY：全局杠杆，仅在 capital_mode=shared 且 margin_specs 为空时作为总名义敞口预算；启用 margin_specs 后由每品种杠杆接管",
        json_schema_extra={"example": 1.0},
    )
    auto_download: bool = Field(
        default=True,
        description="是否自动下载缺失数据",
        json_schema_extra={"example": True},
    )
    ignore_missing: bool = Field(
        default=False,
        description="是否忽略缺失数据，允许不完整数据继续回测",
        json_schema_extra={"example": False},
    )
    show_progress: bool = Field(
        default=False,
        description="是否显示进度",
        json_schema_extra={"example": False},
    )
    factor_names: list[str] | None = Field(
        default=None,
        description="回测使用的因子名列表（来自因子库，仅可计算因子）；null=不使用因子",
        json_schema_extra={"example": ["momentum_5d"]},
    )
    commission_rate: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="A 股券商佣金率（买卖双向）；None 时回退 commission",
        json_schema_extra={"example": 0.00025},
    )
    runner: Literal["kernel", "legacy", "rust", "python"] = Field(
        default="kernel",
        description="回测执行路径；A 股仅支持 kernel，legacy/rust/python 缺少 T+1/整手语义",
    )
    stamp_duty_rate: float = Field(
        default=0.0,
        ge=0,
        le=1,
        description="A 股卖出印花税率（仅卖出收取；由调用方按历史区间显式配置，不硬编码）",
        json_schema_extra={"example": 0.0005},
    )
    transfer_fee_rate: float = Field(
        default=0.0,
        ge=0,
        le=1,
        description="A 股过户费率（买卖双向；由调用方按历史区间显式配置）",
        json_schema_extra={"example": 0.00001},
    )
    regulatory_fee_rate: float = Field(
        default=0.0,
        ge=0,
        le=1,
        description="美股监管费率（仅卖出收取，SEC/TAF 等；由调用方按历史区间显式配置，不硬编码）",
        json_schema_extra={"example": 0.00002},
    )
    margin_specs: list[InstrumentMarginSpec] = Field(
        default_factory=list,
        description="每品种杠杆与保证金模式；空=不启用保证金模拟（仅在加密永续下允许非空）",
    )
    futures_account: CffexIfAccountConfig | None = Field(
        default=None,
        description="期货固定保证金/费用假设；仅 asset_class=futures（CFFEX 股指/商品期货）可用",
    )

    @model_validator(mode="after")
    def _validate_instruments_source(self) -> BacktestConfig:
        """标的来源二选一；归一化 ID，并校验 Venue 属于该资产类别。"""
        from instrument_ids import InstrumentId

        from .markets import CRYPTO_VENUES, FUTURES_VENUES, STOCK_VENUES

        has_instruments = bool(self.instrument_ids)
        has_pool = self.pool_id is not None
        if has_instruments and has_pool:
            raise ValueError("instrument_ids 与 pool_id 只能提供其一")
        if not has_instruments and not has_pool:
            raise ValueError("instrument_ids 与 pool_id 必须提供其一")
        self.instrument_ids = [str(InstrumentId(value)) for value in self.instrument_ids]
        self.venue = self.venue.strip().upper()
        allowed = {
            "crypto": CRYPTO_VENUES,
            "stock": STOCK_VENUES,
            "futures": FUTURES_VENUES,
        }[self.asset_class]
        if self.venue not in allowed:
            # stock 的未知证券 venue 交给 profile 注册表报“尚未接入”；但明显属于
            # 其他资产类别的已知 venue 保留原有“不支持 venue”文案。
            defer_to_profile = (
                self.asset_class == "stock"
                and bool(self.venue)
                and self.venue not in (set(CRYPTO_VENUES) | set(FUTURES_VENUES))
            )
            if not defer_to_profile:
                raise ValueError(f"{self.asset_class} 不支持 venue={self.venue}，可选 {', '.join(allowed)}")
        return self

    @model_validator(mode="after")
    def _validate_market_constraints(self) -> BacktestConfig:
        """按资产类别校验周期/资金/费用/保证金；不查行情是否存在。"""
        if self.asset_class == "stock":
            if self.interval != "1d":
                raise ValueError("A 股回测当前仅支持 interval=1d（日线）")
            if self.capital_mode != "per_symbol":
                raise ValueError("A 股回测当前仅支持 capital_mode=per_symbol（各标的独立现金池）")
            if self.margin_specs:
                raise ValueError("A 股回测不支持杠杆/保证金配置")
            if self.runner != "kernel":
                raise ValueError("A 股回测仅支持 runner=kernel（legacy/rust/python 缺少 T+1/整手语义）")
            # venue → profile（cn_a / 未来 us）；函数内 import 避免 API 契约层
            # 在模块加载时拉起 market 的 pandas/akshare 重依赖。
            from market.base import profile_for_venue
            from market.cn_a.profile import CN_A_PROFILE  # 触发注册
            from market.us.profile import US_PROFILE  # 触发注册

            profile = profile_for_venue(self.venue)
            profile.validate_request_dates(self.start_time, self.end_time)
            if self.instrument_ids:
                venues = {profile.parse(value).venue for value in self.instrument_ids}
                if len(venues) > 1:
                    raise ValueError("A 股多标的首轮仅支持同 venue（全部 XSHG 或全部 XSHE）")
                if self.venue not in venues:
                    raise ValueError(f"标的 venue {sorted(venues)} 与请求 venue={self.venue} 不一致")
            return self

        if self.asset_class == "futures":
            if self.interval != "1d":
                raise ValueError("期货回测仅支持 interval=1d")
            if self.capital_mode != "per_symbol":
                raise ValueError("期货回测仅支持 capital_mode=per_symbol（逐合约独立资金池）")
            if self.runner != "kernel":
                raise ValueError("期货回测仅支持 runner=kernel")
            if self.margin_specs:
                raise ValueError("期货使用 futures_account 固定保证金率，不支持加密杠杆 margin_specs")
            if self.leverage != 1.0:
                raise ValueError("期货回测不支持 leverage，请使用 futures_account.margin_rate")
            if self.futures_account is None:
                # 固定假设必须由请求显式确认，避免把默认值伪装成历史真实费率。
                raise ValueError("期货回测必须提供 futures_account 保证金与费用假设")
            from market.base import profile_for_venue
            from market.cffex_if.profile import CFFEX_IF_PROFILE
            from market.cn_futures.profile import CN_FUTURES_PROFILE
            from market.cn_futures.share import is_main_series

            profile = profile_for_venue(self.venue)
            invalid = []
            venues = set()
            for value in self.instrument_ids:
                if is_main_series(value):
                    raise ValueError(
                        f"main_series_not_backtestable: {value} 是主力连续序列，"
                        "不是可回测的具体合约；请选择带年月的合约（如 RB2705.SHFE）"
                    )
                try:
                    venues.add(profile.parse(value).venue)
                except ValueError:
                    invalid.append(value)
            if invalid:
                raise ValueError(f"期货回测仅支持带年月且已接入的合约，非法标的: {invalid}")
            if len(venues) > 1:
                raise ValueError("期货多标的首轮仅支持同 venue")
            return self

        if self.futures_account is not None:
            raise ValueError("futures_account 仅适用于 asset_class=futures 的期货回测")

        if self.asset_class == "crypto" and self.instrument_ids:
            from .markets import resolve_selection

            selection = resolve_selection("crypto", self.venue, self.instrument_ids)
            if selection.instrument_class == "spot" and self.margin_specs:
                raise ValueError("现货回测不支持杠杆/保证金配置，请选择永续合约")
        return self

    @model_validator(mode="after")
    def _validate_margin_specs(self) -> BacktestConfig:
        """保证金配置的跨字段校验：模式、品种归属、重复项。"""
        if not self.margin_specs:
            return self
        if self.asset_class != "crypto":
            raise ValueError("杠杆与保证金仅在加密永续回测下可用")
        from instrument_ids import InstrumentId

        allowed = set(self.instrument_ids)
        seen: set[str] = set()
        for item in self.margin_specs:
            item.instrument_id = str(InstrumentId(item.instrument_id))
            if self.pool_id is None and item.instrument_id not in allowed:
                raise ValueError(f"margin_specs 中的 {item.instrument_id} 不在回测标的列表内")
            if item.instrument_id in seen:
                raise ValueError(f"margin_specs 中 {item.instrument_id} 重复配置")
            seen.add(item.instrument_id)
        return self


class StrategyConfig(BaseSchema):
    """
    策略配置模型

    Attributes:
        strategy_name: 策略名称
        params: 策略参数
    """

    # 禁止旧 strategy_params_by_symbol 被静默忽略；新请求必须使用 instrument 键。
    model_config = {"extra": "forbid"}

    strategy_name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="策略名称",
        json_schema_extra={"example": "SmaCross"},
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="策略参数",
        json_schema_extra={"example": {"n1": 10, "n2": 20}},
    )
    strategy_params_by_instrument: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="按统一标的 ID 覆盖参数（{INSTRUMENT_ID: {param: value}}）；与 params 合并后逐标的生效",
        json_schema_extra={"example": {"BTCUSDT.BINANCE": {"fast_period": 10}}},
    )


class BacktestRunRequest(BaseSchema):
    """
    执行回测请求模型

    Attributes:
        strategy_config: 策略配置
        backtest_config: 回测配置
    """

    strategy_config: StrategyConfig = Field(
        ...,
        description="策略配置",
    )
    backtest_config: BacktestConfig = Field(
        ...,
        description="回测配置",
    )

    @model_validator(mode="after")
    def _validate_param_override_instruments(self) -> BacktestRunRequest:
        from instrument_ids import InstrumentId

        overrides = self.strategy_config.strategy_params_by_instrument or {}
        normalized = {str(InstrumentId(key)) for key in overrides}
        # pool 成分在 routes 层查库后才展开，归属校验在该处补齐。
        if self.backtest_config.pool_id is None:
            allowed = set(self.backtest_config.instrument_ids)
            unknown = normalized - allowed
            if unknown:
                raise ValueError(
                    f"strategy_params_by_instrument 中的 {sorted(unknown)} 不在回测标的列表内，否则这些覆盖永远不会生效"
                )
        return self


class TradeItem(BaseSchema):
    """
    交易记录项模型

    Attributes:
        EntryTime: 开仓时间
        ExitTime: 平仓时间
        EntryPrice: 开仓价格
        ExitPrice: 平仓价格
        Size: 交易数量
        PnL: 盈亏
        ReturnPct: 收益率(%)
        Direction: 方向(多/空)
    """

    EntryTime: str = Field(..., description="开仓时间")
    ExitTime: str = Field(..., description="平仓时间")
    EntryPrice: float = Field(..., ge=0, description="开仓价格")
    ExitPrice: float = Field(..., ge=0, description="平仓价格")
    Size: float = Field(..., description="交易数量")
    PnL: float = Field(..., description="盈亏")
    ReturnPct: float = Field(..., description="收益率(%)")
    Direction: str = Field(..., description="方向(多/空)")


class EquityPoint(BaseSchema):
    """
    资金曲线点模型

    Attributes:
        timestamp: 时间戳
        equity: 资金权益
        drawdown: 回撤
        drawdown_pct: 回撤百分比
    """

    timestamp: Any = Field(..., description="时间戳")
    equity: float = Field(..., ge=0, description="资金权益")
    drawdown: float = Field(..., description="回撤")
    drawdown_pct: float = Field(..., description="回撤百分比")


class BacktestResult(BaseSchema):
    """
    回测结果详情模型

    Attributes:
        task_id: 任务ID
        strategy_name: 策略名称
        backtest_config: 回测配置
        metrics: 回测指标
        trades: 交易记录列表
        equity_curve: 资金曲线数据
        strategy_data: 策略指标数据
    """

    task_id: str = Field(..., description="任务ID")
    strategy_name: str = Field(..., description="策略名称")
    backtest_config: BacktestConfig = Field(..., description="回测配置")
    metrics: dict[str, Any] = Field(..., description="回测指标")
    trades: list[dict[str, Any]] = Field(..., description="交易记录列表")
    equity_curve: list[dict[str, Any]] = Field(..., description="资金曲线数据")
    strategy_data: list[dict[str, Any]] = Field(
        default_factory=list,
        description="策略指标数据",
    )


class MultiBacktestResult(BaseSchema):
    """
    多货币对回测结果汇总

    Attributes:
        task_ids: 所有子任务ID
        total_metrics: 汇总指标
        results: 各货币对回测结果
    """

    task_ids: list[str] = Field(..., description="所有子任务ID")
    total_metrics: dict[str, Any] = Field(..., description="汇总指标")
    results: list[BacktestResult] = Field(..., description="各货币对回测结果")


class BacktestRunResponse(ApiResponse):
    """
    执行回测响应模型

    Attributes:
        data: 响应数据，包含任务ID
    """

    data: dict[str, Any] | None = Field(
        default=None,
        description="响应数据，包含任务ID",
    )


class BacktestAnalyzeRequest(BaseSchema):
    """
    回测结果分析请求模型

    Attributes:
        backtest_id: 回测任务ID
    """

    backtest_id: str = Field(
        ...,
        min_length=1,
        description="回测任务ID",
    )


class BacktestAnalyzeResponse(ApiResponse):
    """
    回测结果分析响应模型

    Attributes:
        data: 回测详细结果
    """

    data: BacktestResult | None = Field(default=None, description="回测详细结果")


class BacktestListResponse(ApiResponse):
    """
    回测历史列表响应

    Attributes:
        data: 回测列表数据
    """

    data: dict[str, Any] | None = Field(default=None, description="回测列表数据")


class BacktestDeleteRequest(BaseSchema):
    """
    删除回测请求模型

    Attributes:
        backtest_id: 回测ID
    """

    backtest_id: str = Field(
        ...,
        min_length=1,
        description="回测ID",
    )


class BacktestStopRequest(BaseSchema):
    """
    终止回测请求模型

    Attributes:
        task_id: 回测任务ID
    """

    task_id: str = Field(
        ...,
        min_length=1,
        description="回测任务ID",
    )


class StrategyConfigRequest(BaseSchema):
    """
    策略配置请求模型

    Attributes:
        strategy_name: 策略名称
        params: 策略参数
    """

    strategy_name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="策略名称",
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="策略参数",
    )


class DataIntegrityCheckRequest(BaseSchema):
    """
    数据完整性检查请求模型

    Attributes:
        symbol: 交易对符号
        interval: 时间周期
        start_time: 开始时间
        end_time: 结束时间
        market_type: 市场类型
        crypto_type: 加密货币类型
    """

    symbol: str = Field(
        ...,
        min_length=1,
        max_length=50,
        description="交易对符号",
    )
    interval: str = Field(
        ...,
        min_length=1,
        max_length=10,
        description="时间周期",
    )
    start_time: str = Field(
        ...,
        description="开始时间",
    )
    end_time: str = Field(
        ...,
        description="结束时间",
    )
    market_type: str = Field(
        default="crypto",
        description="市场类型",
    )
    crypto_type: str = Field(
        default="spot",
        description="加密货币类型",
    )


class MissingRange(BaseSchema):
    """
    缺失时间段模型

    Attributes:
        start: 开始时间
        end: 结束时间
    """

    start: str = Field(..., description="开始时间")
    end: str = Field(..., description="结束时间")


class QualityIssue(BaseSchema):
    """
    数据质量问题模型

    Attributes:
        type: 问题类型
        column: 相关列名
        count: 问题数量
        message: 问题描述
    """

    type: str = Field(..., description="问题类型")
    column: str | None = Field(default=None, description="相关列名")
    count: int | None = Field(default=None, ge=0, description="问题数量")
    message: str = Field(..., description="问题描述")


class DataIntegrityResult(BaseSchema):
    """
    数据完整性检查结果模型

    Attributes:
        is_complete: 是否完整
        total_expected: 期望数据条数
        total_actual: 实际数据条数
        missing_count: 缺失条数
        missing_ranges: 缺失时间段列表
        quality_issues: 数据质量问题列表
        coverage_percent: 覆盖率百分比
    """

    is_complete: bool = Field(..., description="是否完整")
    total_expected: int = Field(..., ge=0, description="期望数据条数")
    total_actual: int = Field(..., ge=0, description="实际数据条数")
    missing_count: int = Field(..., ge=0, description="缺失条数")
    missing_ranges: list[MissingRange] = Field(
        default_factory=list,
        description="缺失时间段列表",
    )
    quality_issues: list[QualityIssue] = Field(
        default_factory=list,
        description="数据质量问题列表",
    )
    coverage_percent: float = Field(..., ge=0, le=100, description="覆盖率百分比")


class DataIntegrityCheckResponse(ApiResponse):
    """
    数据完整性检查响应模型

    Attributes:
        data: 检查结果
    """

    data: DataIntegrityResult | None = Field(default=None, description="检查结果")


class DataDownloadProgress(BaseSchema):
    """
    数据下载进度模型

    Attributes:
        task_id: 任务ID
        symbol: 交易对符号
        interval: 时间周期
        status: 状态
        progress: 进度百分比
        message: 状态消息
        created_at: 创建时间
        updated_at: 更新时间
        error: 错误信息
    """

    task_id: str = Field(..., description="任务ID")
    symbol: str = Field(..., description="交易对符号")
    interval: str = Field(..., description="时间周期")
    status: str = Field(..., description="状态: pending, downloading, completed, failed")
    progress: float = Field(..., ge=0, le=100, description="进度百分比")
    message: str = Field(..., description="状态消息")
    created_at: str = Field(..., description="创建时间")
    updated_at: str = Field(..., description="更新时间")
    error: str | None = Field(default=None, description="错误信息")


class DataDownloadResponse(ApiResponse):
    """
    数据下载响应模型

    Attributes:
        data: 下载进度信息
    """

    data: DataDownloadProgress | None = Field(default=None, description="下载进度信息")


# ==================== 回测进度相关模型 ====================


class BacktestProgressStage(BaseSchema):
    """
    回测进度阶段模型

    Attributes:
        status: 阶段状态 (pending, running, completed, failed)
        progress: 进度百分比 (0-100)
        message: 状态消息
    """

    status: str = Field(default="pending", description="阶段状态")
    progress: float = Field(default=0.0, ge=0.0, le=100.0, description="进度百分比")
    message: str | None = Field(default=None, description="状态消息")


class DataPrepProgressDetail(BacktestProgressStage):
    """
    数据准备阶段详细进度模型

    Attributes:
        current_step: 当前步骤 (checking, downloading, loading)
        checked_instruments: 已检查标的数量
        total_instruments: 总标的数量
        downloading: 下载进度信息
    """

    current_step: str = Field(default="checking", description="当前步骤")
    checked_instruments: int = Field(default=0, ge=0, description="已检查标的数量")
    total_instruments: int = Field(default=0, ge=0, description="总标的数量")
    downloading: dict[str, Any] | None = Field(default=None, description="下载进度信息")


class ExecutionProgressDetail(BacktestProgressStage):
    """
    执行阶段详细进度模型

    Attributes:
        current_instrument_id: 当前处理的完整标的 ID
        completed_instruments: 已完成标的数量
        total_instruments: 总标的数量
    """

    current_instrument_id: str = Field(default="", description="当前处理的完整标的 ID")
    completed_instruments: int = Field(default=0, ge=0, description="已完成标的数量")
    total_instruments: int = Field(default=0, ge=0, description="总标的数量")


class ErrorInfoDetail(BaseSchema):
    """
    错误信息详细模型

    Attributes:
        stage: 发生错误的阶段
        message: 错误消息
    """

    stage: str = Field(..., description="发生错误的阶段")
    message: str = Field(..., description="错误消息")


class BacktestProgressData(BaseSchema):
    """
    回测进度数据模型

    Attributes:
        task_id: 任务ID
        status: 任务状态 (pending, running, completed, failed)
        current_stage: 当前阶段 (data_prep, execution, analysis, completed)
        overall_progress: 总体进度百分比
        data_prep: 数据准备阶段进度
        execution: 执行阶段进度
        analysis: 结果统计阶段进度
        error: 错误信息
        created_at: 创建时间
        updated_at: 更新时间
    """

    task_id: str = Field(..., description="任务ID")
    status: str = Field(default="pending", description="任务状态")
    current_stage: str = Field(default="data_prep", description="当前阶段")
    overall_progress: float = Field(default=0.0, ge=0.0, le=100.0, description="总体进度百分比")
    data_prep: DataPrepProgressDetail = Field(default_factory=DataPrepProgressDetail, description="数据准备阶段进度")
    execution: ExecutionProgressDetail = Field(default_factory=ExecutionProgressDetail, description="执行阶段进度")
    analysis: BacktestProgressStage = Field(default_factory=BacktestProgressStage, description="结果统计阶段进度")
    error: ErrorInfoDetail | None = Field(default=None, description="错误信息")
    created_at: str = Field(default="", description="创建时间")
    updated_at: str = Field(default="", description="更新时间")


class BacktestProgressResponse(ApiResponse):
    """
    回测进度查询响应模型

    Attributes:
        data: 回测进度数据
    """

    data: BacktestProgressData | None = Field(default=None, description="回测进度数据")
