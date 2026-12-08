# 复用 utils 中的工具函数（避免代码重复）
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING

import pyarrow.parquet as pq

from utils import filter_by_date_range, get_source_data_dir, normalize_symbol
from utils.parquet_layout import crypto_kline_roots, find_crypto_kline_file, legacy_crypto_kline_path
from utils.parquet_utils import load_from_parquet

from .data_provider import DataProvider

if TYPE_CHECKING:
    from pathlib import Path

    import pandas as pd


# 进程内 K 线整文件读盘缓存：{path: (mtime_ns, size, DataFrame)}
# ponytail: 上限 8 是经验值（单文件多为数十 MB，全驻留约数百 MB）；
# 品种规模继续增大后的升级路径是 Arrow Dataset / DuckDB 直查，而非加大内存缓存。
_KLINE_CACHE_MAX_FILES = 8
_kline_cache: OrderedDict[str, tuple[int, int, pd.DataFrame]] = OrderedDict()
_kline_cache_lock = threading.Lock()


def _clear_kline_cache() -> None:
    """清空读盘缓存（主要供测试与"强制刷新"场景使用）。"""
    with _kline_cache_lock:
        _kline_cache.clear()


def _read_kline_cached(parquet_path: Path) -> pd.DataFrame:
    """读取整文件 K 线并缓存；以 (mtime_ns, size) 为失效指纹，返回副本以防调用方修改。"""
    key = str(parquet_path)
    stat = parquet_path.stat()
    fingerprint = (stat.st_mtime_ns, stat.st_size)

    with _kline_cache_lock:
        hit = _kline_cache.get(key)
        if hit is not None and (hit[0], hit[1]) == fingerprint:
            _kline_cache.move_to_end(key)
            return hit[2].copy()

    df = load_from_parquet(parquet_path)

    with _kline_cache_lock:
        _kline_cache[key] = (fingerprint[0], fingerprint[1], df)
        _kline_cache.move_to_end(key)
        while len(_kline_cache) > _KLINE_CACHE_MAX_FILES:
            _kline_cache.popitem(last=False)

    return df.copy()


