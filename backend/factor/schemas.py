"""
因子计算模块数据模型

定义因子计算相关的Pydantic数据模型。

模型列表：
    - FactorAddRequest: 添加因子请求
    - FactorCalculateRequest: 计算单因子请求
    - FactorCalculateMultiRequest: 计算多因子请求
    - FactorValidateRequest: 验证因子表达式请求
    - FactorCorrelationRequest: 计算因子相关性请求
    - FactorStatsRequest: 获取因子统计请求
    - FactorICRequest: 计算IC请求
    - FactorIRRequest: 计算IR请求
    - FactorGroupAnalysisRequest: 分组分析请求
    - FactorMonotonicityRequest: 单调性检验请求
    - FactorStabilityRequest: 稳定性检验请求
    - FactorData: 因子数据模型
    - FactorResult: 因子计算结果模型
    - FactorInfo: 因子信息模型

验证规则：
    - 时间格式：YYYY-MM-DD
    - 周期 interval：15m/1h/4h/1d 等 K 线周期；candle_type：spot/future
    - 窗口单位为 K 线根数
    - 计算方法：spearman, pearson

作者: QuantCell Team
创建日期: 2024-01-01
"""

import re
from typing import Any

from pydantic import BaseModel, Field, model_validator, validator


class BaseSchema(BaseModel):
    """基础模型"""

    class Config:
        """Pydantic配置"""

        json_encoders = {}
        from_attributes = True


# 自定义表达式因子可人工归档的分类：与内置因子元数据的 category 取值对齐，custom 为兜底。
# llm_composite 不入白名单：合成因子分类由来源派生，详情页只读不可改。
# llm_code 是代码因子（LLM 挖掘/研究采纳）的默认分类，必须可人工选回，否则改错后下拉无原值可恢复。
EDITABLE_FACTOR_CATEGORIES = (
    "custom",
    "price",
    "momentum",
    "volatility",
    "volume_price",
    "technical",
    "fundamental",
    # 2026-12 因子增补批次新增类别：情绪 / 宏观 / 另类（当前多为占位因子，待接外部数据源）
    "sentiment",
    "macro",
    "alternative",
    # LLM 挖掘/研究采纳的代码因子默认归此类；不加入则详情页下拉无法选回原值
    "llm_code",
)


def _check_category(v: str | None) -> str | None:
    """校验分类取值；None 表示不指定（落库时按 custom 兜底）。"""
    if v is None:
        return v
    if v not in EDITABLE_FACTOR_CATEGORIES:
        msg = f"未知因子分类: {v}；可选: {list(EDITABLE_FACTOR_CATEGORIES)}"
        raise ValueError(msg)
    return v


class FactorAddRequest(BaseSchema):
    """
    添加因子请求模型

    Attributes:
        factor_name: 因子名称
        expression: 因子表达式，用于计算因子值
        category: 因子分类，缺省则按 custom 归档
    """

    factor_name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="因子名称",
        example="my_factor",
    )
    expression: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="因子表达式，用于计算因子值",
        example="close - open",
    )
    category: str | None = Field(
        default=None,
        max_length=50,
        description="因子分类，缺省为 custom",
        example="momentum",
    )
    description: str | None = Field(
        default="",
        max_length=300,
        description="人类可读说明（可选）",
        example="5 日动量",
    )
    label: str | None = Field(
        default=None,
        max_length=200,
        description="中文展示名（可选）；缺省用 factor_name",
        example="5 日动量",
    )

    @validator("factor_name")
    def validate_factor_name(cls, v: str) -> str:
        """验证因子名称"""
        if not v.strip():
            msg = "因子名称不能为空"
            raise ValueError(msg)
        return v.strip()

    @validator("expression")
    def validate_expression(cls, v: str) -> str:
        """验证因子表达式"""
        if not v.strip():
            msg = "因子表达式不能为空"
            raise ValueError(msg)
        return v.strip()

    @validator("category")
    def validate_category(cls, v: str | None) -> str | None:
        """验证因子分类"""
        return _check_category(v)


