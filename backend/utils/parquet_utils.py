"""
Parquet 文件读写工具函数

提供 K线 数据的 Parquet 格式存储功能，包括：
- DataFrame 到 Parquet 的保存
- 从 Parquet 加载数据
- CSV 到 Parquet 的格式转换
- Parquet 文件元信息查询
"""

import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from utils.logger import LogType, get_logger
from utils.timestamp_utils import normalize_timestamp_column

try:  # POSIX 文件锁：跨进程串行化同一 parquet 的读改写
    import fcntl
except ImportError:  # pragma: no cover - Windows 退化为进程内锁
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = get_logger(__name__, LogType.APPLICATION)

# 同一进程内的按路径锁；fcntl 只跨进程，不解决同进程多线程/协程并发
_path_locks: dict[str, threading.RLock] = {}
_path_locks_guard = threading.Lock()
# flock 对同进程的不同 fd 不可重入：append 持锁后再调 save 时必须跳过二次 flock
_held_paths = threading.local()


@contextmanager
def _parquet_write_lock(file_path: Path) -> Iterator[None]:
    """串行化同一 parquet 文件的「读旧→合并→覆盖」。

    锁文件放在目标同目录（``<name>.parquet.lock``），跨进程用 flock，
    同进程用按路径的 RLock（append 持锁后会再调 save，需可重入）。
    """
    key = str(file_path.resolve())
    with _path_locks_guard:
        thread_lock = _path_locks.setdefault(key, threading.RLock())

    held = getattr(_held_paths, "set", None)
    if held is None:
        held = set()
        _held_paths.set = held

    with thread_lock:
        if key in held:
            # 同一线程的嵌套调用：外层已持有 flock，直接复用
            yield
            return

        file_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = file_path.with_name(file_path.name + ".lock")
        with open(lock_path, "a+") as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            held.add(key)
            try:
                yield
            finally:
                held.discard(key)
                if fcntl is not None:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def save_to_parquet(df: pd.DataFrame, file_path: Path, compression: str = "snappy") -> bool:
    """
    将 DataFrame 保存为 Parquet 格式

    Args:
        df: K线数据 DataFrame
        file_path: 目标文件路径（.parquet 后缀）
        compression: 压缩算法，可选 'snappy', 'gzip', 'zstd'

    Returns:
        bool: 是否保存成功
    """
    try:
        if df is None or df.empty:
            logger.warning(f"数据为空，跳过保存: {file_path}")
            return False

        # 确保数据类型正确
        df = _optimize_dtypes(df.copy())

        # 确保目录存在
        file_path.parent.mkdir(parents=True, exist_ok=True)

        with _parquet_write_lock(file_path):
            # 唯一临时文件：并发写同一目标时不会互相覆盖 .tmp；
            # os.replace 原子覆盖，读取方永远看到旧文件或新文件，不存在 unlink 空窗。
            fd, temp_name = tempfile.mkstemp(prefix=f".{file_path.stem}.", suffix=".tmp", dir=file_path.parent)
            os.close(fd)
            temp_path = Path(temp_name)
            try:
                df.to_parquet(temp_path, engine="pyarrow", compression=compression, index=False)
                os.replace(temp_path, file_path)
            finally:
                if temp_path.exists():
                    temp_path.unlink(missing_ok=True)

        logger.info(f"成功保存 Parquet 文件: {file_path} ({len(df)} 行)")
        return True

    except Exception as e:
        logger.error(f"保存 Parquet 文件失败: {e}")
        return False


def load_from_parquet(file_path: Path, columns: list[str] | None = None) -> pd.DataFrame:
    """
    从 Parquet 文件加载数据

    Args:
        file_path: Parquet 文件路径
        columns: 可选，指定加载的列（提升性能）

    Returns:
        pd.DataFrame: K线数据
    """
    if not file_path.exists():
        logger.warning(f"Parquet 文件不存在: {file_path}")
        return pd.DataFrame()

    try:
        df = pd.read_parquet(file_path, engine="pyarrow", columns=columns)
        logger.debug(f"成功加载 Parquet 文件: {file_path} ({len(df)} 行)")
        return df

    except Exception as e:
        logger.error(f"读取 Parquet 文件失败: {e}")
        return pd.DataFrame()