class ParquetDataProvider(DataProvider):
    """Parquet 文件数据提供者

    从本地 Parquet 文件读取K线数据，支持时间范围筛选。
    文件路径结构：{base_dir}/crypto/{spot|future}/klines/{interval}/{symbol}.parquet
    """

    def __init__(self, base_dir: Path | None = None):
        """
        初始化 Parquet 数据提供者

        Args:
            base_dir: 数据根目录，默认为 backend/data/source
        """
        if base_dir is None:
            base_dir = get_source_data_dir()
        self.base_dir = base_dir

    def _klines_dirs(self, candle_type: str) -> list[Path]:
        """返回指定市场所有 K 线根目录：各 Venue 在前，旧布局（无 Venue）垫底。

        与采集器落盘布局（``utils.parquet_layout``）同源，读完即用、不缓存目录。
        """
        return crypto_kline_roots(self.base_dir, candle_type)

    def get_kline_data(
        self,
        symbol: str,
        interval: str,
        candle_type: str = "spot",
        start: str | None = None,
        end: str | None = None,
        columns: list[str] | None = None,
        venue: str | None = None,
    ) -> pd.DataFrame:
        """
        从 Parquet 文件获取K线数据

        Args:
            symbol: 交易对符号（如 BTCUSDT）
            interval: 时间周期（如 1h, 15m）
            candle_type: 市场类型 (spot/future)
            start: 开始时间 (YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS)
            end: 结束时间
            columns: 可选，只读取指定列；文件中不存在的列自动忽略
            venue: 可选，显式交易所目录；None 表示跨 Venue 查找（多命中抛 AmbiguousKlineFile）

        Returns:
            pd.DataFrame: 包含 timestamp, open, high, low, close, volume 的DataFrame

        Raises:
            FileNotFoundError: 当Parquet文件不存在时
        """
        norm_symbol = normalize_symbol(symbol)
        parquet_path = find_crypto_kline_file(self.base_dir, candle_type, interval, norm_symbol, venue)

        if parquet_path is None:
            parquet_path = legacy_crypto_kline_path(self.base_dir, candle_type, interval, norm_symbol)
            msg = (
                f"未找到 {symbol} {interval} 的Parquet文件\n"
                f"预期路径: {parquet_path}\n"
                f"提示: 请先在「数据管理」页下载该品种数据，或使用 download 命令"
            )
            raise FileNotFoundError(msg)

        # 读 footer schema 与投影列取交集：不同下载源列不全（如缺 quote_volume），
        # 直接把缺失列传给 pyarrow 会抛错
        projected: list[str] | None = None
        if columns is not None:
            available = set(pq.ParquetFile(parquet_path).schema_arrow.names)
            projected = [c for c in columns if c in available]
            if not projected:
                return pd.DataFrame()

        # 缓存整文件；有投影时在内存选列（footer schema 已校验过交集）
        df = _read_kline_cached(parquet_path)
        if projected is not None:
            df = df[projected].copy()

        # 应用时间范围筛选
        if not df.empty and (start or end):
            df = filter_by_date_range(df, start, end)

        return df

    def list_available_symbols(self, candle_type: str = "spot", interval: str | None = None) -> list[dict]:
        """
        扫描并列出所有可用的交易对

        Args:
            candle_type: 市场类型 (spot/future)
            interval: 可选，筛选特定时间周期的交易对

        Returns:
            List[Dict]: [{symbol: str, intervals: List[str]}, ...]
        """
        symbols_dict: dict[str, dict] = {}
        for root in self._klines_dirs(candle_type):
            if not root.is_dir():
                continue
            # 仅扫描指定周期，否则遍历全部周期子目录
            if interval is not None:
                interval_dirs = [root / interval]
            else:
                interval_dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)

            for interval_dir in interval_dirs:
                if not interval_dir.is_dir():
                    continue
                interval_name = interval_dir.name
                # 文件名即交易对（如 BTCUSDT.parquet）
                for data_file in interval_dir.glob("*.parquet"):
                    entry = symbols_dict.setdefault(data_file.stem, {"symbol": data_file.stem, "intervals": []})
                    if interval_name not in entry["intervals"]:
                        entry["intervals"].append(interval_name)

        for entry in symbols_dict.values():
            entry["intervals"].sort()

        return [symbols_dict[name] for name in sorted(symbols_dict)]

    def get_available_intervals(self, symbol: str, candle_type: str = "spot") -> list[str]:
        """
        获取指定交易对的可用时间周期

        Args:
            symbol: 交易对符号（如 BTCUSDT）
            candle_type: 市场类型 (spot/future)

        Returns:
            List[str]: 如 ['1m', '5m', '15m', '1h', '4h', '1d']
        """
        norm_symbol = normalize_symbol(symbol)
        # 周期目录下存在该交易对的 parquet，即视为该周期可用（跨 Venue 取并集）
        return sorted(
            {
                interval_dir.name
                for root in self._klines_dirs(candle_type)
                if root.is_dir()
                for interval_dir in root.iterdir()
                if interval_dir.is_dir() and (interval_dir / f"{norm_symbol}.parquet").is_file()
            }
        )

    # DataProvider 抽象接口实现
    def list_symbols(self, candle_type: str = "spot") -> list:
        """列出可用的交易对（DataProvider 接口实现）"""
        result = self.list_available_symbols(candle_type=candle_type)
        return [item["symbol"] for item in result]

    def list_intervals(self, symbol: str, candle_type: str = "spot") -> list:
        """列出指定交易对可用的K线周期（DataProvider 接口实现）"""
        return self.get_available_intervals(symbol=symbol, candle_type=candle_type)
