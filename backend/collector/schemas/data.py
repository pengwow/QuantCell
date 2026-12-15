# 数据相关的Pydantic模型定义


from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from datetime import datetime

# —— 数据类型分类 ——
# mark/index/premium 三类 K 线必须走归档路径(_ARCHIVE_TYPES): 币安数据仓库的
# 日归档 URL 与普通 K 线不同(daily/markPriceKlines 而非 daily/klines),
# 且落盘布局需与归档浏览页的 {market}/{kind}/{symbol} 三层约定一致——
# 若走 BinanceDownloader 会 ① 下载普通成交K线冒充标记价 ② 落盘到
# {kind}/{market}/{symbol}/{interval}, 归档浏览永远扫不到(显示 0)
_KLINE_TYPES = {"kline"}
_ARCHIVE_TYPES = {
    "aggTrades",
    "trades",
    "bookDepth",
    "bookTicker",
    "markPriceKlines",
    "indexPriceKlines",
    "premiumIndexKlines",
}
_DERIV_TYPES = {"fundingRate", "openInterest"}

_FUTURES_ONLY_TYPES = {
    "markPriceKlines",
    "indexPriceKlines",
    "premiumIndexKlines",
    "fundingRate",
    "openInterest",
}

VALID_DATA_TYPES = _KLINE_TYPES | _ARCHIVE_TYPES | _DERIV_TYPES
VALID_MARKETS = {"spot", "um", "cm"}


class DataInfoResponse(BaseModel):
    """数据信息响应模型

    Attributes:
        data_loaded: 数据是否已加载
        calendars: 交易日历信息
        instruments: 成分股信息
        features: 特征信息
        total_instruments: 总成分股数量
        total_features: 总特征数量
    """

    data_loaded: bool = Field(..., description="数据是否已加载")
    calendars: dict[str, list[str]] = Field(default_factory=dict, description="交易日历信息")
    instruments: dict[str, list[str]] = Field(default_factory=dict, description="成分股信息")
    features: dict[str, list[str]] = Field(default_factory=dict, description="特征信息")
    total_instruments: int = Field(default=0, description="总成分股数量")
    total_features: int = Field(default=0, description="总特征数量")


class InstrumentInfoResponse(BaseModel):
    """成分股信息响应模型

    Attributes:
        index_name: 指数名称
        symbols: 股票列表
        count: 股票数量
    """

    index_name: str = Field(..., description="指数名称")
    symbols: list[str] = Field(default_factory=list, description="股票列表")
    count: int = Field(default=0, description="股票数量")


class FeatureInfoResponse(BaseModel):
    """特征信息响应模型

    Attributes:
        symbol: 股票代码
        features: 特征列表
        count: 特征数量
    """

    symbol: str = Field(..., description="股票代码")
    features: list[str] = Field(default_factory=list, description="特征列表")
    count: int = Field(default=0, description="特征数量")


class SymbolFeaturesResponse(BaseModel):
    """股票特征响应模型

    Attributes:
        symbol: 股票代码
        features: 特征列表
        count: 特征数量
    """

    symbol: str = Field(..., description="股票代码")
    features: list[str] = Field(default_factory=list, description="特征列表")
    count: int = Field(default=0, description="特征数量")


class DataResponse(BaseModel):
    """数据响应模型，用于返回具体的特征数据

    Attributes:
        symbol: 股票代码
        feature: 特征名称
        data: 特征数据，格式为{日期: 值}
        count: 数据数量
    """

    symbol: str = Field(..., description="股票代码")
    feature: str = Field(..., description="特征名称")
    data: dict[str, float] = Field(default_factory=dict, description="特征数据，格式为{日期: 值}")
    count: int = Field(default=0, description="数据数量")


