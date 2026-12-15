"""美股标的目录同步：Nasdaq Trader 官方符号目录 → stock_instruments upsert。

数据源（2026-12-14 实测，均无需 token）：
- nasdaqlisted.txt：NASDAQ 上市证券 → venue 固定 XNAS
- otherlisted.txt：其他交易所，只取 Exchange=N（NYSE） → XNYS

东财 `stock_us_spot_em` 已实测否决：push2 接口限流，且 akshare 固定 pz=100 翻 ~85 页必被拒。

收录口径（档 2）：排除 ETF、名称含 warrant/unit/right/preferred/depositary/notes 的证券、
不满足 us_share_spec 的 `$` 优先股。实测过滤后 5232 只（XNYS 2006 + XNAS 3226）。
同步只 insert/update，不物理删除：退市记录置 status='delisted' 保留，避免历史回测引用悬空。
"""

from __future__ import annotations

import os

import pandas as pd
from sqlalchemy.orm import Session

from collector.config import get_binance_proxy
from collector.db.models import StockInstrument
from config.settings import get_settings
from instrument_ids import InstrumentId
from market.us.share import US_VENUES, us_share_spec
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

#: 目录文件地址（静态管道符文本）
_NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
_OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"

#: otherlisted 的 Exchange 码 → venue；只有 N（NYSE）入库
#: AMEX(A)/Arca(P)/BATS(Z)/IEX(V) 等一律跳过：US_VENUES 只有 XNYS/XNAS，塞进来采集必失败
_OTHER_EXCHANGE_VENUE = {"N": "XNYS"}

#: 名称关键词：权证/unit/right/优先股/存托凭证/票据，均不含可交易普通股日线
_NAME_SKIP_KEYWORDS = ("warrant", "unit", "right", "preferred", "depositary", "notes")

#: 过滤后行数下限：低于它视为数据源异常，拒绝写库（实测 5232 只）
_MIN_US_ROWS = 3000

#: 上次同步的跳过计数 / 样例（最多留 5 个），供结果与日志披露，不静默丢弃
_last_skipped: dict[str, int] = {}
_last_samples: dict[str, list[str]] = {}


def _configured_proxy() -> str | None:
    """当前配置的代理地址；未配置返回 None（直连）。

    只读应用配置，不读 shell 环境变量：本机 shell 可能残留失效代理，
    直接继承环境会 ProxyError（2026-12-14 实测），反而必须显式绕过。
    """
    return get_binance_proxy() or get_settings().proxy_url


def apply_akshare_proxy() -> None:
    """目录/行情请求前统一代理设置：有配置透传，无配置显式置空 + NO_PROXY=*。

    美股目录（pandas 读 URL）和 akshare 行情都走 requests，两处要一致：
    环境变量影响 requests，akshare 内部的 set_proxies 影响其自带 session。
    """
    # akshare 惰性导入：目录/采集才需要，不拖慢后端启动
    import akshare.utils.context as akshare_context

    proxy = _configured_proxy()
    if proxy:
        for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ[key] = proxy
        os.environ.pop("NO_PROXY", None)
        os.environ.pop("no_proxy", None)
        akshare_context.set_proxies({"http": proxy, "https": proxy})
    else:
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"
        for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ.pop(key, None)
        akshare_context.set_proxies({})


def _read_directory(url: str) -> pd.DataFrame:
    """读一份管道符目录文件；剔除末尾 "File Creation Time" 汇总行与测试证券。

    dtype=str 防止 ticker（如 BRK.B / AAC.U）被 pandas 猜成数值或日期。
    注意两个文件的代码列名不同：nasdaqlisted 是 Symbol，otherlisted 是 ACT Symbol。
    """
    apply_akshare_proxy()
    frame = pd.read_csv(url, sep="|", dtype=str)
    if "Symbol" not in frame.columns and "ACT Symbol" in frame.columns:
        frame = frame.rename(columns={"ACT Symbol": "Symbol"})
    if "Symbol" not in frame.columns or "Security Name" not in frame.columns:
        raise RuntimeError(f"目录缺少 Symbol/Security Name 列（实际 {list(frame.columns)}），疑似数据源改版")
    mask = frame["Symbol"].notna() & ~frame["Symbol"].str.contains("File Creation Time", na=False)
    if "Test Issue" in frame.columns:
        mask &= frame["Test Issue"].fillna("N").str.strip().str.upper() != "Y"
    return frame[mask]


def _fetch_nasdaq_listed() -> pd.DataFrame:
    return _read_directory(_NASDAQ_LISTED_URL)


def _fetch_other_listed() -> pd.DataFrame:
    return _read_directory(_OTHER_LISTED_URL)


def _bump(category: str, sample: str) -> None:
    """跳过计数 + 前 5 个样例。"""
    _last_skipped[category] = _last_skipped.get(category, 0) + 1
    samples = _last_samples.setdefault(category, [])
    if len(samples) < 5:
        samples.append(sample)


