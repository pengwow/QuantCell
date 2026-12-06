"""历史回测/worker JSON 的 instrument_id 迁移命令。

用法（在 backend 目录）：
  uv run python scripts/migrate_instrument_ids.py --dry-run --default-venue BINANCE
  uv run python scripts/migrate_instrument_ids.py --apply --default-venue BINANCE

数据库列由 Alembic 53 迁移。此命令只处理 data/backtest_tasks、
data/backtest_results 与 backtest_tasks.backtest_config JSON。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

# 直接执行 scripts/xxx.py 时 sys.path[0] 是 scripts/，需显式补 backend 根目录。
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

import typer

from instrument_migration import (
    MigrationResolutionError,
    load_overrides,
    migrate_backtest_config,
    migrate_backtest_result,
    migrate_backtest_task_file,
)
from utils.logger import LogType, get_logger
from utils.paths import get_persistent_dir

app = typer.Typer(add_completion=False, help="迁移历史统一标的字段；默认 dry-run")
logger = get_logger(__name__, LogType.APPLICATION)


def _write_atomic(path: Path, data: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    temporary.replace(path)


@app.command()
def main(
    apply: Annotated[bool, typer.Option("--apply", help="实际写入；默认只扫描")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只报告，不写文件")] = False,
    default_venue: Annotated[str | None, typer.Option(help="对确实属于该交易所的旧记录显式补 venue")] = None,
    override_file: Annotated[Path | None, typer.Option(help="逐项映射 JSON：{旧值: instrument_id}")] = None,
    data_dir: Annotated[Path | None, typer.Option(help="覆盖 QuantCell 持久化 data 目录")] = None,
) -> None:
    """扫描并迁移历史任务和结果；任何无法映射的记录都会阻止全部写入。"""
    # 兼容显式 --apply：只有同时明确传 --dry-run 才保持只读。
    write = apply and not dry_run
    root = data_dir or get_persistent_dir("data", Path(__file__).resolve().parent.parent / "data")
    tasks_dir = root / "backtest_tasks"
    results_dir = root / "backtest_results"
    overrides = load_overrides(str(override_file) if override_file else None)
    scanned = changed = 0
    unresolved: list[str] = []
    pending_files: list[tuple[Path, dict]] = []

    for task_path in sorted(tasks_dir.glob("task_*.json")):
        scanned += 1
        location = str(task_path)
        try:
            task = json.loads(task_path.read_text(encoding="utf-8"))
            migrated, instrument_ids = migrate_backtest_task_file(
                task, location=location, default_venue=default_venue, overrides=overrides
            )
            if migrated != task:
                changed += 1
                pending_files.append((task_path, migrated))
            result_path = results_dir / f"result_{task.get('id')}.json"
            if result_path.exists() and instrument_ids:
                result = json.loads(result_path.read_text(encoding="utf-8"))
                result_migrated = migrate_backtest_result(
                    result, instrument_ids=instrument_ids, location=str(result_path)
                )
                if result_migrated != result:
                    changed += 1
                    pending_files.append((result_path, result_migrated))
        except (MigrationResolutionError, ValueError, json.JSONDecodeError) as exc:
            unresolved.append(str(exc))

    # backtest_tasks.backtest_config 与文件任务分开迁移；任一行无法解析都会使
    # apply 在 commit 前回滚，避免只迁移一部分任务造成新旧契约混杂。
    db_changed = 0
    try:
        from sqlalchemy import text

        from utils.db_session import get_db_session

        with get_db_session() as db:
            rows = db.execute(text("SELECT id, backtest_config FROM backtest_tasks")).mappings().all()
            pending: list[tuple[str, str]] = []
            for row in rows:
                scanned += 1
                location = f"backtest_tasks[{row['id']}].backtest_config"
                try:
                    config = json.loads(row["backtest_config"])
                    migrated = migrate_backtest_config(
                        config,
                        location=location,
                        default_venue=default_venue,
                        overrides=overrides,
                    )
                    if migrated != config:
                        db_changed += 1
                        pending.append((json.dumps(migrated, ensure_ascii=False, default=str), str(row["id"])))
                except (MigrationResolutionError, ValueError, json.JSONDecodeError) as exc:
                    unresolved.append(str(exc))
            if unresolved:
                db.rollback()
            elif write and pending:
                for config_json, task_id in pending:
                    db.execute(
                        text("UPDATE backtest_tasks SET backtest_config=:config WHERE id=:id"),
                        {"config": config_json, "id": task_id},
                    )
                db.commit()
            else:
                db.rollback()
    except Exception as exc:
        # 精简环境没有该表时可只迁移文件；真实查询/转换异常必须阻止文件写入。
        if "no such table: backtest_tasks" in str(exc).lower():
            logger.warning("回测数据库无 backtest_tasks 表，跳过数据库 JSON")
        else:
            unresolved.append(f"backtest_tasks 数据库扫描失败: {exc}")

    # 全部记录解析成功后才落盘；任一 unresolved 时文件和 DB 都保持原状。
    if write and not unresolved:
        for path, data in pending_files:
            _write_atomic(path, data)

    changed += db_changed
    typer.echo(
        json.dumps(
            {
                "mode": "apply" if write else "dry-run",
                "tasks_scanned": scanned,
                "files_changed_or_would_change": changed,
                "unresolved_count": len(unresolved),
                "unresolved": unresolved[:100],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if unresolved:
        raise typer.Exit(code=2)


if __name__ == "__main__":
    app()
