"""商品期货日线 provider：AKShare 官方日线 + 大商所新浪兜底。

与 CFFEX 一样，网络层与标准化分离：AKShare 只在抓取函数内 import；所有异常、
缺列、空响应和非法数值都转成 ``CnFuturesDataError``，绝不把上游失败解释成
「非交易日零行成功」。
"""

from __future__ import annotations

from datetime import date, datetime
from importlib.metadata import version
from typing import Any

import pandas as pd

from utils.logger import LogType, get_logger

from .parquet_store import day_to_ns
from .share import DATASET_SOURCE, SINA_DATASET_SOURCE, product_of_raw, provider_symbol, sina_symbol

logger = get_logger(__name__, LogType.APPLICATION)

PROVIDER = "akshare"
try:
    PROVIDER_VERSION = version("akshare")
except Exception:  # pragma: no cover - 依赖元数据缺失时只影响追溯字段
    PROVIDER_VERSION = "unknown"
#: 交易所日成交额单位：万元（SHFE/CZCE/GFEX 实测，与 CFFEX 同口径）
TURNOVER_UNIT = "CNY_10k"
SINA_COLUMNS = ("date", "open", "high", "low", "close", "volume", "hold", "settle")


class CnFuturesDataError(RuntimeError):
    """商品期货上游获取、解析或字段校验失败。"""


def source_for(venue: str) -> str:
    return SINA_DATASET_SOURCE if str(venue).strip().upper() == "DCE" else DATASET_SOURCE


def fetch_daily_frame(venue: str, start: str, end: str) -> pd.DataFrame:
    """交易所官方日线（一次调用覆盖区间；大商所不走这里）。"""
    import akshare as ak

    try:
        frame = ak.futures_daily(
            start_date=str(start).replace("-", ""),
            end_date=str(end).replace("-", ""),
            market=str(venue).strip().upper(),
        )
    except Exception as exc:
        raise CnFuturesDataError(f"{venue} 官方日线获取失败 {start}~{end}: {exc}") from exc
    if frame is None:
        raise CnFuturesDataError(f"{venue} 官方日线返回 None {start}~{end}")
    return frame


def fetch_sina_daily(venue: str, raw_symbol: str) -> pd.DataFrame:
    """新浪日线（大商所官方 412 的已验证兜底）。"""
    import akshare as ak

    symbol = sina_symbol(venue, raw_symbol)
    try:
        frame = ak.futures_zh_daily_sina(symbol=symbol)
    except Exception as exc:
        raise CnFuturesDataError(f"新浪日线获取失败 {symbol}: {exc}") from exc
    if frame is None:
        raise CnFuturesDataError(f"新浪日线返回 None {symbol}")
    return frame


def _normalize_sina(frame: pd.DataFrame, raw_symbol: str) -> pd.DataFrame:
    """新浪列名→统一列；无成交额/前结算，用结算价前值补齐。"""
    missing = set(SINA_COLUMNS) - set(frame.columns)
    if missing:
        raise CnFuturesDataError(f"新浪日线缺列: {sorted(missing)}（实际 {list(frame.columns)}）")
    normalized = frame.copy()
    normalized["symbol"] = str(raw_symbol).upper()
    normalized["open_interest"] = normalized["hold"]
    normalized["pre_settle"] = pd.to_numeric(normalized["settle"], errors="coerce").shift(1)
    # 首日没有前结算：用当日结算价占位，避免把 NaN 写进 parquet（质量检查会跳过同日比较）
    normalized["pre_settle"] = normalized["pre_settle"].fillna(pd.to_numeric(normalized["settle"], errors="coerce"))
    normalized["turnover"] = 0.0
    return normalized


