"""股票标的目录 CSV 导入单测。"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Worker.relationship("Strategy") 是字符串引用，两个 mapper 模块都注册后才能 configure
import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import StockInstrument
from collector.scripts.import_instruments import main, parse_rows, upsert

HEADER = ["symbol", "venue", "name", "board", "listed_at", "status"]


def _write_csv(tmp_path: Path, rows: list[list[str]]) -> Path:
    path = tmp_path / "stocks.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        writer.writerows(rows)
    return path


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[StockInstrument.__table__])
    return sessionmaker(bind=engine)()


def test_parse_rows_valid():
    rows = parse_rows(
        [
            {"symbol": "600519", "venue": "xshg", "name": "贵州茅台", "board": "主板", "listed_at": "2001-08-27", "status": ""},
            {"symbol": "300750", "venue": "XSHE", "name": "宁德时代", "board": "创业板", "listed_at": "", "status": "active"},
        ]
    )
    assert rows[0]["instrument_id"] == "600519.XSHG"
    assert rows[0]["venue"] == "XSHG"
    assert rows[0]["status"] == "active"
    assert rows[1]["listed_at"] is None


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ({"symbol": "60051", "venue": "XSHG", "name": "x"}, "symbol"),
        ({"symbol": "600519", "venue": "NYSE", "name": "x"}, "venue"),
        ({"symbol": "600519", "venue": "XSHG", "name": ""}, "name"),
        ({"symbol": "600519", "venue": "XSHG", "name": "x", "board": "BSE"}, "board"),
        ({"symbol": "600519", "venue": "XSHG", "name": "x", "status": "weird"}, "status"),
        ({"symbol": "600519", "venue": "XSHG", "name": "x", "listed_at": "2001/08/27"}, "listed_at"),
    ],
)
def test_parse_rows_rejects_invalid(raw, match):
    with pytest.raises(ValueError, match=match):
        parse_rows([raw])


def test_parse_rows_rejects_duplicate_key():
    row = {"symbol": "600519", "venue": "XSHG", "name": "贵州茅台"}
    with pytest.raises(ValueError, match="重复"):
        parse_rows([row, row])


def test_upsert_is_idempotent():
    db = _session()
    rows = parse_rows(
        [{"symbol": "600519", "venue": "XSHG", "name": "贵州茅台", "board": "主板", "listed_at": "2001-08-27", "status": "active"}]
    )
    assert upsert(db, rows) == (1, 0)
    assert upsert(db, rows) == (0, 1)
    assert db.query(StockInstrument).count() == 1
    item = db.get(StockInstrument, "600519.XSHG")
    assert item.board == "主板"
    assert item.lot_size == 100
    assert item.currency == "CNY"


def test_dry_run_does_not_touch_db(tmp_path, monkeypatch):
    path = _write_csv(tmp_path, [["600519", "XSHG", "贵州茅台", "主板", "2001-08-27", "active"]])

    def _boom(*args, **kwargs):
        raise AssertionError("dry-run 不应初始化数据库")

    monkeypatch.setattr("collector.db.database.init_database_config", _boom)
    assert main(["--asset-class", "stock", "--csv", str(path), "--dry-run"]) == 0


def test_invalid_file_returns_nonzero(tmp_path):
    path = _write_csv(tmp_path, [["600519", "NYSE", "贵州茅台", "主板", "", "active"]])
    assert main(["--asset-class", "stock", "--csv", str(path), "--dry-run"]) == 1