class FactorCalculateBase(BaseSchema):
    """因子计算公共参数：标的 + K线周期 + 时间范围。"""

    instruments: list[str] = Field(
        default_factory=list,
        description="交易对列表；与 pool_id 必须且只能提供其一",
        example=["BTCUSDT", "ETHUSDT"],
    )
    pool_id: int | None = Field(
        default=None,
        ge=1,
        description="自选组 ID：给定后以组内当前成分作为计算标的，与 instruments 二选一",
    )
    interval: str = Field(default="1h", min_length=1, description="K线周期，如 15m/1h/4h/1d")
    candle_type: str = Field(default="spot", description="市场类型：spot/future")
    start_time: str | None = Field(default=None, description="开始日期 YYYY-MM-DD，空=全部")
    end_time: str | None = Field(default=None, description="结束日期 YYYY-MM-DD，空=至今")

    @model_validator(mode="after")
    def validate_instruments_source(self) -> FactorCalculateBase:
        """标的来源二选一：instruments 与 pool_id（自选组）必须且只能提供其一。

        pool_id 解析成标的列表发生在 routes 层（需查库），这里只做入口把关。
        """
        has_instruments = bool(self.instruments)
        has_pool = self.pool_id is not None
        if has_instruments and has_pool:
            raise ValueError("instruments 与 pool_id 只能提供其一")
        if not has_instruments and not has_pool:
            raise ValueError("instruments 与 pool_id 必须提供其一")
        return self

    @validator("candle_type")
    def validate_candle_type(cls, v: str) -> str:
        """校验市场类型"""
        if v not in {"spot", "future"}:
            raise ValueError("candle_type 必须为 spot 或 future")
        return v


class FactorCalculateRequest(FactorCalculateBase):
    """单因子计算请求"""

    factor_name: str = Field(..., min_length=1, max_length=100, description="因子名称")


class FactorCalculateMultiRequest(FactorCalculateBase):
    """多因子计算请求"""

    factor_names: list[str] = Field(
        ...,
        min_items=1,
        description="因子名称列表",
        example=["momentum_5d", "rsi_14d"],
    )


class FactorAnalyzeRequest(FactorCalculateBase):
    """一站式因子分析请求（窗口单位为 K 线根数）"""

    factor_name: str = Field(..., min_length=1, max_length=100, description="因子名称")
    method: str = Field(default="spearman", description="相关性方法：spearman/pearson")
    n_groups: int = Field(default=5, ge=2, le=10, description="分组数量")
    window: int = Field(default=20, ge=5, le=252, description="滚动窗口（K线根数）")
    forward: int = Field(default=1, ge=1, le=120, description="前瞻收益的K线根数")
    horizons: list[int] | None = Field(
        default=None,
        description="自定义衰减滞后（K线根数，1-120、最多20个）；null 用默认 1/2/3/5/10",
    )
    cost_bps: float = Field(default=0.0, ge=0.0, le=1000.0, description="单边交易成本（基点），用于分位组合费后净值")

    @validator("method")
    def validate_method(cls, v: str) -> str:
        """校验相关性方法"""
        if v not in {"spearman", "pearson"}:
            raise ValueError("method 必须为 spearman 或 pearson")
        return v

    @validator("horizons")
    def validate_horizons(cls, v: list[int] | None) -> list[int] | None:
        """衰减滞后范围/数量校验；返回去重升序结果。"""
        if v is None:
            return None
        if not v or len(v) > 20:
            raise ValueError("horizons 至少 1 个、最多 20 个")
        if any(not isinstance(h, int) or h < 1 or h > 120 for h in v):
            raise ValueError("horizons 每个值必须是 1-120 的整数")
        return sorted(set(v))


