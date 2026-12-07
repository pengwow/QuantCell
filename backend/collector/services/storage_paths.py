"""采集/读取共用的 Parquet 路径解析。

唯一负责 ``instrument_id -> Venue 分区路径`` 的模块。其他模块（下载器、归档、
质量、回测读取）不得自行拼路径。

新布局：
- crypto K 线：``{root}/crypto/{VENUE}/{spot|future}/klines/{interval}/{raw}.parquet``
- crypto 衍生：``{root}/crypto/{VENUE}/{fundingRate|openInterest}/{um|cm}/{raw}/*.parquet``
- stock K 线：``{root}/stock/{VENUE}/klines/1d/{raw}.parquet``

旧布局（无 Venue）只读兼容：
- ``{root}/crypto/{spot|future}/klines/{interval}/{raw}.parquet``
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from instrument_ids import InstrumentId, to_raw_symbol

AssetClass = Literal["crypto", "stock", "futures"]
KlineMarket = Literal["spot", "future"]
DerivMarket = Literal["um", "cm"]


def normalize_venue(venue: str) -> str:
    value = str(venue or "").strip().upper()
    if not value:
        raise ValueError("venue 不能为空")
    return value


def kline_market(instrument_class: str) -> KlineMarket:
    """数据目录里的市场段：spot / future（与现有目录约定一致）。"""
    normalized = str(instrument_class or "").strip().lower()
    if normalized == "spot":
        return "spot"
    if normalized in {"swap", "futures"}:
        return "future"
    raise ValueError(f"不支持 K 线采集的 instrument_class={instrument_class!r}")


def deriv_market(settle: str | None) -> DerivMarket:
    """衍生数据的市场段：USDT 结算 → um，币本位 → cm。"""
    normalized = str(settle or "usdt").strip().lower()
    return "cm" if normalized in {"coin", "cm", "coin_margin"} else "um"


def crypto_kline_path(root: Path, instrument_id: str, interval: str, instrument_class: str) -> Path:
    parsed = InstrumentId(instrument_id)
    if not interval:
        raise ValueError("interval 不能为空")
    return (
        Path(root)
        / "crypto"
        / normalize_venue(parsed.venue)
        / kline_market(instrument_class)
        / "klines"
        / interval
        / f"{to_raw_symbol(parsed)}.parquet"
    )


def crypto_deriv_path(
    root: Path,
    instrument_id: str,
    kind: str,
    settle: str | None = None,
) -> Path:
    parsed = InstrumentId(instrument_id)
    return (
        Path(root)
        / "crypto"
        / normalize_venue(parsed.venue)
        / kind
        / deriv_market(settle)
        / to_raw_symbol(parsed)
    )


def stock_kline_path(root: Path, instrument_id: str, interval: str = "1d") -> Path:
    parsed = InstrumentId(instrument_id)
    return (
        Path(root)
        / "stock"
        / normalize_venue(parsed.venue)
        / "klines"
        / interval
        / f"{parsed.symbol}.parquet"
    )


def legacy_crypto_kline_path(root: Path, market: str, interval: str, raw_symbol: str) -> Path:
    return Path(root) / "crypto" / kline_market(market) / "klines" / interval / f"{raw_symbol}.parquet"


def legacy_crypto_deriv_path(root: Path, kind: str, market: str, raw_symbol: str) -> Path:
    return Path(root) / kind / deriv_market(market) / raw_symbol


def is_legacy_kline_path(root: Path, path: Path) -> bool:
    """旧布局 ``crypto/{spot|future}/klines/...``；新布局 Venue 段在 crypto 之后。"""
    try:
        relative = Path(path).resolve().relative_to(Path(root).resolve())
    except ValueError:
        return False
    parts = relative.parts
    return len(parts) >= 3 and parts[0] == "crypto" and parts[1] in {"spot", "future"} and "klines" in parts