def _collect(frame: pd.DataFrame, venue: str | None, out: dict[str, dict]) -> None:
    """把一份目录归一到 {instrument_id: row}；venue=None 表示用 Exchange 列推导（otherlisted）。"""
    for record in frame.to_dict("records"):
        ticker = str(record.get("Symbol") or "").strip().upper()
        name = " ".join(str(record.get("Security Name") or "").split())
        target_venue = venue
        if target_venue is None:
            target_venue = _OTHER_EXCHANGE_VENUE.get(str(record.get("Exchange") or "").strip().upper())
            if target_venue is None:
                _bump("unsupported_exchange", ticker)
                continue
        if str(record.get("ETF") or "").strip().upper() == "Y":
            _bump("etf", ticker)
            continue
        if any(keyword in name.lower() for keyword in _NAME_SKIP_KEYWORDS):
            _bump("name_keyword", ticker)
            continue
        # 空名/NaN 名称不能入库；先过滤名字再校验 ticker，避免脏名混进目录
        if not name or name.lower() == "nan":
            _bump("empty_name", ticker)
            continue
        try:
            spec = us_share_spec(f"{ticker}.{target_venue}")
        except ValueError:
            # ABR$D 这类 `$` 优先股走这里：不放宽正则，直接跳过并计数
            _bump("invalid_ticker", ticker)
            continue
        out[spec.instrument_id] = {"raw_symbol": spec.raw_symbol, "venue": spec.venue, "name": name}


def fetch_us_rows() -> list[dict]:
    """拉取 NYSE + NASDAQ 当前上市目录并归一化；低于下限抛错拒绝写库。"""
    _last_skipped.clear()
    _last_samples.clear()
    rows: dict[str, dict] = {}
    _collect(_fetch_nasdaq_listed(), "XNAS", rows)
    _collect(_fetch_other_listed(), None, rows)

    if len(rows) < _MIN_US_ROWS:
        raise RuntimeError(
            f"美股目录仅 {len(rows)} 行（下限 {_MIN_US_ROWS}），疑似数据源异常，拒绝写库；跳过统计 {_last_skipped}"
        )
    return list(rows.values())


def last_skipped() -> dict[str, int]:
    """最近一次 fetch_us_rows 的跳过计数（etf / unsupported_exchange / name_keyword / ...）。"""
    return dict(_last_skipped)


def skipped_samples() -> dict[str, list[str]]:
    """最近一次 fetch_us_rows 的跳过样例（每类最多 5 个）。"""
    return {key: list(value) for key, value in _last_samples.items()}


def sync_us(db: Session) -> dict:
    """美股目录 upsert + 退市维护；返回结构化结果（与 crypto / A 股同 success/message 契约）。

    session 归调用方，异常时由调用方回滚。
    """
    rows = fetch_us_rows()
    # 预载现有美股行：逐行 db.get 对 5000+ 只标的会产生 5000+ 次 SQL 往返
    existing = {
        item.instrument_id: item
        for item in db.query(StockInstrument).filter(StockInstrument.venue.in_(US_VENUES)).all()
    }
    seen: set[str] = set()
    inserted = updated = 0
    for row in rows:
        instrument_id = str(InstrumentId.from_parts(row["raw_symbol"], row["venue"]))
        seen.add(instrument_id)
        item = existing.get(instrument_id)
        if item is None:
            db.add(
                StockInstrument(
                    instrument_id=instrument_id,
                    asset_class="stock",
                    instrument_class="equity",
                    venue=row["venue"],
                    raw_symbol=row["raw_symbol"],
                    name=row["name"],
                    status="active",
                    board=None,  # 美股无 A 股板块语义
                    lot_size=1,
                    currency="USD",
                )
            )
            inserted += 1
        else:
            item.name = row["name"]
            item.status = "active"
            item.delisted_at = None  # 重新上市（罕见）时清除退市标记
            updated += 1

    # 库里 active 但已不在当前目录 → 退市；只置状态不删行。
    # Nasdaq Trader 目录不提供退市日期，delisted_at 留空（与北交所同口径）
    stale = [item for item in existing.values() if item.status == "active" and item.instrument_id not in seen]
    for item in stale:
        item.status = "delisted"
        item.delisted_at = None
    db.commit()

    skipped = last_skipped()
    message = (
        f"美股标的同步完成：新增 {inserted}，更新 {updated}，退市 {len(stale)}，在市 {len(rows)}，"
        f"跳过 {sum(skipped.values())}"
    )
    logger.info(message)
    return {
        "success": True,
        "message": message,
        "count": len(rows),
        "inserted": inserted,
        "updated": updated,
        "delisted": len(stale),
        "skipped": skipped,
        "skipped_samples": skipped_samples(),
    }