def append_to_parquet(df: pd.DataFrame, file_path: Path, compression: str = "snappy") -> bool:
    """追加数据到 Parquet 文件（读取-合并-重写策略）

    由于 Parquet 不支持直接追加，采用以下策略：
    1. 如果文件不存在，直接创建新文件
    2. 如果文件已存在，读取现有数据 → 合并 → 去重 → 重写

    注意：会自动检测历史文件中的时间列（如 ``open_time`` / ``transact_time``）并
    归一化为 ``timestamp``，避免新老数据合并时出现 ``timestamp_x/timestamp_y`` 歧义。
    新老数据时间戳单位不一致时（如 ms 行追加进 us 文件），新数据会先
    缩放到文件既有单位——单位混列会让读端按最大量级推断整列单位出错
    （见 factor/engine._timestamps_to_datetime）。
    """
    try:
        if df is None or df.empty:
            logger.warning("数据为空，跳过追加")
            return False

        # 确保目录存在
        file_path.parent.mkdir(parents=True, exist_ok=True)

        # 先将新数据的时间列归一化为 timestamp
        df = normalize_timestamp_column(df, on_missing="warn")

        if file_path.exists():
            # 读旧→合并→覆盖必须与其他 append 串行，否则后写者会覆盖先写者的数据
            with _parquet_write_lock(file_path):
                return _append_locked(df, file_path, compression)

        # 文件不存在或为空，直接保存（save 内部有锁；存在性判断在锁外，
        # 但 _append_locked 会在锁内再次检查，避免并发首次创建时丢数据）
        with _parquet_write_lock(file_path):
            if file_path.exists():
                return _append_locked(df, file_path, compression)
            return save_to_parquet(df, file_path, compression)

    except Exception as e:
        logger.error(f"追加数据到 Parquet 失败: {e}")
        return False


def _append_locked(df: pd.DataFrame, file_path: Path, compression: str) -> bool:
    """调用方必须持有 ``_parquet_write_lock``。"""
    existing_df = load_from_parquet(file_path)

    if not existing_df.empty:
        # 历史数据也归一化时间列
        existing_df = normalize_timestamp_column(existing_df, on_missing="warn")

        # 新数据单位对齐到文件既有单位，防止单位混列
        if "timestamp" in df.columns and "timestamp" in existing_df.columns:
            target_unit = _infer_timestamp_unit(existing_df["timestamp"])
            if target_unit:
                df = _align_timestamp_unit(df, target_unit)

        # 合并数据
        combined_df = pd.concat([existing_df, df], ignore_index=True)

        # 按时间戳去重（保留最新的）——仅在 timestamp 列存在时进行
        if "timestamp" in combined_df.columns:
            combined_df = combined_df.drop_duplicates(subset=["timestamp"], keep="last")
            combined_df = combined_df.sort_values("timestamp").reset_index(drop=True)

        logger.info(f"追加数据: {len(df)} 行 (合并后共 {len(combined_df)} 行)")
        return save_to_parquet(combined_df, file_path, compression)

    # 文件存在但读出来为空（损坏/空文件）：不能直接拿新数据覆盖前不做任何说明，
    # 但历史已不可读，保留原行为写入新数据；原子 replace 保证不会进一步写坏。
    return save_to_parquet(df, file_path, compression)


# 各精度单位相对秒的倍数（ns 值 = ts × ratio）
_TIMESTAMP_UNIT_RATIOS = {"s": 1, "ms": 10**3, "us": 10**6, "ns": 10**9}


def _infer_timestamp_unit(values: pd.Series) -> str | None:
    """按列内最大数值量级推断时间戳单位（s/ms/us/ns）。

    与读端（factor/engine._timestamps_to_datetime 等）的量级推断口径一致：
    ≥1e17→ns、≥1e14→us、≥1e11→ms、>0→s。用 max 而非首值，
    避免文件头部存在异单位残留行时误判。无法判定（空列/全 NaN）返回 None。
    """
    if values is None or len(values) == 0:
        return None
    try:
        vmax = float(pd.to_numeric(values, errors="coerce").max())
    except (TypeError, ValueError):
        return None
    if vmax != vmax or vmax <= 0:  # all-NaN 或非正数
        return None
    if vmax >= 1e17:
        return "ns"
    if vmax >= 1e14:
        return "us"
    if vmax >= 1e11:
        return "ms"
    return "s"


