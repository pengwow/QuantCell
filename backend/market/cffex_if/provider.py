"""CFFEX 官方日行情/交易参数 provider。

网络层与标准化分离：AKShare 只在抓取函数内 import；所有异常、缺列、空响应和
非法数值都转成 ``CffexDataError``，绝不把上游失败解释成“非交易日零行成功”。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from importlib.metadata import version
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd

PROVIDER = "akshare"
try:
    PROVIDER_VERSION = version("akshare")
except Exception:  # pragma: no cover - 运行环境必定声明依赖，仅防御元数据缺失
    PROVIDER_VERSION = "unknown"
TURNOVER_UNIT = "CNY_10k"  # CFFEX 日行情成交额：万元
CN_TZ = ZoneInfo("Asia/Shanghai")
#: CFFEX 交易参数 XML（akshare 同名接口的原始上游；换用本模块解析以校验 HTTP 状态）
_CONTRACT_INFO_URL = "http://www.cffex.com.cn/sj/jycs/{month}/{day}/index.xml"
_INDEX_RAW_RE = re.compile(r"(IF|IH|IC|IM)(\d{4})")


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


def _read_url(url: str) -> bytes:
    """抓取上游 XML；HTTP/网络/格式失败都转成 ``CffexDataError``。

    akshare 的 ``futures_contract_info_cffex`` 直接 ``ET.fromstring(r.text)``，上游
    返回 502/HTML/空串时只抛 ``syntax error: line 1, column 0``，看不出是网络还是
    页面结构问题。这里先校验状态码与 XML 首字符，再交给解析层。
    """
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/108.0.0.0 Safari/537.36",
            "Referer": "http://www.cffex.com.cn/jycs/",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            return response.read()
    except HTTPError as exc:
        detail = exc.read(120)
        raise CffexDataError(f"CFFEX 交易参数 HTTP {exc.code} {url}: {detail!r}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise CffexDataError(f"CFFEX 交易参数获取失败 {url}: {exc}") from exc


def fetch_contract_info_frame(query_date: str) -> pd.DataFrame:
    """CFFEX 交易参数（上市日 / 最后交易日），替代 akshare 未校验状态码的解析。

    上游 XML 的标签层级/大小写随页面改版会变，按 ``tag.upper() == "INDEX"`` 在
    整棵树里找记录，不依赖固定 xpath；找不到记录按失败处理，绝不返回空表。
    """
    compact = str(query_date).replace("-", "").strip()
    if not re.fullmatch(r"\d{8}", compact):
        raise CffexDataError(f"交易参数查询日必须为 YYYYMMDD: {query_date!r}")
    url = _CONTRACT_INFO_URL.format(month=compact[:6], day=compact[6:])
    body = _read_url(url)
    if not body.lstrip().startswith(b"<"):
        raise CffexDataError(f"CFFEX 交易参数返回非 XML（{url}）: {body[:120]!r}")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise CffexDataError(f"CFFEX 交易参数 XML 解析失败（{url}）: {exc}") from exc
    rows = []
    for record in (node for node in root.iter() if str(node.tag).upper() == "INDEX"):
        values = {str(child.tag).upper(): (child.text or "").strip() for child in record}
        rows.append(
            {
                "合约代码": values.get("INSTRUMENT_ID"),
                "上市日": values.get("OPEN_DATE"),
                "最后交易日": values.get("END_TRADING_DAY"),
            }
        )
    if not rows:
        raise CffexDataError(f"CFFEX 交易参数没有 INDEX 记录（{url}）")
    return pd.DataFrame(rows)


def index_future_last_trade_date(raw_symbol: str, trade_calendar: list[str] | None = None) -> tuple[date, str] | None:
    """股指期货规则兜底：交割月第三个周五，遇非交易日顺延。

    只接受 IF/IH/IC/IM 四位年月；国债期货（T/TF/TS/TL）最后交易日规则不同，返回
    ``None`` 交给调用方明确告警。``trade_calendar`` 覆盖交割月时用真实交易日确认
    并返回 ``rule_fallback``；未覆盖（如次年合约）退化为工作日顺延
    ``rule_fallback_weekday``。
    """
    text = str(raw_symbol or "").strip().upper()
    match = _INDEX_RAW_RE.fullmatch(text)
    if match is None:
        return None
    year, month = 2000 + int(match.group(2)[:2]), int(match.group(2)[2:])
    if not 1 <= month <= 12:
        return None
    first = date(year, month, 1)
    third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    prefix = f"{year:04d}-{month:02d}"
    month_days = sorted(day for day in (trade_calendar or []) if str(day).startswith(prefix))
    if month_days:
        if third_friday.isoformat() in month_days:
            return third_friday, "rule_fallback"
        later = next((day for day in month_days if day > third_friday.isoformat()), None)
        return (date.fromisoformat(later), "rule_fallback") if later is not None else None
    weekday = third_friday
    while weekday.weekday() >= 5:
        weekday += timedelta(days=1)
    return weekday, "rule_fallback_weekday"


def fetch_contract_dates(raw_symbol: str, query_date: str) -> tuple[str, str]:
    """查询某日交易参数以取得完整生命周期；query_date 应落在合约上市后。"""
    frame = fetch_contract_info_frame(query_date)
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
