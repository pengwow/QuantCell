"""IF 回测数据门禁：有效期求交、交易日完整性、结算价与 dataset 绑定。"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd
from sqlalchemy import select

from collector.db.models import MarketDataDataset
from market.cffex_if import parquet_store
from market.cffex_if.share import DATASET_SOURCE, require_active_cffex_if_spec


class CffexDataGateError(ValueError):
    """可直接展示的 IF 数据准备错误。"""


@dataclass(frozen=True, slots=True)
class CffexCalendar:
    trade_dates: tuple[str, ...]

    @classmethod
    def build(cls, values: list[str] | set[str] | tuple[str, ...]) -> CffexCalendar:
        days = sorted({str(value)[:10] for value in values if str(value).strip()})
        if not days:
            raise CffexDataGateError("CFFEX 交易日历为空，无法校验数据完整性")
        return cls(tuple(days))

    @property
    def first(self) -> str:
        return self.trade_dates[0]

    @property
    def last(self) -> str:
        return self.trade_dates[-1]

    def covers(self, start: str, end: str) -> bool:
        return start >= self.first and end <= self.last

    def between(self, start: str, end: str) -> list[str]:
        return [day for day in self.trade_dates if start <= day <= end]


def strict_request_day(value: Any, *, field: str = "回测日期") -> str:
    """只接受 ISO 日期或 ISO datetime 的日期部分，拒绝紧凑/斜杠日期。"""
    if value is None:
        raise CffexDataGateError(f"{field} 不能为空")
    text = str(value).strip()
    day_text = text[:10]
    try:
        parsed = date.fromisoformat(day_text)
    except ValueError as exc:
        raise CffexDataGateError(f"{field} 必须为 ISO YYYY-MM-DD: {value!r}") from exc
    # 防止 2025-12-01garbage 被静默截取；允许 API 常见的空格/T 时间后缀。
    if len(text) > 10:
        time_text = text[10:]
        if time_text[0] not in (" ", "T"):
            raise CffexDataGateError(f"{field} 不是合法 ISO 日期时间: {value!r}")
        try:
            datetime.fromisoformat(text)
        except ValueError as exc:
            raise CffexDataGateError(f"{field} 不是合法 ISO 日期时间: {value!r}") from exc
    return parsed.isoformat()


def effective_window(
    requested_start: str,
    requested_end: str,
    listed_at: str,
    last_trade_date: str,
) -> dict[str, Any]:
    """与 [上市日, 最后交易日] 求交；到期后请求截断而非制造到期后空 bar。"""
    start = strict_request_day(requested_start, field="回测开始日")
    end = strict_request_day(requested_end, field="回测结束日")
    if start > end:
        raise CffexDataGateError(f"回测开始日 {start} 不能晚于结束日 {end}")
    if start > last_trade_date:
        raise CffexDataGateError(f"开始日 {start} 晚于 {last_trade_date}（最后交易日），合约已到期")
    if end < listed_at:
        raise CffexDataGateError(f"结束日 {end} 早于 {listed_at}（上市日），合约尚未上市")
    effective_start = max(start, listed_at)
    effective_end = min(end, last_trade_date)
    if effective_start > effective_end:
        raise CffexDataGateError(f"请求区间 {start}~{end} 与合约有效期 {listed_at}~{last_trade_date} 无交集")
    return {
        "requested_start": start,
        "requested_end": end,
        "effective_start": effective_start,
        "effective_end": effective_end,
        "listed_at": listed_at,
        "last_trade_date": last_trade_date,
        "truncated_start": effective_start != start,
        "truncated_end": effective_end != end,
        "truncation_reason": (
            "请求区间已按上市日/最后交易日截断；到期后不生成行情、不提前交割"
            if effective_start != start or effective_end != end
            else None
        ),
    }


def _required_number(row: Any, field: str, instrument_id: str, day: str, *, positive: bool) -> Decimal:
    value = getattr(row, field)
    if value is None or pd.isna(value):
        raise CffexDataGateError(f"{instrument_id} {day} 缺少 {field}，禁止用 close/0 替代")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise CffexDataGateError(f"{instrument_id} {day} 的 {field} 非数值: {value!r}") from exc
    if not number.is_finite() or (number <= 0 if positive else number < 0):
        comparator = "必须 > 0" if positive else "不能为负"
        raise CffexDataGateError(f"{instrument_id} {day} 的 {field} {comparator}: {value!r}")
    return number


def validate_frame(frame: pd.DataFrame, instrument_id: str, expected_days: list[str]) -> None:
    if frame.empty:
        raise CffexDataGateError(f"{instrument_id} 在有效回测区间内没有官方日线")
    if not pd.api.types.is_integer_dtype(frame["timestamp"]):
        raise CffexDataGateError(f"{instrument_id} timestamp 必须为整数纳秒")
    days = [parquet_store.ns_to_trade_date(int(ts)) for ts in frame["timestamp"]]
    if len(days) != len(set(days)):
        duplicated = sorted({day for day in days if days.count(day) > 1})
        raise CffexDataGateError(f"{instrument_id} 存在重复交易日 bar: {duplicated[:10]}")
    day_set = set(days)
    missing = [day for day in expected_days if day not in day_set]
    if missing:
        raise CffexDataGateError(
            f"{instrument_id} 缺少交易日官方 bar/结算价: {', '.join(missing[:20])}"
            + (f" 等 {len(missing)} 日" if len(missing) > 20 else "")
        )
    extra = sorted(day for day in days if day not in expected_days)
    if extra:
        raise CffexDataGateError(f"{instrument_id} 含有效交集之外或非交易日 bar: {extra[:20]}")

    for row, day in zip(frame.itertuples(index=False), days, strict=False):
        o = _required_number(row, "open", instrument_id, day, positive=True)
        h = _required_number(row, "high", instrument_id, day, positive=True)
        low = _required_number(row, "low", instrument_id, day, positive=True)
        c = _required_number(row, "close", instrument_id, day, positive=True)
        settle = _required_number(row, "settle", instrument_id, day, positive=True)
        pre_settle = _required_number(row, "pre_settle", instrument_id, day, positive=True)
        if h < max(o, c, low) or low > min(o, c, h):
            raise CffexDataGateError(f"{instrument_id} {day} OHLC 关系非法")
        _required_number(row, "volume", instrument_id, day, positive=False)
        _required_number(row, "open_interest", instrument_id, day, positive=False)
        # settle 必须真实存在且通过上面的独立校验；此引用明确禁止 fillna(close)。
        if settle <= 0 or pre_settle <= 0:  # pragma: no cover - 已由 required_number 拦截
            raise CffexDataGateError(f"{instrument_id} {day} 不能使用 close 替代结算价")


def prepare_cffex_if_data(
    db,
    spec,
    start: str,
    end: str,
    *,
    calendar_dates: list[str] | set[str] | tuple[str, ...],
    base_dir=None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """校验单个合约并返回仅含有效请求区间的 standard frame + 追溯 metadata。"""
    record = require_active_cffex_if_spec(db, spec)
    # spec_json 是生命周期权威来源；require_active 已校验双表一致。
    from market.cffex_if.share import _spec_lifecycle

    listed, expiry, _payload = _spec_lifecycle(record)
    assert listed is not None and expiry is not None
    # 批量入口通常只从完整 ID 构造身份规格；这里用注册表的权威生命周期回填，
    # 保证 metadata 与 Rust future_specs 不会收到空的上市日/最后交易日。
    spec = dataclasses.replace(spec, listed_at=listed, last_trade_date=expiry)
    window = effective_window(start, end, listed, expiry)
    effective_start = window["effective_start"]
    effective_end = window["effective_end"]

    calendar = CffexCalendar.build(calendar_dates)
    if not calendar.covers(effective_start, effective_end):
        raise CffexDataGateError(
            f"{spec.instrument_id} 交易日历未覆盖 {effective_start}~{effective_end}"
            f"（来源覆盖 {calendar.first}~{calendar.last}），无法证明数据完整"
        )
    expected_days = calendar.between(effective_start, effective_end)
    if not expected_days:
        raise CffexDataGateError(f"{spec.instrument_id} 有效区间 {effective_start}~{effective_end} 没有交易日")

    datasets = db.scalars(
        select(MarketDataDataset).where(
            MarketDataDataset.instrument_id == spec.instrument_id,
            MarketDataDataset.source == DATASET_SOURCE,
            MarketDataDataset.data_type == "kline",
            MarketDataDataset.interval == "1d",
            MarketDataDataset.adjust == "raw",
        )
    ).all()
    if len(datasets) != 1:
        raise CffexDataGateError(
            f"{spec.instrument_id} 的 {DATASET_SOURCE}/raw/1d 唯一数据集绑定要求失败：实际 {len(datasets)} 条"
        )
    dataset = datasets[0]
    if (dataset.venue, dataset.raw_symbol) != (spec.venue, spec.raw_symbol):
        raise CffexDataGateError(f"{spec.instrument_id} dataset 的 venue/raw 与合约身份不一致")
    if dataset.start_ts is None or dataset.end_ts is None:
        raise CffexDataGateError(f"{spec.instrument_id} dataset 缺少实际下载覆盖区间")
    dataset_start = parquet_store.ns_to_trade_date(dataset.start_ts)
    dataset_end = parquet_store.ns_to_trade_date(dataset.end_ts)
    if dataset_start > expected_days[0] or dataset_end < expected_days[-1]:
        raise CffexDataGateError(
            f"{spec.instrument_id} dataset 覆盖 {dataset_start}~{dataset_end}，"
            f"不足以上述请求交易日 {expected_days[0]}~{expected_days[-1]}，请先完整下载"
        )

    frame = parquet_store.read_bars(spec.instrument_id, base_dir=base_dir)
    if frame.empty:
        raise CffexDataGateError(f"{spec.instrument_id} 绑定存在但 Parquet 无数据，请重新下载")
    frame = frame.copy()
    frame["_trade_date"] = [parquet_store.ns_to_trade_date(int(ts)) for ts in frame["timestamp"]]
    # 只取自然日窗口；窗口内的非交易日额外 bar 保留给 validate_frame 拒绝，
    # 窗口外但属于合约其他日期的行是正常历史文件内容，不参与本次校验。
    frame = frame[(frame["_trade_date"] >= effective_start) & (frame["_trade_date"] <= effective_end)].drop(
        columns=["_trade_date"]
    )
    frame = frame.sort_values("timestamp").reset_index(drop=True)
    validate_frame(frame, spec.instrument_id, expected_days)
    if effective_end == expiry and expected_days[-1] == expiry:
        last = frame.loc[[parquet_store.ns_to_trade_date(int(ts)) == expiry for ts in frame["timestamp"]]].iloc[0]
        delivery_price = float(last["settle"])
        if not Decimal(str(delivery_price)).is_finite() or delivery_price <= 0:
            raise CffexDataGateError(f"{spec.instrument_id} 最后交易日 {expiry} 缺少有效官方交割结算价")
    else:
        delivery_price = None

    standard = pd.DataFrame(
        {
            "timestamp": frame["timestamp"].astype("int64"),
            "open": frame["open"].astype(float),
            "high": frame["high"].astype(float),
            "low": frame["low"].astype(float),
            "close": frame["close"].astype(float),
            "volume": frame["volume"].astype(float),
            "amount": frame["amount"].astype(float) if "amount" in frame else 0.0,
            "open_interest": frame["open_interest"].astype(float),
            "settle": frame["settle"].astype(float),
            "pre_settle": frame["pre_settle"].astype(float),
            "turnover": frame["turnover"].astype(float),
        }
    )
    metadata = {
        **window,
        "instrument_id": spec.instrument_id,
        "venue": spec.venue,
        "raw_symbol": spec.raw_symbol,
        "market": spec.market,
        "instrument_class": spec.instrument_class,
        "listed_at": spec.listed_at,
        "last_trade_date": spec.last_trade_date,
        "currency": "CNY",
        "settlement_currency": "CNY",
        "multiplier": str(spec.multiplier),
        "lot_size": spec.lot_size,
        "price_tick": str(spec.price_tick),
        "source": DATASET_SOURCE,
        "provider_version": dataset.provider_version,
        "adjust": "raw",
        "interval": "1d",
        "row_count": len(standard),
        "first_trade_date": expected_days[0],
        "last_trade_date_in_data": expected_days[-1],
        "delivery_settlement_price": delivery_price,
        "turnover_unit": "CNY_10k",
        "daily_settlement": True,
        "cash_settlement": True,
        "limitations": [
            "固定保证金率/手续费率为用户显式假设，不代表历史真实规则",
            "日线收盘价成交假设，不模拟涨跌停、流动性、盘中追保或盘中强平",
            "平今/平昨混合按 FIFO 分配；不支持订单显式 offset",
        ],
    }
    return standard, metadata