def _align_timestamp_unit(df: pd.DataFrame, target_unit: str) -> pd.DataFrame:
    """把 df 的 timestamp 列缩放到 target_unit（整数运算，防 float64 精度丢失）。

    源/目标倍率直接换算，不经 ns 中转——us×1e6 构造 ns 会超出 int64 范围。
    """
    ts = pd.to_numeric(df["timestamp"], errors="coerce")
    src_unit = _infer_timestamp_unit(ts)
    if src_unit is None or src_unit == target_unit:
        return df

    src_ratio, dst_ratio = _TIMESTAMP_UNIT_RATIOS[src_unit], _TIMESTAMP_UNIT_RATIOS[target_unit]
    out = df.copy()
    valid = ts.notna()
    if src_ratio > dst_ratio:  # src 更细（如 ns→us）：整除向粗对齐
        aligned = ts[valid].astype("int64") // (src_ratio // dst_ratio)
    else:  # src 更粗（如 s→ms）：乘法向细对齐
        aligned = ts[valid].astype("int64") * (dst_ratio // src_ratio)
    ts = ts.copy()
    ts[valid] = aligned
    out["timestamp"] = ts
    logger.info(f"追加数据时间戳单位已对齐: {src_unit} → {target_unit} ({int(valid.sum())} 行)")
    return out


def _optimize_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    """
    优化 DataFrame 的数据类型，减少存储空间

    Args:
        df: 原始 DataFrame

    Returns:
        pd.DataFrame: 优化后的 DataFrame
    """
    # 确保数值列使用合适的数据类型
    numeric_cols = ["open", "high", "low", "close", "volume"]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # 确保 timestamp 是整数（先丢弃非有限值再转换，避免 NA → int64 报错）
    if "timestamp" in df.columns:
        ts = pd.to_numeric(df["timestamp"], errors="coerce")
        valid_mask = ts.notna()
        if not valid_mask.all():
            df = df[valid_mask].copy()
            ts = ts[valid_mask]
        df["timestamp"] = ts.astype("int64").values

    # 确保 symbol 和 interval 是字符串类型
    string_cols = ["symbol", "interval"]
    for col in string_cols:
        if col in df.columns:
            df[col] = df[col].astype("string")

    return df


def convert_csv_to_parquet(csv_path: Path, parquet_path: Path | None = None) -> bool:
    """
    将 CSV 文件转换为 Parquet 格式（用于历史数据迁移）

    Args:
        csv_path: CSV 文件路径
        parquet_path: 输出 Parquet 路径，默认与 CSV 同名

    Returns:
        bool: 是否转换成功
    """
    if not csv_path.exists():
        logger.error(f"CSV 文件不存在: {csv_path}")
        return False

    if parquet_path is None:
        parquet_path = csv_path.with_suffix(".parquet")

    try:
        logger.info(f"开始转换 CSV → Parquet: {csv_path}")
        df = pd.read_csv(csv_path)
        success = save_to_parquet(df, parquet_path)

        if success:
            logger.info(f"转换成功: {parquet_path}")
        else:
            logger.error(f"转换失败: {csv_path}")

        return success

    except Exception as e:
        logger.error(f"CSV 转 Parquet 失败: {csv_path}, 错误: {e}")
        return False


def batch_convert_csv_to_parquet(directory: Path, pattern: str = "*.csv", delete_original: bool = False) -> dict:
    """
    批量将目录下的 CSV 文件转换为 Parquet 格式

    Args:
        directory: 要转换的目录
        pattern: 文件匹配模式，默认 *.csv
        delete_original: 是否删除原始 CSV 文件

    Returns:
        dict: 转换统计信息 {
            'total': 总文件数,
            'success': 成功数,
            'failed': 失败数,
            'files': 转换结果列表
        }
    """
    stats = {"total": 0, "success": 0, "failed": 0, "files": []}

    csv_files = list(directory.glob(pattern))
    stats["total"] = len(csv_files)

    logger.info(f"开始批量转换: {directory}, 共 {stats['total']} 个 CSV 文件")

    for csv_file in csv_files:
        parquet_file = csv_file.with_suffix(".parquet")
        success = convert_csv_to_parquet(csv_file, parquet_file)

        result = {
            "csv": str(csv_file),
            "parquet": str(parquet_file),
            "success": success,
        }
        stats["files"].append(result)

        if success:
            stats["success"] += 1

            # 可选：删除原始 CSV 文件
            if delete_original:
                csv_file.unlink()
                logger.info(f"已删除原始 CSV: {csv_file}")
        else:
            stats["failed"] += 1

    logger.info(f"批量转换完成: 成功 {stats['success']}/{stats['total']}, 失败 {stats['failed']}")
    return stats


def get_parquet_info(file_path: Path) -> dict:
    """
    获取 Parquet 文件的元信息

    Args:
        file_path: Parquet 文件路径

    Returns:
        dict: 包含行数、列数、大小等信息
    """
    if not file_path.exists():
        return {}

    try:
        # 使用 PyArrow 读取元数据（无需加载全部数据）
        import pyarrow.parquet as pq

        pf = pq.ParquetFile(file_path)

        return {
            "num_rows": pf.metadata.num_rows,
            "num_columns": pf.metadata.num_columns,
            "file_size_bytes": os.path.getsize(file_path),
            "file_size_mb": round(os.path.getsize(file_path) / (1024 * 1024), 2),
            "created_at": pd.Timestamp.fromtimestamp(file_path.stat().st_ctime).isoformat(),
            "modified_at": pd.Timestamp.fromtimestamp(file_path.stat().st_mtime).isoformat(),
            "schema": str(pf.schema_arrow),
            "path": str(file_path),
        }

    except Exception as e:
        logger.error(f"获取 Parquet 文件信息失败: {e}")
        return {}


def load_kline_data_auto(file_path: Path) -> pd.DataFrame:
    """
    智能加载 K线 数据（自动识别 CSV 或 Parquet 格式）

    用于向后兼容，在过渡期同时支持两种格式

    Args:
        file_path: 数据文件路径（可以是 .csv 或 .parquet）

    Returns:
        pd.DataFrame: K线数据
    """
    # 直接匹配后缀
    if file_path.suffix == ".parquet":
        return load_from_parquet(file_path)
    elif file_path.suffix == ".csv":
        logger.warning(f"使用旧版 CSV 格式: {file_path}")
        try:
            return pd.read_csv(file_path)
        except Exception as e:
            logger.error(f"读取 CSV 文件失败: {e}")
            return pd.DataFrame()

    # 尝试自动检测格式
    parquet_path = file_path.with_suffix(".parquet")
    if parquet_path.exists():
        return load_from_parquet(parquet_path)

    csv_path = file_path.with_suffix(".csv")
    if csv_path.exists():
        logger.warning(f"使用旧版 CSV 格式: {csv_path}")
        try:
            return pd.read_csv(csv_path)
        except Exception as e:
            logger.error(f"读取 CSV 文件失败: {e}")
            return pd.DataFrame()

    logger.error(f"未找到数据文件: {file_path}")
    return pd.DataFrame()


def list_parquet_files(directory: Path, pattern: str = "*.parquet") -> list[Path]:
    """
    列出目录下所有 Parquet 文件

    Args:
        directory: 目录路径
        pattern: 文件匹配模式

    Returns:
        List[Path]: Parquet 文件列表
    """
    if not directory.exists():
        logger.warning(f"目录不存在: {directory}")
        return []

    return sorted(directory.glob(pattern))


def get_directory_stats(directory: Path) -> dict:
    """
    获取目录下所有 Parquet 文件的统计信息

    Args:
        directory: 目录路径

    Returns:
        dict: 统计信息 {
            'total_files': 文件数,
            'total_rows': 总行数,
            'total_size_mb': 总大小(MB),
            'files': 各文件信息列表
        }
    """
    files = list_parquet_files(directory)

    stats = {
        "total_files": len(files),
        "total_rows": 0,
        "total_size_mb": 0.0,
        "files": [],
    }

    for file_path in files:
        info = get_parquet_info(file_path)
        if info:
            stats["total_rows"] += info.get("num_rows", 0)
            stats["total_size_mb"] += info.get("file_size_mb", 0)
            stats["files"].append(info)

    # 四舍五入总大小
    stats["total_size_mb"] = round(stats["total_size_mb"], 2)

    return stats