class FactorCompareRequest(FactorCalculateBase):
    """多因子对比：2-5 个因子共用一组分析参数。"""

    factor_names: list[str] = Field(
        ...,
        min_length=2,
        max_length=5,
        description="参与对比的因子名（2-5 个，仅可计算因子）",
    )
    method: str = Field(default="spearman", description="相关性方法：spearman/pearson")
    n_groups: int = Field(default=5, ge=2, le=10, description="分组数量")
    window: int = Field(default=20, ge=5, le=252, description="滚动窗口（K线根数）")
    forward: int = Field(default=1, ge=1, le=120, description="前瞻收益的K线根数")
    horizons: list[int] | None = Field(
        default=None,
        description="自定义衰减滞后（K线根数，1-120、最多20个）；null 用默认 1/2/3/5/10",
    )
    cost_bps: float = Field(default=0.0, ge=0.0, le=1000.0, description="单边交易成本（基点），用于分位组合费后净值")
    fdr_method: str | None = Field(
        default=None, description="FDR 校正方法：none/bh/by；null 用全局配置 factor.fdr.method（缺省 bh）"
    )

    @validator("method")
    def validate_compare_method(cls, v: str) -> str:
        """校验相关性方法"""
        if v not in {"spearman", "pearson"}:
            raise ValueError("method 必须为 spearman 或 pearson")
        return v

    @validator("fdr_method")
    def validate_compare_fdr_method(cls, v: str | None) -> str | None:
        """校验 FDR 方法（P1-06）"""
        if v is not None and v not in ("none", "bh", "by"):
            raise ValueError("fdr_method 只支持 none、bh、by")
        return v

    @validator("horizons")
    def validate_compare_horizons(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return None
        if not v or len(v) > 20:
            raise ValueError("horizons 至少 1 个、最多 20 个")
        if any(not isinstance(h, int) or h < 1 or h > 120 for h in v):
            raise ValueError("horizons 每个值必须是 1-120 的整数")
        return sorted(set(v))


class FactorDetail(BaseSchema):
    """因子明细（因子库展示）"""

    name: str
    expression: str
    category: str
    label: str
    builtin: bool
    supported: bool


class FactorValidateRequest(BaseSchema):
    """
    验证因子表达式请求模型

    Attributes:
        expression: 因子表达式，用于验证其语法正确性
    """

    expression: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="因子表达式，用于验证其语法正确性",
        example="close - open",
    )


class FactorCorrelationRequest(BaseSchema):
    """
    计算因子相关性请求模型

    Attributes:
        factor_data: 因子数据，包含不同因子的计算结果
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，包含不同因子的计算结果",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            },
            "factor2": {
                "BTCUSDT": [0.7, 0.8, 0.9],
                "ETHUSDT": [1.0, 1.1, 1.2],
            },
        },
    )


class FactorStatsRequest(BaseSchema):
    """
    获取因子统计信息请求模型

    Attributes:
        factor_data: 因子数据，用于计算统计信息
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，用于计算统计信息",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            }
        },
    )


class FactorICRequest(BaseSchema):
    """
    计算因子IC请求模型

    Attributes:
        factor_data: 因子数据，用于计算IC值
        return_data: 收益率数据，用于计算IC值
        method: 相关性计算方法，支持spearman和pearson
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，用于计算IC值",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            }
        },
    )
    return_data: dict[str, Any] = Field(
        ...,
        description="收益率数据，用于计算IC值",
        example={"BTCUSDT": [0.01, 0.02, 0.03], "ETHUSDT": [0.04, 0.05, 0.06]},
    )
    method: str = Field(
        default="spearman",
        description="相关性计算方法，支持spearman和pearson",
        example="spearman",
    )

    @validator("method")
    def validate_method(cls, v: str) -> str:
        """验证计算方法"""
        allowed_methods = ["spearman", "pearson"]
        if v not in allowed_methods:
            msg = f"计算方法必须是以下之一: {allowed_methods}"
            raise ValueError(msg)
        return v


class FactorIRRequest(BaseSchema):
    """
    计算因子IR请求模型

    Attributes:
        factor_data: 因子数据，用于计算IR值
        return_data: 收益率数据，用于计算IR值
        method: 相关性计算方法，支持spearman和pearson
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，用于计算IR值",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            }
        },
    )
    return_data: dict[str, Any] = Field(
        ...,
        description="收益率数据，用于计算IR值",
        example={"BTCUSDT": [0.01, 0.02, 0.03], "ETHUSDT": [0.04, 0.05, 0.06]},
    )
    method: str = Field(
        default="spearman",
        description="相关性计算方法，支持spearman和pearson",
        example="spearman",
    )