class DownloadCryptoRequest(BaseModel):
    """统一采集请求：只认 ``instrument_id``，Venue / 市场 / raw 由标的目录反解。

    旧字段（``symbols`` / ``exchange`` / ``market`` / ``candle_type`` /
    ``asset_class`` / ``save_dir``）一律 422：同时接受两套口径会出现「ID 说
    OKX、exchange 说 BINANCE」的自相矛盾请求，宁可让调用方改一次。
    """

    model_config = ConfigDict(extra="forbid")

    instrument_ids: list[str] = Field(
        default_factory=list,
        description=(
            "标的 ID 列表，如 BTCUSDT.BINANCE / BTCUSDT-PERP.OKX / 600519.XSHG；"
            "scope=symbols 时必填，scope=market 时忽略（由后端按目录展开）"
        ),
    )
    interval: list[str] = Field(default_factory=list, description="时间间隔列表（仅 K 线类必填）")
    start: str | None = Field(None, description="开始时间")
    end: str | None = Field(None, description="结束时间")
    # scope=market 只放行美股：按目录展开全市场（可选只取未采集），A 股仍走 scope=symbols
    scope: Literal["symbols", "market"] = Field(default="symbols", description="采集范围：选中标的 / 全市场")
    market: Literal["cn_a", "us"] | None = Field(None, description="股票市场；scope=market 时必须是 us")
    only_missing: bool = Field(False, description="scope=market 时是否只采未采集标的（按 parquet 文件差集）")
    max_workers: int = Field(
        default=4,
        ge=1,
        le=8,
        description="最大并发数：同时驱动 symbol 层线程数与单 symbol 内日期分片并行数（1-8）",
    )
    mode: str = Field(default="inc", description="下载模式，可选'inc'（增量）或'full'（全量）")
    data_type: str = Field(
        default="kline",
        description="数据类型：kline/aggTrades/trades/bookDepth/bookTicker/markPriceKlines/indexPriceKlines/premiumIndexKlines/fundingRate/openInterest",
    )
    settle: Literal["um", "cm"] | None = Field(
        default=None,
        description=(
            "衍生数据的结算口径提示：instrument_id 只能区分 spot/swap，"
            "无法区分 USDT 本位（um）与币本位（cm）；缺省 um。仅 fundingRate/openInterest 有效。"
        ),
    )

    @model_validator(mode="after")
    def validate_data_request(self):
        if self.scope == "symbols" and not self.instrument_ids:
            # 空标的会创建一个没有任何下载内容的空任务，必须在入口拒绝
            raise ValueError("instrument_ids 不能为空，至少指定一个标的")
        if self.scope == "market":
            # 全市场展开当前只支持美股（A 股全市场仍走 symbols 白名单）
            if self.market != "us":
                raise ValueError("scope=market 当前只支持 market=us")
            if self.instrument_ids:
                raise ValueError("scope=market 时不要传 instrument_ids（由后端按目录展开）")
        if self.only_missing and self.scope != "market":
            raise ValueError("only_missing 只对 scope=market 生效")
        if self.data_type not in VALID_DATA_TYPES:
            msg = f"无效的 data_type: {self.data_type}，可选值：{', '.join(sorted(VALID_DATA_TYPES))}"
            raise ValueError(msg)
        # K 线类必须传 interval
        if self.data_type in _KLINE_TYPES and not self.interval:
            msg = f"data_type '{self.data_type}' 必须指定 interval (例如 ['15m'])"
            raise ValueError(msg)
        # 结算口径只对衍生数据有意义；K 线带 settle 说明调用方在猜市场，直接拒绝
        if self.settle is not None and self.data_type not in _DERIV_TYPES:
            msg = f"settle 只对 {', '.join(sorted(_DERIV_TYPES))} 生效，{self.data_type} 不需要"
            raise ValueError(msg)
        return self


class TaskStatusResponse(BaseModel):
    """任务状态响应模型

    Attributes:
        task_id: 任务ID
        status: 任务状态（pending, running, completed, failed）
        progress: 任务进度百分比
        total: 总任务数
        completed: 已完成任务数
        failed: 失败任务数
        current: 当前处理的项目
        created_at: 任务创建时间
        updated_at: 任务更新时间
        error: 错误信息
    """

    task_id: str = Field(..., description="任务ID")
    status: str = Field(..., description="任务状态（pending, running, completed, failed）")
    progress: float = Field(..., description="任务进度百分比")
    total: int = Field(..., description="总任务数")
    completed: int = Field(..., description="已完成任务数")
    failed: int = Field(..., description="失败任务数")
    current: str | None = Field(None, description="当前处理的项目")
    created_at: datetime = Field(..., description="任务创建时间")
    updated_at: datetime = Field(..., description="任务更新时间")
    error: str | None = Field(None, description="错误信息")


class TaskProgressResponse(BaseModel):
    """任务进度响应模型

    Attributes:
        task_id: 任务ID
        progress: 任务进度百分比
        total: 总任务数
        completed: 已完成任务数
        failed: 失败任务数
        current: 当前处理的项目
    """

    task_id: str = Field(..., description="任务ID")
    progress: float = Field(..., description="任务进度百分比")
    total: int = Field(..., description="总任务数")
    completed: int = Field(..., description="已完成任务数")
    failed: int = Field(..., description="失败任务数")
    current: str | None = Field(None, description="当前处理的项目")


class TaskResponse(BaseModel):
    """任务响应模型，用于返回任务创建结果

    Attributes:
        task_id: 任务ID
        status: 任务状态
        message: 任务创建消息
    """

    task_id: str = Field(..., description="任务ID")
    status: str = Field(..., description="任务状态")
    message: str = Field(..., description="任务创建消息")
