"""K 线 Parquet 落盘布局：唯一负责「Venue 分区目录」的模块。

新布局（写入方只写这里）::

    {root}/crypto/{VENUE}/{spot|future}/klines/{interval}/{raw}.parquet

旧布局（只读兼容，迁移前的存量文件）::

    {root}/crypto/{spot|future}/klines/{interval}/{raw}.parquet

同一 raw 在 BINANCE / OKX 下是不同文件；读取方不知道 Venue 时扫描全部
Venue，命中多个就报歧义，而不是随便挑一个把别人的数据当成自己的。
"""

from __future__ import annotations

from pathlib import Path

KlineMarket = str


class AmbiguousKlineFile(ValueError):
    """同一 raw/interval 在多个 Venue 下都有文件，调用方必须显式指定 venue。"""

    def __init__(self, raw_symbol: str, interval: str, venues: list[str]):
        self.raw_symbol = raw_symbol
        self.interval = interval
        self.venues = venues
        super().__init__(
            f"{raw_symbol} {interval} 在多个 Venue 下都有数据（{', '.join(venues)}），请显式指定 venue 后再读取"
        )


def canonical_venue(exchange: str) -> str:
    """交易所/下载器标识 → 目录 Venue 段（大写，去掉下载器的市场后缀）。"""
    value = str(exchange or "").strip().upper()
    for suffix in ("_SPOT", "_FUTURES", "_SWAP"):
        if value.endswith(suffix):
            value = value[: -len(suffix)]
            break
    if not value:
        raise ValueError("venue 不能为空")
    return value


def kline_market(candle_type: str) -> str:
    """行情口径 → 目录市场段；与既有 ``spot/future`` 目录约定一致。"""
    return "spot" if str(candle_type or "").strip().lower() == "spot" else "future"


def crypto_kline_dir(root: Path, venue: str, candle_type: str, interval: str) -> Path:
    if not interval:
        raise ValueError("interval 不能为空")
    return Path(root) / "crypto" / canonical_venue(venue) / kline_market(candle_type) / "klines" / interval


def crypto_kline_path(root: Path, venue: str, candle_type: str, interval: str, raw_symbol: str) -> Path:
    return crypto_kline_dir(root, venue, candle_type, interval) / f"{raw_symbol}.parquet"


def legacy_crypto_kline_path(root: Path, candle_type: str, interval: str, raw_symbol: str) -> Path:
    return Path(root) / "crypto" / kline_market(candle_type) / "klines" / interval / f"{raw_symbol}.parquet"


def is_venue_segment(name: str) -> bool:
    """``crypto/`` 下这一层是 Venue 还是旧的 ``spot/future`` 市场段。"""
    return name.upper() not in {"SPOT", "FUTURE", "FUTURES"}


def crypto_kline_roots(root: Path, candle_type: str) -> list[Path]:
    """所有可能存放该市场 K 线的根目录：各 Venue 在前，旧布局垫底。"""
    base = Path(root) / "crypto"
    roots: list[Path] = []
    if base.is_dir():
        roots.extend(
            child / kline_market(candle_type) / "klines"
            for child in sorted(base.iterdir())
            if child.is_dir()
            and is_venue_segment(child.name)
            and (child / kline_market(candle_type) / "klines").is_dir()
        )
    roots.append(base / kline_market(candle_type) / "klines")
    return roots


def crypto_kline_files(root: Path, candle_type: str) -> list[Path]:
    """该市场下全部 K 线文件（含旧布局），供统计/归档遍历。"""
    files: list[Path] = []
    for klines_root in crypto_kline_roots(root, candle_type):
        if klines_root.is_dir():
            files.extend(path for path in klines_root.rglob("*.parquet") if path.is_file())
    return files


def find_crypto_kline_file(
    root: Path,
    candle_type: str,
    interval: str,
    raw_symbol: str,
    venue: str | None = None,
) -> Path | None:
    """按「指定 Venue → 唯一 Venue → 旧布局」找文件；多 Venue 且未指定则抛歧义。"""
    if venue:
        candidate = crypto_kline_path(root, venue, candle_type, interval, raw_symbol)
        if candidate.is_file():
            return candidate
    else:
        matches = [
            (child.name, crypto_kline_path(root, child.name, candle_type, interval, raw_symbol))
            for child in (Path(root) / "crypto").glob("*")
            if child.is_dir() and is_venue_segment(child.name)
        ]
        matches = [(name, path) for name, path in matches if path.is_file()]
        if len(matches) > 1:
            raise AmbiguousKlineFile(raw_symbol, interval, sorted(name for name, _ in matches))
        if matches:
            return matches[0][1]

    legacy = legacy_crypto_kline_path(root, candle_type, interval, raw_symbol)
    return legacy if legacy.is_file() else None
