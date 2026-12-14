"""A 股标的目录同步：akshare 全市场代码列表 → stock_instruments upsert。

数据源（2026-12-14 实测 akshare 1.20.74）：
- ak.stock_info_a_code_name()：全 A 股（沪/深/北交所）当前上市列表，约 5500+ 行
- ak.stock_info_sh_delist() / ak.stock_info_sz_delist()：沪深退市股及退市日期
同步只 insert/update，不物理删除：退市记录置 status='delisted' 保留，
避免历史回测引用悬空。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from collector.db.models import StockInstrument
from collector.services import us_sync
from instrument_ids import InstrumentId
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

#: 代码首位 → 交易所（9 开头为北交所 920 段）
_PREFIX_VENUE = {"6": "XSHG", "0": "XSHE", "3": "XSHE", "9": "BJSE"}
#: 代码前两位 → 板块（无匹配留空，board 列可空）
_BOARD_BY_PREFIX = {"60": "主板", "68": "科创板", "00": "主板", "30": "创业板", "92": "北交所"}
#: 全市场列表行数下限：低于它视为数据源异常拒绝写库（防把表刷成空/半截）
_MIN_STOCK_ROWS = 4000


def _fetch_a_code_name():
    """全 A 股当前上市列表（akshare 惰性导入：仅同步时需要，不拖慢后端启动）。"""
    import akshare as ak

    return ak.stock_info_a_code_name()


def _parse_day(value) -> date | None:
    """'2009-12-29' / NaT / None → date；解析不了返回 None。"""
    text = str(value or "").strip()
    if not text or text.lower() in {"nan", "nat"}:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def fetch_stock_rows() -> list[dict]:
    """拉取全 A 股当前上市列表并归一化；行数不足抛错拒绝写库。"""
    frame = _fetch_a_code_name()
    if frame is None or frame.empty or not {"code", "name"} <= set(frame.columns):
        raise RuntimeError("akshare 全 A 股列表返回为空或缺 code/name 列")

    rows: list[dict] = []
    for code, name in zip(frame["code"], frame["name"], strict=False):
        code = str(code).strip()
        venue = _PREFIX_VENUE.get(code[:1])
        if venue is None or len(code) != 6 or not code.isdigit():
            continue
        # 名称含对齐用空格（如「万  科Ａ」），去掉更利于搜索
        clean_name = "".join(str(name).split())
        # 数据源偶尔混入 NaN，清掉空白后仍是 "nan"，不能当名称写库
        if not clean_name or clean_name.lower() == "nan":
            continue
        rows.append({"code": code, "venue": venue, "name": clean_name, "board": _BOARD_BY_PREFIX.get(code[:2])})

    if len(rows) < _MIN_STOCK_ROWS:
        raise RuntimeError(f"全 A 股列表仅 {len(rows)} 行（下限 {_MIN_STOCK_ROWS}），疑似数据源异常，拒绝写库")
    return rows


def _fetch_delisted_dates() -> dict[str, date]:
    """退市代码 → 退市日期（沪：暂停上市日期；深：终止上市日期）。

    北交所暂无同口径退市接口，查不到日期的退市记录 delisted_at 留空。
    """
    # akshare 惰性导入：仅同步时需要，不拖慢后端启动
    import akshare as ak

    result: dict[str, date] = {}
    sh = ak.stock_info_sh_delist()
    for code, day in zip(sh["公司代码"], sh["暂停上市日期"], strict=False):
        parsed = _parse_day(day)
        if parsed is not None:
            result[str(code).strip()] = parsed
    sz = ak.stock_info_sz_delist()
    for code, day in zip(sz["证券代码"], sz["终止上市日期"], strict=False):
        parsed = _parse_day(day)
        if parsed is not None:
            result[str(code).strip()] = parsed
    return result


def _safe_delisted_dates() -> dict[str, date]:
    """退市表拉取失败不阻断主流程：只少一个日期，退市状态照常标记。"""
    try:
        return _fetch_delisted_dates()
    except Exception as exc:  # 数据源降级点，任何异常都不上抛
        logger.warning(f"退市股列表拉取失败，退市记录将不带日期: {exc}")
        return {}


def sync_stock_cn_a(db: Session) -> dict:
    """全 A 股 upsert + 退市维护；返回结构化结果（与 crypto 同 success/message 契约）。

    session 归调用方，异常时由调用方回滚。
    """
    rows = fetch_stock_rows()
    # 预载全表为 map：逐行 db.get 对约 1.1 万只股票会产生 1.1 万次 SQL 往返
    existing = {item.instrument_id: item for item in db.query(StockInstrument).all()}
    seen: set[str] = set()
    inserted = updated = 0
    for row in rows:
        instrument_id = str(InstrumentId.from_parts(row["code"], row["venue"]))
        seen.add(instrument_id)
        item = existing.get(instrument_id)
        if item is None:
            db.add(
                StockInstrument(
                    instrument_id=instrument_id,
                    asset_class="stock",
                    instrument_class="equity",
                    venue=row["venue"],
                    raw_symbol=row["code"],
                    name=row["name"],
                    status="active",
                    board=row["board"],
                    lot_size=100,
                    currency="CNY",
                )
            )
            inserted += 1
        else:
            item.name = row["name"]
            item.board = row["board"]
            item.status = "active"
            item.delisted_at = None  # 重新上市（罕见）时清除退市标记
            updated += 1

    # 库里 active 但已不在当前上市列表 → 退市；只置状态不删行（stale 从预载 map 派生，省一次全表查询）
    stale = [item for item in existing.values() if item.status == "active" and item.instrument_id not in seen]
    # 惰性拉取：没有退市候选就不请求退市表，省两次网络请求
    delisted_dates = _safe_delisted_dates() if stale else {}
    for item in stale:
        item.status = "delisted"
        item.delisted_at = delisted_dates.get(item.raw_symbol)
    db.commit()

    message = f"股票标的同步完成：新增 {inserted}，更新 {updated}，退市 {len(stale)}，在市 {len(rows)}"
    logger.info(message)
    return {
        "success": True,
        "message": message,
        "count": len(rows),
        "inserted": inserted,
        "updated": updated,
        "delisted": len(stale),
    }


def sync_stock(db: Session, market: str = "cn_a") -> dict:
    """股票目录同步按市场分派：cn_a（默认）/ us。

    两个市场的源、venue 推导、退市口径完全不同，各自独立实现；这里只做分派，
    不把两套逻辑揉进一个函数。新市场先加在这里，不要让调用方各自 if。
    """
    if market == "cn_a":
        return sync_stock_cn_a(db)
    if market == "us":
        return us_sync.sync_us(db)
    raise ValueError(f"未知股票市场: {market!r}（可选 cn_a / us）")