def _date_text(value: Any) -> str:
    """日期归一化；郑商所官方 ``date`` 列是 ``int64`` 的 ``YYYYMMDD``。

    ``pd.Timestamp(20260316)`` 会把整数当纳秒时间戳解析成 1970-01-01，必须先把
    紧凑整数/字符串识别为 ``YYYYMMDD``。
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if number.is_integer() and 19000101 <= number <= 29991231:
            return _parse_compact_date(str(int(number)))
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return _parse_compact_date(text)
    try:
        return pd.Timestamp(value).strftime("%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise CnFuturesDataError(f"日期无法解析: {value!r}") from exc


def _parse_compact_date(text: str) -> str:
    try:
        return datetime.strptime(text, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise CnFuturesDataError(f"日期无法解析: {text!r}") from exc


def _today() -> date:
    return date.today()


#: 无成交日：上游仍有行（settle 有效、volume=0），但 OHLC 缺失/为 0，不能当 bar
_NO_TRADE = "无成交"
_UNCLOSED = "当日未收盘（缺收盘价/结算价）"


def _row_issue(record: dict) -> str | None:
    """返回该行不可用原因；``None`` 表示保留。"""
    prices = ("open", "high", "low", "close", "settle", "pre_settle")
    numeric = (*prices, "volume", "open_interest", "turnover")
    settle = record["settle"]
    ohlc_valid = all(not pd.isna(record[field]) and record[field] > 0 for field in ("open", "high", "low", "close"))
    if not pd.isna(settle) and settle > 0 and record.get("volume") == 0 and not ohlc_valid:
        # 无成交日（含挂牌初期 OHLC=0）：不算缺失交易日，由采集侧单独记录
        return _NO_TRADE
    if any(pd.isna(record[field]) for field in numeric):
        if pd.isna(record["close"]) or pd.isna(record["settle"]):
            return _UNCLOSED
        return "非数值字段"
    if any(record[field] <= 0 for field in prices):
        return "非正价格/结算价"
    if record["high"] < max(record["open"], record["close"], record["low"]) or record["low"] > min(
        record["open"], record["close"], record["high"]
    ):
        return "OHLC 关系非法"
    if record["volume"] < 0 or record["open_interest"] < 0 or record["turnover"] < 0:
        return "负成交量/持仓量/成交额"
    return None


def normalize_frame(
    frame: pd.DataFrame,
    *,
    instrument_id: str,
    venue: str,
    source: str,
    start: str | None = None,
    end: str | None = None,
) -> pd.DataFrame:
    """从全市场/单合约 frame 提取目标合约并统一为 parquet 列。

    真实交易所日线会有脏点（无成交日 OHLC 为空、挂牌初期价格为 0、当日未收盘
    缺收盘/结算价）。这里逐行丢弃无效行并记录原因，而不是用一行脏点拒绝整个
    合约；``dropped_rows`` / ``dropped`` / ``no_trade_dates`` 通过 ``frame.attrs``
    传给采集层。
    """
    if frame is None or frame.empty:
        raise CnFuturesDataError(f"{instrument_id} 上游返回空表")
    required = {
        "symbol",
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "open_interest",
        "settle",
        "pre_settle",
        "turnover",
    }
    missing = required - set(frame.columns)
    if missing:
        raise CnFuturesDataError(f"{instrument_id} 日线缺列: {sorted(missing)}（实际 {list(frame.columns)}）")

    raw = instrument_id.rsplit(".", 1)[0]
    expected = provider_symbol(venue, raw)
    symbols = frame["symbol"].astype(str).str.strip().str.upper()
    rows = frame.loc[symbols == expected.upper()].copy()
    if rows.empty:
        return pd.DataFrame()

    dropped: list[dict[str, str]] = []
    parsed_dates: list[str | None] = []
    for value in rows["date"]:
        try:
            parsed_dates.append(_date_text(value))
        except CnFuturesDataError:
            parsed_dates.append(None)
            dropped.append({"date": str(value), "reason": "日期无法解析"})
    rows["trading_date"] = parsed_dates
    rows = rows[rows["trading_date"].notna()].copy()
    if rows.empty:
        return _empty_with_dropped(dropped)

    duplicated = rows["trading_date"].duplicated(keep=False)
    if duplicated.any():
        raise CnFuturesDataError(f"{instrument_id} 上游同日出现多行，拒绝选择其中一行")

    if start:
        rows = rows[rows["trading_date"] >= str(start)[:10]]
    if end:
        rows = rows[rows["trading_date"] <= str(end)[:10]]
    if rows.empty:
        return _empty_with_dropped(dropped)

    numeric = ("open", "high", "low", "close", "volume", "open_interest", "settle", "pre_settle", "turnover")
    for field in numeric:
        rows[field] = pd.to_numeric(rows[field], errors="coerce")

    kept: list[dict] = []
    no_trade_dates: set[str] = set()
    for record in rows.to_dict("records"):
        reason = _row_issue(record)
        if reason is None:
            kept.append(record)
            continue
        dropped.append({"date": str(record["trading_date"]), "reason": reason})
        if reason == _NO_TRADE:
            no_trade_dates.add(str(record["trading_date"]))
    if not kept:
        return _empty_with_dropped(dropped, no_trade_dates)

    # 只有「已完成交易日」才能确定无成交；当天未收盘不能写死成无成交日
    today = _today().isoformat()
    no_trade_dates = {day for day in no_trade_dates if day < today}
    if dropped:
        logger.warning(
            f"{instrument_id} 丢弃 {len(dropped)} 行无效日线: "
            + "；".join(f"{item['date']} {item['reason']}" for item in dropped[:10])
        )

    kept_frame = pd.DataFrame(kept, columns=rows.columns)
    kept_frame = kept_frame.sort_values("trading_date").reset_index(drop=True)
    normalized = pd.DataFrame(
        {
            "timestamp": [day_to_ns(day) for day in kept_frame["trading_date"]],
            "open": kept_frame["open"].astype(float),
            "high": kept_frame["high"].astype(float),
            "low": kept_frame["low"].astype(float),
            "close": kept_frame["close"].astype(float),
            "volume": kept_frame["volume"].astype(float),
            # 交易所成交额是万元，amount 统一按 CNY（与 CFFEX 口径一致）
            "amount": kept_frame["turnover"].astype(float) * 10_000,
            "open_interest": kept_frame["open_interest"].astype(float),
            "settle": kept_frame["settle"].astype(float),
            "pre_settle": kept_frame["pre_settle"].astype(float),
            "turnover": kept_frame["turnover"].astype(float),
            "source": source,
            "_product": product_of_raw(raw),
        }
    )
    normalized.attrs["dropped_rows"] = len(dropped)
    normalized.attrs["dropped"] = dropped
    normalized.attrs["no_trade_dates"] = sorted(no_trade_dates)
    return normalized


def _empty_with_dropped(dropped: list[dict[str, str]], no_trade_dates: set[str] | None = None) -> pd.DataFrame:
    empty = pd.DataFrame()
    empty.attrs["dropped_rows"] = len(dropped)
    empty.attrs["dropped"] = dropped
    empty.attrs["no_trade_dates"] = sorted(no_trade_dates or ())
    return empty



def contract_daily_frame(venue: str, raw_symbol: str, start: str, end: str) -> tuple[pd.DataFrame, str]:
    """单合约日线（DCE 强制走新浪）；返回 ``(frame, source)``。"""
    normalized_venue = str(venue).strip().upper()
    source = source_for(normalized_venue)
    if normalized_venue == "DCE":
        raw_frame = _normalize_sina(fetch_sina_daily(normalized_venue, raw_symbol), raw_symbol)
    else:
        raw_frame = fetch_daily_frame(normalized_venue, start, end)
    instrument_id = f"{str(raw_symbol).upper()}.{normalized_venue}"
    return (
        normalize_frame(
            raw_frame, instrument_id=instrument_id, venue=normalized_venue, source=source, start=start, end=end
        ),
        source,
    )
