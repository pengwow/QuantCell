"""CFFEX 官方日行情/交易参数 provider。

网络层与标准化分离：AKShare 只在抓取函数内 import；所有异常、缺列、空响应和
非法数值都转成 ``CffexDataError``，绝不把上游失败解释成“非交易日零行成功”。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from importlib.metadata import version
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

PROVIDER = "akshare"
try:
    PROVIDER_VERSION = version("akshare")
except Exception:  # pragma: no cover - 运行环境必定声明依赖，仅防御元数据缺失
    PROVIDER_VERSION = "unknown"
TURNOVER_UNIT = "CNY_10k"  # CFFEX 日行情成交额：万元
CN_TZ = ZoneInfo("Asia/Shanghai")


class CffexDataError(RuntimeError):
    """CFFEX 上游获取、解析或字段校验失败。"""


@dataclass(frozen=True, slots=True)
class CffexDailyBar:
    timestamp: int
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    open_interest: float
    turnover: float
    settle: float
    pre_settle: float


def day_to_ns(day: str) -> int:
    """交易日 00:00 Asia/Shanghai 的 UTC 纳秒，与股票日线存储口径一致。"""
    dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=CN_TZ)
    return int(dt.timestamp() * 1_000_000_000)


def validate_natural_days(start_date: str, end_date: str) -> tuple[str, str]:
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError) as exc:
        raise CffexDataError(f"日期必须为 YYYY-MM-DD: {start_date!r}~{end_date!r}") from exc
    if start > end:
        raise CffexDataError(f"结束日期 {end_date} 早于开始日期 {start_date}")
    return start.isoformat(), end.isoformat()


def natural_days(start_date: str, end_date: str):
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    current = start
    while current <= end:
        yield current.isoformat()
        current += timedelta(days=1)


def _decimal(value: Any, *, field: str, instrument_id: str, day: str) -> Decimal:
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError, ValueError) as exc:
        raise CffexDataError(f"{instrument_id} {day} 的 {field} 不是数值: {value!r}") from exc
    if not result.is_finite():
        raise CffexDataError(f"{instrument_id} {day} 的 {field} 不是有限数值")
    return result


def normalize_daily_frame(
    frame: pd.DataFrame,
    raw_symbol: str,
    trade_date: str,
) -> CffexDailyBar | None:
    """从单日全市场 CSV 中提取指定 IF 合约；该日无此合约返回 None。"""
    required = {
        "symbol",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "open_interest",
        "turnover",
        "settle",
        "pre_settle",
    }
    missing = required - set(frame.columns)
    if missing:
        raise CffexDataError(f"CFFEX {trade_date} 日行情缺列: {sorted(missing)}（实际 {list(frame.columns)}）")
    symbols = frame["symbol"].astype(str).str.strip().str.upper()
    rows = frame.loc[symbols == raw_symbol.upper()]
    if rows.empty:
        return None
    if len(rows) != 1:
        raise CffexDataError(f"CFFEX {trade_date} 的 {raw_symbol} 出现 {len(rows)} 行，拒绝选择其中一行")
    row = rows.iloc[0]
    values = {
        field: _decimal(row[field], field=field, instrument_id=raw_symbol, day=trade_date)
        for field in required - {"symbol"}
    }
    o, h, low, c = (values[field] for field in ("open", "high", "low", "close"))
    settle, pre_settle = values["settle"], values["pre_settle"]
    if any(value <= 0 for value in (o, h, low, c, settle, pre_settle)):
        raise CffexDataError(f"{raw_symbol} {trade_date} 存在非正价格/结算价: {dict(values)}")
    if h < max(o, c, low) or low > min(o, c, h):
        raise CffexDataError(f"{raw_symbol} {trade_date} OHLC 关系非法: o={o} h={h} l={low} c={c}")
    for field in ("volume", "open_interest", "turnover"):
        if values[field] < 0:
            raise CffexDataError(f"{raw_symbol} {trade_date} 的 {field} 不能为负: {values[field]}")
    return CffexDailyBar(
        timestamp=day_to_ns(trade_date),
        trade_date=trade_date,
        **{field: float(values[field]) for field in values},
    )


def fetch_daily_market_frame(trade_date: str) -> pd.DataFrame | None:
    """获取某交易日的 CFFEX 全市场日行情（一次网络请求覆盖全部合约）。

    批量采集按「天 × 全市场」抓取：一天只打一次上游，再分发给各合约。
    空表可能是非交易日也可能是上游拦截，由调用方决定是否计入缺失。
    """
    # 函数内 import：AKShare 是重依赖，且只在下载分支使用。
    import akshare as ak

    compact = trade_date.replace("-", "")
    try:
        frame = ak.futures_hist_daily_cffex(date=compact)
    except Exception as exc:
        raise CffexDataError(f"CFFEX 官方日线获取失败 {trade_date}: {exc}") from exc
    if frame is None:
        raise CffexDataError(f"CFFEX 官方日线返回 None {trade_date}")
    if frame.empty:
        return None
    return frame


def fetch_daily_bar(raw_symbol: str, trade_date: str) -> CffexDailyBar | None:
    """获取一个交易日的官方行情；非交易日/无该合约由日历与后续门禁区分。"""
    frame = fetch_daily_market_frame(trade_date)
    if frame is None:
        # 空表可能是非交易日，也可能是上游拦截；下载 service 仅在日历确认的交易日调用。
        return None
    return normalize_daily_frame(frame, raw_symbol, trade_date)


def normalize_contract_dates(frame: pd.DataFrame, raw_symbol: str) -> tuple[str, str]:
    required = {"合约代码", "上市日", "最后交易日"}
    missing = required - set(frame.columns)
    if missing:
        raise CffexDataError(f"CFFEX 交易参数缺列: {sorted(missing)}（实际 {list(frame.columns)}）")
    symbols = frame["合约代码"].astype(str).str.strip().str.upper()
    rows = frame.loc[symbols == raw_symbol.upper()]
    if rows.empty:
        raise CffexDataError(f"CFFEX 交易参数中找不到 {raw_symbol}")
    if len(rows) != 1:
        raise CffexDataError(f"CFFEX 交易参数中 {raw_symbol} 有 {len(rows)} 行")
    result = []
    for field in ("上市日", "最后交易日"):
        value = rows.iloc[0][field]
        if value is None or pd.isna(value):
            raise CffexDataError(f"{raw_symbol} 交易参数缺少 {field}")
        try:
            parsed = pd.Timestamp(value)
        except (TypeError, ValueError) as exc:
            raise CffexDataError(f"{raw_symbol} 的 {field} 无法解析: {value!r}") from exc
        if pd.isna(parsed):
            raise CffexDataError(f"{raw_symbol} 的 {field} 为空")
        result.append(parsed.strftime("%Y-%m-%d"))
    listed, expiry = result
    if listed > expiry:
        raise CffexDataError(f"{raw_symbol} 上市日 {listed} 晚于最后交易日 {expiry}")
    return listed, expiry


def fetch_contract_dates(raw_symbol: str, query_date: str) -> tuple[str, str]:
    """查询某日交易参数以取得完整生命周期；query_date 应落在合约上市后。"""
    # 函数内 import：与日线 provider 相同，避免启动时加载 AKShare。
    import akshare as ak

    try:
        frame = ak.futures_contract_info_cffex(date=query_date.replace("-", ""))
    except Exception as exc:
        raise CffexDataError(f"CFFEX 交易参数获取失败 {raw_symbol} {query_date}: {exc}") from exc
    if frame is None or frame.empty:
        raise CffexDataError(f"CFFEX 交易参数返回空数据 {query_date}")
    return normalize_contract_dates(frame, raw_symbol)


def fetch_trade_calendar() -> list[str]:
    """复用经 A 股验证的新浪交易日历；国内交易所节假日安排一致。

    返回完整历史日期，由 gate 对请求区间做显式覆盖检查；不得在缓存中把
    “最后缓存日期之后”误判为非交易日。
    """
    # 函数内 import：日历接口与下载 provider 一样属于按需网络重依赖。
    import akshare as ak

    try:
        frame = ak.calendar_trade_date_hist_sina()
    except Exception as exc:
        raise CffexDataError(f"国内期货交易日历获取失败: {exc}") from exc
    if frame is None or frame.empty or "trade_date" not in frame.columns:
        raise CffexDataError("国内期货交易日历为空或缺少 trade_date 列")
    days = []
    for value in frame["trade_date"].tolist():
        try:
            days.append(pd.Timestamp(value).strftime("%Y-%m-%d"))
        except (TypeError, ValueError) as exc:
            raise CffexDataError(f"交易日历含非法日期: {value!r}") from exc
    if not days:
        raise CffexDataError("国内期货交易日历没有有效日期")
    return sorted(set(days))