class FactorGroupAnalysisRequest(BaseSchema):
    """
    因子分组分析请求模型

    Attributes:
        factor_data: 因子数据，用于分组分析
        return_data: 收益率数据，用于分组分析
        n_groups: 分组数量，将标的按因子值分为多少组
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，用于分组分析",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            }
        },
    )
    return_data: dict[str, Any] = Field(
        ...,
        description="收益率数据，用于分组分析",
        example={"BTCUSDT": [0.01, 0.02, 0.03], "ETHUSDT": [0.04, 0.05, 0.06]},
    )
    n_groups: int = Field(
        default=5,
        ge=2,
        le=10,
        description="分组数量，将标的按因子值分为多少组",
        example=5,
    )


class FactorMonotonicityRequest(BaseSchema):
    """
    因子单调性检验请求模型

    Attributes:
        factor_data: 因子数据，用于检验单调性
        return_data: 收益率数据，用于检验单调性
        n_groups: 分组数量
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，用于检验单调性",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            }
        },
    )
    return_data: dict[str, Any] = Field(
        ...,
        description="收益率数据，用于检验单调性",
        example={"BTCUSDT": [0.01, 0.02, 0.03], "ETHUSDT": [0.04, 0.05, 0.06]},
    )
    n_groups: int = Field(
        default=5,
        ge=2,
        le=10,
        description="分组数量",
    )


class FactorStabilityRequest(BaseSchema):
    """
    因子稳定性检验请求模型

    Attributes:
        factor_data: 因子数据，用于检验稳定性
        window: 滚动窗口大小
    """

    factor_data: dict[str, Any] = Field(
        ...,
        description="因子数据，用于检验稳定性",
        example={
            "factor1": {
                "BTCUSDT": [0.1, 0.2, 0.3],
                "ETHUSDT": [0.4, 0.5, 0.6],
            }
        },
    )
    window: int = Field(
        default=20,
        ge=5,
        le=252,
        description="滚动窗口大小",
    )


class FactorData(BaseSchema):
    """
    因子数据模型

    Attributes:
        date: 日期
        instrument: 标的
        value: 因子值
    """

    date: str = Field(..., description="日期", example="2023-01-01")
    instrument: str = Field(..., description="标的", example="BTCUSDT")
    value: float = Field(..., description="因子值", example=0.5)


class FactorResult(BaseSchema):
    """
    因子计算结果模型

    Attributes:
        factor_name: 因子名称
        data: 因子数据列表
        shape: 数据形状
    """

    factor_name: str = Field(..., description="因子名称", example="my_factor")
    data: list[FactorData] = Field(..., description="因子数据列表")
    shape: list[int] = Field(..., description="数据形状", example=[100, 5])


class FactorInfo(BaseSchema):
    """
    因子信息模型

    Attributes:
        factor_name: 因子名称
        expression: 因子表达式
        description: 因子描述
    """

    factor_name: str = Field(..., description="因子名称", example="my_factor")
    expression: str = Field(..., description="因子表达式", example="close - open")
    description: str | None = Field(None, description="因子描述")


class LifecycleUpdateRequest(BaseSchema):
    """生命周期流转请求。"""

    status: str = Field(..., min_length=1, max_length=20, description="目标生命周期状态")


class FactorCategoryUpdateRequest(BaseSchema):
    """因子分类更新请求（仅自定义表达式因子可改）。"""

    category: str = Field(..., min_length=1, max_length=50, description="目标分类", example="momentum")

    @validator("category")
    def validate_category(cls, v: str) -> str:
        """验证因子分类"""
        _check_category(v)
        return v


class CodeFactorValidateRequest(BaseSchema):
    """代码因子沙箱校验请求。"""

    code: str = Field(..., min_length=1, max_length=20000, description="待校验的因子 Python 代码")


