"""原子文件写入：临时文件 + fsync + os.replace，避免进程中断留下半截 JSON/文本。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """同目录唯一临时文件写入后原子替换；读者只会看到旧内容或新内容。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def atomic_write_json(path: Path, payload: Any, *, indent: int = 2, cls: type[json.JSONEncoder] | None = None) -> None:
    """JSON 原子写入；default=str 与历史 task/result 落盘口径一致。"""
    text = json.dumps(payload, indent=indent, ensure_ascii=False, default=str, cls=cls)
    atomic_write_text(path, text)
