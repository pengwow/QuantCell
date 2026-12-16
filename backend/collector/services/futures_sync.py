"""国内期货标的目录同步：akshare CTP 费率表 → futures_instruments upsert。

数据源选型（2026-12-14 实测 akshare 1.20.74）：futures_fee_ctp 单接口覆盖
CZCE/CFFEX/DCE/SHFE/INE/GFEX 六所全部挂牌合约（约 880 行），且自带合约乘数、
最小跳动、保证金率与持仓量。交易所官网接口不可靠（大商所反爬 412、上期所合约
信息返回旧数据），不作数据源。

最后交易日改为「精确到期日」：SHFE/INE 用官方「到期日」，CZCE/CFFEX/GFEX 用
「最后交易日」；DCE 官方接口 412，按已验证规则用新浪日线尾 bar 日期兜底（仅当
该合约已停止交易，尾 bar 才等于官方最后交易日）。CFFEX 官方交易参数不可用时，
股指期货（IF/IH/IC/IM）按「交割月第三个周五、遇非交易日顺延」兜底并标注
``expiry_source=rule_fallback``；国债期货不套用该规则。不再用「交付月月末」近似。
同步只 insert/update，摘牌合约置 status='delisted' 保留，不物理删除。
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from collector.db.models import FuturesInstrument
from instrument_ids import InstrumentId
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

#: fee_ctp 交易所列 → 项目 venue（六所全覆盖，未知交易所跳过）
_EXCHANGE_VENUE = {"CZCE": "CZCE", "CFFEX": "CFFEX", "DCE": "DCE", "SHFE": "SHFE", "INE": "INE", "GFEX": "GFEX"}
#: 挂牌合约行数下限：低于它视为数据源异常拒绝写库（防把表刷成空/半截）
_MIN_FUTURES_ROWS = 300
_REQUIRED_COLUMNS = {"交易所", "合约代码", "品种代码", "品种名称", "合约乘数", "最小跳动", "做多保证金率", "持仓量"}
#: 郑商所最后交易日规则：交割月份第 N 个交易日（多数品种第 10 个，动力煤第 5 个）
_CZCE_LAST_TRADING_DAY_ORDINAL = {"ZC": 5}
_CZCE_DEFAULT_LAST_TRADING_DAY_ORDINAL = 10


def _fetch_fee_ctp():
    """六所挂牌合约 + 费率/乘数/持仓量（akshare 惰性导入：仅同步时需要）。"""
    import akshare as ak

    return ak.futures_fee_ctp()


def _today() -> date:
    return date.today()


def _official_expiry_frame(venue: str) -> tuple[Any, str] | None:
    """官方合约参数；返回 ``(frame, 到期日列名)``，DCE 返回 None。"""
    import akshare as ak

    day = _today().strftime("%Y%m%d")
    if venue == "SHFE":
        return ak.futures_contract_info_shfe(date=day), "到期日"
    if venue == "INE":
        return ak.futures_contract_info_ine(date=day), "到期日"
    if venue == "CZCE":
        return ak.futures_contract_info_czce(date=day), "最后交易日"
    if venue == "CFFEX":
        # 换用 provider 自带解析：akshare 版本不校验 HTTP 状态，上游 502/HTML 会被
        # 直接喂给 ElementTree 并报无上下文的 "syntax error: line 1, column 0"。
        from market.cffex_if import provider as cffex_provider

        return cffex_provider.fetch_contract_info_frame(day), "最后交易日"
    if venue == "GFEX":
        return ak.futures_contract_info_gfex(), "最后交易日"
    return None


def _pick_column(frame, prefix: str) -> str | None:
    """郑商所把「最后交易日」写成带长后缀的列名，按前缀取。"""
    for column in frame.columns:
        if str(column).startswith(prefix):
            return column
    return None


def _parse_expiry(value: Any) -> date | None:
    if value is None:
        return None
    try:
        import pandas as pd

        if pd.isna(value):
            return None
    except Exception:
        pass
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _official_expiries(venue: str) -> dict[str, date]:
    result = _official_expiry_frame(venue)
    if result is None:
        return {}
    frame, expiry_column = result
    if frame is None or getattr(frame, "empty", True):
        return {}
    symbol_column = _pick_column(frame, "合约代码")
    expiry_column = _pick_column(frame, expiry_column)
    if symbol_column is None or expiry_column is None:
        raise RuntimeError(f"{venue} 合约参数缺少「合约代码」或「{expiry_column}」列：{list(frame.columns)}")
    expiries: dict[str, date] = {}
    for record in frame.to_dict("records"):
        symbol = str(record[symbol_column]).strip().upper()
        expiry = _parse_expiry(record[expiry_column])
        if symbol and expiry is not None:
            expiries[symbol] = expiry
    return expiries


def _delivery_month(raw_symbol: str) -> tuple[int, int] | None:
    """四位年月 → ``(year, month)``；三位郑商所/非法代码返回 None。"""
    digits = "".join(ch for ch in str(raw_symbol) if ch.isdigit())
    if len(digits) != 4:
        return None
    year, month = 2000 + int(digits[:2]), int(digits[2:])
    return (year, month) if 1 <= month <= 12 else None


def _dce_expiry_from_sina(raw_symbol: str) -> date | None:
    """DCE 兜底：新浪尾 bar 日期；合约仍在交易时返回 None（不把今天当到期日）。

    ponytail: 大商所官方合约参数 412 不可用。已验证「合约停止交易后，新浪尾 bar
    日期 == 官方最后交易日」，但对仍在挂牌的合约尾 bar 只是最新交易日；此时宁可
    留空也不写月末近似。交割月未来的合约直接跳过，避免每条同步打几百次新浪请求。
    升级路径：大商所反爬解除后接 futures_contract_info_dce。
    """
    today = _today()
    delivery = _delivery_month(raw_symbol)
    if delivery is not None and delivery > (today.year, today.month):
        return None
    import akshare as ak

    try:
        frame = ak.futures_zh_daily_sina(symbol=str(raw_symbol).strip().upper())
    except Exception as exc:
        logger.warning(f"DCE {raw_symbol} 新浪日线获取失败，到期日留空: {exc}")
        return None
    if frame is None or frame.empty or "date" not in frame.columns:
        return None
    expiry = _parse_expiry(frame["date"].iloc[-1])
    if expiry is None:
        return None
    # 尾 bar 是最近交易日 → 合约仍在交易，不能当最后交易日
    return expiry if expiry < _today() else None


def _czce_delivery_month(raw_symbol: str) -> tuple[int, int] | None:
    """郑商所三位/四位年月 → ``(year, month)``。"""
    from market.cn_futures.share import czce_to_four

    return _delivery_month(czce_to_four(raw_symbol))


def _czce_ordinal(raw_symbol: str) -> int:
    prefix = "".join(ch for ch in str(raw_symbol) if ch.isalpha()).upper()
    return _CZCE_LAST_TRADING_DAY_ORDINAL.get(prefix, _CZCE_DEFAULT_LAST_TRADING_DAY_ORDINAL)


def _czce_expiry_from_rule(raw_symbol: str, trade_calendar: list[str] | None) -> tuple[date, str] | None:
    """官方参数不可用时的兜底：交割月份第 N 个交易日。

    ponytail: 郑商所官方页面（akshare ``futures_contract_info_czce``）偶发
    ``mismatched tag`` 或返回过期合约表，整所 247 个合约会一起留空。这里按交易所
    公开规则兜底：多数品种为交割月份第 10 个交易日（动力煤第 5 个）。交易日历来自
    新浪 A 股日历（国内节假日一致）；日历尚未覆盖交割月（如次年合约）时退化为
    工作日估算，``expiry_source`` 会如实标成 ``rule_fallback_weekday``。
    """
    delivery = _czce_delivery_month(raw_symbol)
    if delivery is None:
        return None
    year, month = delivery
    ordinal = _czce_ordinal(raw_symbol)
    month_prefix = f"{year:04d}-{month:02d}"
    month_days = [day for day in trade_calendar or [] if str(day).startswith(month_prefix)]
    if len(month_days) >= ordinal:
        return date.fromisoformat(month_days[ordinal - 1]), "rule_fallback_calendar"
    import pandas as pd

    try:
        estimate = pd.bdate_range(date(year, month, 1), periods=ordinal)[-1].date()
    except ValueError:
        return None
    return estimate, "rule_fallback_weekday"


def _cffex_index_expiry(raw_symbol: str, trade_calendar: list[str] | None) -> tuple[date, str] | None:
    """CFFEX 股指期货规则兜底：交割月第三个周五，遇非交易日顺延。

    规则只覆盖 IF/IH/IC/IM；国债期货（T/TF/TS/TL）返回 None，由调用方告警而不是
    套用股指规则。交易日历覆盖交割月时标 ``rule_fallback``，否则按工作日顺延标
    ``rule_fallback_weekday``。
    """
    from market.cffex_if import provider as cffex_provider

    return cffex_provider.index_future_last_trade_date(raw_symbol, trade_calendar)


def _fetch_trade_calendar() -> list[str] | None:
    """国内期货交易日历；失败只降级到工作日估算，不让整批同步失败。"""
    from market.cffex_if import provider as cffex_provider

    try:
        return cffex_provider.fetch_trade_calendar()
    except Exception as exc:
        logger.warning(f"交易日历获取失败，规则兜底到期日改用工作日估算: {exc}")
        return None


def fetch_expiries(rows: list[dict]) -> dict[str, tuple[date, str]]:
    """按交易所批量取精确最后交易日；返回 ``{raw: (date, source)}``。

    ``source`` 取值：``official``（交易所参数）、``sina_tail``（DCE 已停牌新浪
    尾 bar）、``rule_fallback`` / ``rule_fallback_weekday``（CZCE 交割月第 N 个
    交易日、CFFEX 股指交割月第三个周五）。单所/单合约失败只影响自身，但不会把
    失败伪装成“该合约没有到期日”：仍无值会逐条打 warning。
    """
    by_venue: dict[str, list[str]] = {}
    for row in rows:
        by_venue.setdefault(row["venue"], []).append(row["symbol"])
    expiries: dict[str, tuple[date, str]] = {}
    for venue, symbols in by_venue.items():
        if venue == "DCE":
            for symbol in symbols:
                expiry = _dce_expiry_from_sina(symbol)
                if expiry is not None:
                    expiries[symbol.upper()] = (expiry, "sina_tail")
            continue
        try:
            mapping = _official_expiries(venue)
        except Exception as exc:
            logger.warning(f"{venue} 官方合约参数获取失败，按规则兜底: {exc}")
            mapping = {}
        trade_calendar: list[str] | None = None
        for symbol in symbols:
            expiry = mapping.get(symbol.upper())
            if expiry is not None:
                expiries[symbol.upper()] = (expiry, "official")
                continue
            if venue not in ("CZCE", "CFFEX"):
                continue
            if trade_calendar is None:
                trade_calendar = _fetch_trade_calendar() or []
            if venue == "CFFEX":
                fallback = _cffex_index_expiry(symbol, trade_calendar)
            else:
                fallback = _czce_expiry_from_rule(symbol, trade_calendar)
            if fallback is not None:
                expiries[symbol.upper()] = fallback
            else:
                logger.warning(f"{venue} {symbol} 到期日无官方值且规则兜底失败，保留空值")
    return expiries


def _to_decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except Exception:  # 脏数据留空，不让整批失败
        return None
    return None if result.is_nan() else result


def _expiry_value(value: Any) -> tuple[date | None, str | None]:
    """兼容 ``date`` 与 ``(date, source)`` 两种 expiry 入参。"""
    if isinstance(value, tuple):
        return value[0], value[1]
    return value, ("official" if value is not None else None)


def fetch_futures_rows(expiries: dict[str, date | tuple[date, str]] | None = None) -> list[dict]:
    """拉取六所当前挂牌合约并归一化；行数不足抛错拒绝写库。

    ``expiries`` 由 ``fetch_expiries`` 提供（raw symbol 大写为键，值为
    ``date`` 或 ``(date, source)``）；缺省不联网，expiry 留空而不是退回月末近似。
    """
    frame = _fetch_fee_ctp()
    if frame is None or frame.empty or not _REQUIRED_COLUMNS <= set(frame.columns):
        raise RuntimeError("akshare futures_fee_ctp 返回为空或缺必要列")

    rows: list[dict] = []
    for record in frame.to_dict("records"):
        venue = _EXCHANGE_VENUE.get(str(record["交易所"]).strip().upper())
        symbol = str(record["合约代码"]).strip()
        # 信任边界：数据源是外部 HTML 表，NaN 脏值会变成字符串 "nan"，
        # 合约代码必须含数字，无数字的（如 "nan"）不是合约，跳过
        if venue is None or not symbol or not re.search(r"\d", symbol):
            continue
        name = str(record["品种名称"]).strip()
        # 数据源偶尔混入 NaN，清掉空白后仍是 "nan"，不能当名称写库（同 stock_sync 口径）
        if not name or name.lower() == "nan":
            continue
        # underlying 为空/NaN 时置 None：留 "nan" 会自成一个 is_main 分组，把该品种全标成主力
        underlying_raw = str(record["品种代码"]).strip()
        underlying = None if not underlying_raw or underlying_raw.lower() == "nan" else underlying_raw
        oi = _to_decimal(record.get("持仓量"))
        expiry, expiry_source = _expiry_value((expiries or {}).get(symbol.upper()))
        rows.append(
            {
                "symbol": symbol,
                "venue": venue,
                "underlying": underlying,
                "name": name,
                "multiplier": _to_decimal(record["合约乘数"]),
                "tick_size": _to_decimal(record["最小跳动"]),
                "margin_rate": _to_decimal(record["做多保证金率"]),
                "expiry": expiry,
                "expiry_source": expiry_source,
                "oi": float(oi) if oi is not None else 0.0,
            }
        )

    if len(rows) < _MIN_FUTURES_ROWS:
        raise RuntimeError(f"期货合约列表仅 {len(rows)} 行（下限 {_MIN_FUTURES_ROWS}），疑似数据源异常，拒绝写库")

    # 同品种（venue+underlying）持仓量最大者标为主力
    best: dict[tuple[str, str], float] = {}
    for row in rows:
        key = (row["venue"], row["underlying"] or "")
        best[key] = max(best.get(key, -1.0), row["oi"])
    # 平手先到先得唯一化：持仓量整列缺失（全 0）时若按相等判断，会把整品种全标成主力
    claimed: set[tuple[str, str]] = set()
    for row in rows:
        key = (row["venue"], row["underlying"] or "")
        row["is_main"] = key not in claimed and row["oi"] == best[key]
        if row["is_main"]:
            claimed.add(key)
        del row["oi"]
    return rows


def sync_futures(db: Session) -> dict:
    """六所挂牌合约 upsert + 摘牌维护；返回结构化结果（与 crypto 同 success/message 契约）。

    session 归调用方，异常时由调用方回滚。
    """
    rows = fetch_futures_rows()
    expiries = fetch_expiries(rows)
    for row in rows:
        expiry, source = _expiry_value(expiries.get(row["symbol"].upper()))
        row["expiry"] = expiry
        row["expiry_source"] = source
    # 预载全表为 map：逐行 db.get 对约 880 个合约会产生 880 次 SQL 往返
    existing = {item.instrument_id: item for item in db.query(FuturesInstrument).all()}
    seen: set[str] = set()
    inserted = updated = 0
    for row in rows:
        instrument_id = str(InstrumentId.from_parts(row["symbol"], row["venue"]))
        seen.add(instrument_id)
        item = existing.get(instrument_id)
        if item is None:
            db.add(
                FuturesInstrument(
                    instrument_id=instrument_id,
                    asset_class="futures",
                    instrument_class="futures",
                    venue=row["venue"],
                    raw_symbol=row["symbol"],
                    name=row["name"],
                    status="active",
                    underlying=row["underlying"],
                    multiplier=row["multiplier"],
                    tick_size=row["tick_size"],
                    margin_rate=row["margin_rate"],
                    expiry=row["expiry"],
                    is_main=row["is_main"],
                )
            )
            inserted += 1
        else:
            item.name = row["name"]
            item.status = "active"
            item.underlying = row["underlying"]
            item.multiplier = row["multiplier"]
            item.tick_size = row["tick_size"]
            item.margin_rate = row["margin_rate"]
            # 到期日只在新值非空时覆盖：官方参数偶发缺行不能把已知精确值刷成空
            if row["expiry"] is not None:
                item.expiry = row["expiry"]
            item.is_main = row["is_main"]
            updated += 1

    # 库里 active 但已不在当前挂牌列表 → 摘牌；只置状态不删行（stale 从预载 map 派生，省一次全表查询）
    stale = [item for item in existing.values() if item.status == "active" and item.instrument_id not in seen]
    stale_calendar: list[str] | None = None
    for item in stale:
        if item.expiry is None:
            if item.venue == "DCE":
                # 摘牌 DCE 合约：此时新浪尾 bar 已停止更新，可安全回填精确最后交易日
                expiry = _dce_expiry_from_sina(item.raw_symbol)
                if expiry is not None:
                    item.expiry = expiry
            elif item.venue == "CFFEX":
                # 历史遗留的空到期日（含已到期合约）同样按股指规则回填，避免一次同步
                # 只修当前挂牌合约、库里旧合约仍永远为空。
                if stale_calendar is None:
                    stale_calendar = _fetch_trade_calendar() or []
                fallback = _cffex_index_expiry(item.raw_symbol, stale_calendar)
                if fallback is not None:
                    item.expiry = fallback[0]
        item.status = "delisted"  # futures 表无 delisted_at 列，到期日已在 expiry 字段
    db.commit()

    message = f"期货标的同步完成：新增 {inserted}，更新 {updated}，摘牌 {len(stale)}，挂牌 {len(rows)}"
    logger.info(message)
    expiry_sources: dict[str, int] = {}
    for row in rows:
        key = row.get("expiry_source") or "missing"
        expiry_sources[key] = expiry_sources.get(key, 0) + 1
    if expiry_sources.get("missing"):
        logger.warning(
            f"期货到期日仍有 {expiry_sources['missing']} 个合约为空（官方参数缺失且兜底失败），"
            "这些合约采集/回测会被生命周期校验拒绝"
        )
    return {
        "success": True,
        "message": message,
        "count": len(rows),
        "inserted": inserted,
        "updated": updated,
        "delisted": len(stale),
        "expiry_filled": sum(1 for row in rows if row["expiry"] is not None),
        "expiry_sources": expiry_sources,
    }