class CodeFactorAddRequest(BaseSchema):
    """代码因子入库请求。"""

    factor_name: str = Field(..., min_length=1, max_length=100, description="代码因子名（字母开头）")
    code: str = Field(..., min_length=1, max_length=20000, description="因子 Python 代码")
    description: str | None = Field(default="", max_length=300, description="人类可读说明")
    label: str | None = Field(
        default=None,
        max_length=200,
        description="中文展示名（可选）；缺省用 factor_name",
    )
    category: str | None = Field(
        default=None,
        max_length=50,
        description="因子分类；缺省不指定（沿用来源派生的 llm_code，供 LLM 挖掘产出使用）",
        example="momentum",
    )

    @validator("category")
    def validate_category(cls, v: str | None) -> str | None:
        """验证因子分类"""
        return _check_category(v)


class CompositeTrainWindow(BaseSchema):
    """合成因子拟合时的 train 段时间窗（仅记录，重算不参与）。"""

    start: str = Field(..., min_length=1, description="train 段起点 ISO8601")
    end: str = Field(..., min_length=1, description="样本外切点 ISO8601")
    interval: str = Field(..., min_length=1, description="K线周期，如 1h")
    candle_type: str = Field(default="spot", description="市场类型：spot/future")

    @validator("candle_type")
    def validate_composite_candle_type(cls, v: str) -> str:
        if v not in {"spot", "future"}:
            raise ValueError("candle_type 必须为 spot 或 future")
        return v


class CompositeConstituent(BaseSchema):
    """合成因子成分：代码 + train 冻结权重 + train 冻结的逐品种时序统计。"""

    code: str = Field(..., min_length=1, max_length=20000, description="成分因子 Python 代码")
    weight: float = Field(..., description="IC 加权权重（带符号，允许和不为 1）")
    ts_stats: dict[str, dict[str, float]] = Field(
        ...,
        description="train 段逐品种时序统计 {symbol: {mean, std}}",
    )


class FactorCompositeAddRequest(BaseSchema):
    """合成因子入库请求（挖掘结果 → 因子库）。"""

    factor_name: str = Field(..., min_length=1, max_length=100, description="合成因子名（字母开头）")
    description: str | None = Field(default="", max_length=300, description="人类可读说明")
    label: str | None = Field(
        default=None,
        max_length=200,
        description="中文展示名（可选）；缺省用 factor_name",
    )
    constituents: list[CompositeConstituent] = Field(
        ...,
        min_length=2,
        max_length=20,
        description="成分列表（2-20 个，顺序即权重/ts_stats 对应顺序）",
    )
    train_window: CompositeTrainWindow

    @validator("factor_name")
    def validate_composite_name(cls, v: str) -> str:
        if not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,99}$", v or ""):
            raise ValueError("因子名需以字母开头，仅含字母数字下划线，长度 1-100")
        return v

    @validator("constituents")
    def validate_weights_not_all_zero(cls, v: list[CompositeConstituent]) -> list[CompositeConstituent]:
        if not any(c.weight != 0.0 for c in v):
            raise ValueError("合成权重不能全为 0")
        return v


class FactorJobAccepted(BaseSchema):
    """异步任务提交成功响应"""

    job_id: str = Field(..., description="任务 ID")
    status: str = Field(default="pending", description="任务初始状态")


class FactorJobStatusOut(BaseSchema):
    """异步任务状态（不含结果 payload，结果走 /jobs/{id}/result）"""

    job_id: str = Field(..., description="任务 ID")
    kind: str = Field(..., description="任务类型：analyze/compare")
    status: str = Field(..., description="状态：pending/running/completed/failed")
    progress: float = Field(..., description="进度百分比 0-100")
    stage: str | None = Field(default=None, description="当前阶段标识")
    message: str | None = Field(default=None, description="人类可读进度信息")
    error: str | None = Field(default=None, description="失败原因")
    created_at: str | None = Field(default=None, description="创建时间 ISO8601")
    updated_at: str | None = Field(default=None, description="最近更新时间 ISO8601")
