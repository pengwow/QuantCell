"""国内期货标的目录同步：akshare CTP 费率表 → futures_instruments upsert。

数据源选型（2026-12-14 实测 akshare 1.20.74）：futures_fee_ctp 单接口覆盖
CZCE/CFFEX/DCE/SHFE/INE/GFEX 六所全部挂牌合约（约 880 行），且自带合约乘数、
最小跳动、保证金率与持仓量。交易所官网接口不可靠（大商所反爬 412、上期所合约
信息返回旧数据），不作数据源。到期日无可靠接口，从合约代码推交付月取月末近似。
同步只 insert/update，摘牌合约置 status='delisted' 保留，不物理删除。
"""

from __future__ import annotations

import re
from datetime import date, timedelta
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


def _fetch_fee_ctp():
    """六所挂牌合约 + 费率/乘数/持仓量（akshare 惰性导入：仅同步时需要）。"""
    import akshare as ak

    return ak.futures_fee_ctp()


def _expiry_from_symbol(symbol: str) -> date | None:
    """从合约代码尾部数字推交付月，到期日记为该月末最后一天。

    ponytail: 各品种最后交易日规则不同（第 10 个交易日 / 15 日 / 第 3 周五…），
    精确到期日需逐所规则接口（当前不可靠），目录展示与「是否摘牌」判断用月末
    近似足够；需要精确值时再接交易所规则数据源。
    """
    matched = re.search(r"(\d{3,4})$", symbol)
    if not matched:
        return None
    digits = matched.group(1)
    if len(digits) == 4:  # cu2605 / IF2603：YYMM
        year, month = 2000 + int(digits[:2]), int(digits[2:])
    else:  # SR605（郑商所）：YMM，2020s 单年份段
        year, month = 2020 + int(digits[0]), int(digits[1:])
    if not 1 <= month <= 12:
        return None
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


def _to_decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except Exception:  # 脏数据留空，不让整批失败
        return None
    return None if result.is_nan() else result


def fetch_futures_rows() -> list[dict]:
    """拉取六所当前挂牌合约并归一化；行数不足抛错拒绝写库。"""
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
        rows.append(
            {
                "symbol": symbol,
                "venue": venue,
                "underlying": underlying,
                "name": name,
                "multiplier": _to_decimal(record["合约乘数"]),
                "tick_size": _to_decimal(record["最小跳动"]),
                "margin_rate": _to_decimal(record["做多保证金率"]),
                "expiry": _expiry_from_symbol(symbol),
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
            item.expiry = row["expiry"]
            item.is_main = row["is_main"]
            updated += 1

    # 库里 active 但已不在当前挂牌列表 → 摘牌；只置状态不删行（stale 从预载 map 派生，省一次全表查询）
    stale = [item for item in existing.values() if item.status == "active" and item.instrument_id not in seen]
    for item in stale:
        item.status = "delisted"  # futures 表无 delisted_at 列，到期日已在 expiry 字段
    db.commit()

    message = f"期货标的同步完成：新增 {inserted}，更新 {updated}，摘牌 {len(stale)}，挂牌 {len(rows)}"
    logger.info(message)
    return {
        "success": True,
        "message": message,
        "count": len(rows),
        "inserted": inserted,
        "updated": updated,
        "delisted": len(stale),
    }
