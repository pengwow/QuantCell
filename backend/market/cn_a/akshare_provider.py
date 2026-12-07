"""AKShare A 股日线 provider：网络调用与 DataFrame 标准化分离。

腾讯（stock_zh_a_hist_tx，成交量单位=股）与东财（stock_zh_a_hist_em，
成交量单位=手）双源；标准化输出统一为 CnADailyBar（raw 不复权）。
网络层（fetch_*）与转换层（normalize_*）分离：离线测试只依赖冻结样本，
不触发真实请求。akshare 仅在网络层函数内 import，避免拖慢后端启动。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import pandas as pd
from sqlalchemy import select

from instrument_ids import InstrumentId

# 交易日历统一用 Asia/Shanghai（中国无夏令时，恒 UTC+8）
CN_TZ = timezone(timedelta(hours=8))

# 契约列名（与 Task 1 冻结样本一致）
TX_COLUMNS: tuple[str, ...] = ("date", "open", "close", "high", "low", "volume", "amount")
EM_COLUMNS: tuple[str, ...] = ("日期", "开盘", "收盘", "最高", "最低", "成交量", "成交额")

PROVIDER_VERSION = "1.20.74"

# 交易日历 TTL 缓存：预检是高频接口、回测数据准备也用同一函数，缓存避免每次
# 同步在线拉 ~8797 行。日历属于极低频变化的历史事实数据，TTL 缓存不影响门禁
# 正确性；monkeypatch 测试直接替换本函数，不经过缓存路径。
_TRADING_CALENDAR_TTL_SECONDS = 600.0
_trading_calendar_cache: tuple[float, list[str]] | None = None
_trading_calendar_lock = threading.Lock()


class CnAKlineFetchError(RuntimeError):
    """AKShare A 股日线获取/标准化失败（网络、空数据、缺列、非法 OHLCV）。"""


@dataclass(frozen=True, slots=True)
class CnADailyBar:
    """标准化后的 A 股日线行（raw 不复权）。

    timestamp_ns：交易日 00:00 Asia/Shanghai 对应的 UTC 纳秒（bar 起始锚点）。
    volume 单位为股、amount 单位为元；价格一律 Decimal。
    """

    instrument_id: str
    venue: str
    raw_symbol: str
    source: str  # akshare_tx / akshare_em
    timestamp_ns: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    amount: Decimal


def cn_trade_date_to_utc_ns(day: str | datetime) -> int:
    """``YYYY-MM-DD`` 交易日（Asia/Shanghai 当日 00:00）→ UTC 纳秒。"""
    if isinstance(day, datetime):
        text = day.strftime("%Y-%m-%d")
    else:
        text = str(day).strip()[:10]
    local = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=CN_TZ)
    return int(local.timestamp() * 1_000_000_000)


def _to_decimal(value, quantize_step: str) -> Decimal:
    """行情数值 → Decimal 并按 CNY 单位舍入；非法/NaN/Inf 明确失败。

    quantize_step: 价格与金额用 "0.01"（分），股数用 "1"（整数股）。
    JSON/DataFrame 往返会引入浮点尾差（如 779356800.0 → 779356799.9999999），
    必须在标准化边界按业务最小单位收口，而不是把尾差写进账本。
    """
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise CnAKlineFetchError(f"非法行情数值: {value!r}") from exc
    if not parsed.is_finite():
        raise CnAKlineFetchError(f"非法行情数值（NaN/Inf）: {value!r}")
    return parsed.quantize(Decimal(quantize_step))


def _validate_ohlcv(
    open_: Decimal, high: Decimal, low: Decimal, close: Decimal, volume: Decimal, amount: Decimal
) -> None:
    """OHLCV 合法性在入库前兜底；不能把 high<low 或负成交量写成行情。"""
    if min(open_, high, low, close) <= 0:
        raise CnAKlineFetchError(f"OHLC 价格必须为正数: open={open_} high={high} low={low} close={close}")
    if high < max(open_, close, low) or low > min(open_, close, high):
        raise CnAKlineFetchError(f"OHLC 关系非法: high={high} low={low} open={open_} close={close}")
    if volume < 0 or amount < 0:
        raise CnAKlineFetchError(f"成交量/成交额不能为负: volume={volume} amount={amount}")


def normalize_tx_frame(df, instrument_id: str) -> list[CnADailyBar]:
    """腾讯源 DataFrame → CnADailyBar 列表（时间升序，单位已是股/元）。"""
    missing = [column for column in TX_COLUMNS if column not in df.columns]
    if missing:
        raise CnAKlineFetchError(f"腾讯日线缺少列: {missing}")
    if df.empty:
        raise CnAKlineFetchError("腾讯日线返回空数据")
    parsed = InstrumentId(instrument_id)
    bars: list[CnADailyBar] = []
    for row in df.itertuples(index=False):
        open_ = _to_decimal(row.open, "0.01")
        high = _to_decimal(row.high, "0.01")
        low = _to_decimal(row.low, "0.01")
        close = _to_decimal(row.close, "0.01")
        volume = _to_decimal(row.volume, "1")
        amount = _to_decimal(row.amount, "0.01")
        _validate_ohlcv(open_, high, low, close, volume, amount)
        bars.append(
            CnADailyBar(
                instrument_id=str(parsed),
                venue=parsed.venue,
                raw_symbol=parsed.symbol,
                source="akshare_tx",
                timestamp_ns=cn_trade_date_to_utc_ns(row.date),
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=volume,
                amount=amount,
            )
        )
    return bars


def normalize_em_frame(df, instrument_id: str) -> list[CnADailyBar]:
    """东财源 DataFrame → CnADailyBar 列表（成交量手 → 股 ×100）。

    中文列名先 rename 为英文标准列，避免对列名做 getattr 动态访问。
    """
    missing = [column for column in EM_COLUMNS if column not in df.columns]
    if missing:
        raise CnAKlineFetchError(f"东财日线缺少列: {missing}")
    if df.empty:
        raise CnAKlineFetchError("东财日线返回空数据")
    standard = df.rename(
        columns={
            "日期": "date",
            "开盘": "open",
            "收盘": "close",
            "最高": "high",
            "最低": "low",
            "成交量": "volume",
            "成交额": "amount",
        }
    )
    parsed = InstrumentId(instrument_id)
    bars: list[CnADailyBar] = []
    for row in standard.itertuples(index=False):
        open_ = _to_decimal(row.open, "0.01")
        high = _to_decimal(row.high, "0.01")
        low = _to_decimal(row.low, "0.01")
        close = _to_decimal(row.close, "0.01")
        # 东财成交量单位是手（100 股）；×100 转股与腾讯源口径一致
        volume = _to_decimal(row.volume, "1") * 100
        amount = _to_decimal(row.amount, "0.01")
        _validate_ohlcv(open_, high, low, close, volume, amount)
        bars.append(
            CnADailyBar(
                instrument_id=str(parsed),
                venue=parsed.venue,
                raw_symbol=parsed.symbol,
                source="akshare_em",
                timestamp_ns=cn_trade_date_to_utc_ns(row.date),
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=volume,
                amount=amount,
            )
        )
    return bars


def fetch_tx_daily(raw_symbol: str, start: str, end: str) -> list[CnADailyBar]:
    """腾讯源真实下载（在线）；start/end 为 YYYY-MM-DD。"""
    # 函数内 import：akshare 导入开销大（依赖链长），且只有在线下载路径需要，
    # 后端启动/回测离线路径不应为此买单。
    import akshare as ak

    from market.cn_a.share import cn_a_share_instrument_id

    instrument_id = str(cn_a_share_instrument_id(raw_symbol))
    venue_prefix = "sh" if instrument_id.endswith(".XSHG") else "sz"
    try:
        df = ak.stock_zh_a_hist_tx(symbol=f"{venue_prefix}{raw_symbol}", start_date=start, end_date=end)
    except Exception as exc:
        raise CnAKlineFetchError(f"AKShare 腾讯日线下载失败 raw_symbol={raw_symbol} {start}~{end}: {exc}") from exc
    return normalize_tx_frame(df, instrument_id)


def fetch_cn_trading_calendar() -> list[str]:
    """在线抓取 XSHG/XSHE 交易日历（新浪源），返回 YYYY-MM-DD 列表。

    进程内 10 分钟 TTL 缓存：并发请求只放一个线程真正打外网，其余直接
    复用结果；TTL 过期后重新抓取。
    """
    # 函数内 import 原因同 fetch_tx_daily
    import akshare as ak

    from market.cn_a.gate import CnDataGateError

    global _trading_calendar_cache

    def _fetch() -> list[str]:
        try:
            df = ak.calendar_trade_date_hist_sina()
        except Exception as exc:
            raise CnDataGateError(f"AKShare 交易日历抓取失败: {exc}") from exc
        dates = [str(day).strip()[:10] for day in df["trade_date"].tolist() if str(day).strip()]
        if not dates:
            raise CnDataGateError("AKShare 交易日历返回空数据")
        return dates

    if _trading_calendar_cache is not None:
        cached_at, dates = _trading_calendar_cache
        if time.monotonic() - cached_at < _TRADING_CALENDAR_TTL_SECONDS:
            return dates
    with _trading_calendar_lock:
        # 双检：等待锁期间其他线程可能已完成抓取。
        if _trading_calendar_cache is not None:
            cached_at, dates = _trading_calendar_cache
            if time.monotonic() - cached_at < _TRADING_CALENDAR_TTL_SECONDS:
                return dates
        dates = _fetch()
        _trading_calendar_cache = (time.monotonic(), dates)
        return dates


def fetch_cn_share_changes(raw_symbol: str, start: str, end: str) -> pd.DataFrame:
    """查询巨潮股本变动；调用方必须把返回表交给公司行为门禁。

    该接口对“窄区间无记录”的响应会在 AKShare 内部因缺列报错，因此这里
    按完整历史查询，由 ``check_corporate_actions`` 按变动日期筛选请求窗口。
    网络/解析异常直接上抛，不能返回空表伪装“无拆并股”。
    """
    import akshare as ak

    from market.cn_a.gate import SHARE_CHANGE_COLUMNS, SHARE_CHANGE_COVERAGE_START, CnDataGateError

    try:
        # 调用方可能传 datetime 字符串；AKShare 只接受 8 位日期。
        start_day = str(start).strip()[:10].replace("-", "")
        end_day = str(end).strip()[:10].replace("-", "")
        if len(start_day) != 8 or len(end_day) != 8:
            raise ValueError(f"非法日期区间: {start!r} ~ {end!r}")
        frame = ak.stock_share_change_cninfo(
            symbol=raw_symbol,
            start_date=SHARE_CHANGE_COVERAGE_START.replace("-", ""),
            end_date=end_day,
        )
        if frame.empty and len(frame.columns) == 0:
            return pd.DataFrame(columns=list(SHARE_CHANGE_COLUMNS))
        return frame
    except Exception as exc:
        raise CnDataGateError(
            f"{raw_symbol} 股本变动查询失败（请求 {start} ~ {end}），无法验证送转/拆并股: {exc}"
        ) from exc


def fetch_cn_corporate_actions(raw_symbol: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """在线抓取（分红/送转表, 配股表）；任一查询失败都不能当成无事件。"""
    # 函数内 import 原因同 fetch_tx_daily
    import akshare as ak

    from market.cn_a.gate import CnDataGateError

    try:
        dividends = ak.stock_history_dividend_detail(symbol=raw_symbol, indicator="分红")
        rights = ak.stock_history_dividend_detail(symbol=raw_symbol, indicator="配股")
    except Exception as exc:
        raise CnDataGateError(f"AKShare 公司行为/配股查询失败 raw_symbol={raw_symbol}: {exc}") from exc
    if rights.empty and len(rights.columns) == 0:
        # 新浪对“无配股记录”返回零列空 DataFrame；补成契约空表。
        # 非空但缺列仍由 cn_gate 拒绝，避免把 schema 变化误当无事件。
        from market.cn_a.gate import RIGHTS_ISSUE_COLUMNS

        rights = pd.DataFrame(columns=list(RIGHTS_ISSUE_COLUMNS))
    return dividends, rights


def save_daily_bars(db, bars: list[CnADailyBar], *, provider_version: str | None = PROVIDER_VERSION) -> int:
    """按 (venue, raw, source, timestamp) 幂等写入日线并 upsert 数据集元数据。

    Returns:
        新增行数（全部命中已有键时返回 0，不产生重复行）。

    数据集元数据按 (venue, raw, source, kline, 1d, raw) 唯一，区间取
    min/max 合并；同 raw 不同 venue/source 互不覆盖。
    """
    from collector.db.models import CnADailyKline, MarketDataDataset

    if not bars:
        return 0
    existing_keys = set(
        db.execute(
            select(
                CnADailyKline.venue,
                CnADailyKline.raw_symbol,
                CnADailyKline.source,
                CnADailyKline.timestamp,
            ).where(
                CnADailyKline.raw_symbol.in_({bar.raw_symbol for bar in bars}),
                CnADailyKline.source.in_({bar.source for bar in bars}),
            )
        ).all()
    )
    new_bars = [bar for bar in bars if (bar.venue, bar.raw_symbol, bar.source, bar.timestamp_ns) not in existing_keys]
    if new_bars:
        db.add_all(
            [
                CnADailyKline(
                    instrument_id=bar.instrument_id,
                    venue=bar.venue,
                    raw_symbol=bar.raw_symbol,
                    source=bar.source,
                    timestamp=bar.timestamp_ns,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                    amount=bar.amount,
                )
                for bar in new_bars
            ]
        )

    # 数据集元数据：按来源/venue/raw 范围合并区间，重复下载不翻倍
    scopes: dict[tuple[str, str, str], list[CnADailyBar]] = {}
    for bar in bars:
        scopes.setdefault((bar.venue, bar.raw_symbol, bar.source), []).append(bar)
    for (venue, raw_symbol, source), scoped_bars in scopes.items():
        start_ts = min(bar.timestamp_ns for bar in scoped_bars)
        end_ts = max(bar.timestamp_ns for bar in scoped_bars)
        row = db.scalars(
            select(MarketDataDataset).where(
                MarketDataDataset.venue == venue,
                MarketDataDataset.raw_symbol == raw_symbol,
                MarketDataDataset.source == source,
                MarketDataDataset.data_type == "kline",
                MarketDataDataset.interval == "1d",
                MarketDataDataset.adjust == "raw",
            )
        ).first()
        if row is None:
            db.add(
                MarketDataDataset(
                    instrument_id=scoped_bars[0].instrument_id,
                    venue=venue,
                    raw_symbol=raw_symbol,
                    source=source,
                    data_type="kline",
                    interval="1d",
                    adjust="raw",
                    start_ts=start_ts,
                    end_ts=end_ts,
                    provider_version=provider_version,
                )
            )
        else:
            row.start_ts = min(row.start_ts or start_ts, start_ts)
            row.end_ts = max(row.end_ts or end_ts, end_ts)
            if provider_version:
                row.provider_version = provider_version
    db.commit()
    return len(new_bars)
