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


# ---------------- 期货合约导入（futures_instruments） ----------------

FUTURES_HEADER = ["symbol", "venue", "name", "underlying", "multiplier", "tick_size", "expiry", "status"]


def _futures_row(**overrides):
    row = {
        "symbol": "rb2605",
        "venue": "SHFE",
        "name": "螺纹钢2605",
        "underlying": "rb",
        "multiplier": "10",
        "tick_size": "1",
        "expiry": "2026-05-15",
        "status": "active",
    }
    row.update(overrides)
    return row


def test_parse_futures_rows_keeps_contract_case():
    from collector.scripts.import_instruments import parse_futures_rows

    rows = parse_futures_rows([_futures_row(), _futures_row(symbol="IF2603", venue="CFFEX", underlying="IF", multiplier="300", tick_size="0.2")])
    assert [row["symbol"] for row in rows] == ["rb2605", "IF2603"]
    assert rows[0]["instrument_id"] == "RB2605.SHFE"
    assert rows[1]["instrument_id"] == "IF2603.CFFEX"
    assert str(rows[1]["multiplier"]) == "300"


def test_parse_futures_rejects_unknown_venue_and_bad_expiry():
    import pytest as _pytest

    from collector.scripts.import_instruments import parse_futures_rows

    with _pytest.raises(ValueError, match="venue"):
        parse_futures_rows([_futures_row(venue="XSHG")])
    with _pytest.raises(ValueError, match="expiry"):
        parse_futures_rows([_futures_row(expiry="2026/05/15")])
    with _pytest.raises(ValueError, match="multiplier"):
        parse_futures_rows([_futures_row(multiplier="十")])


def test_upsert_futures_is_idempotent():
    from collector.db.models import FuturesInstrument
    from collector.scripts.import_instruments import parse_futures_rows, upsert_futures

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[FuturesInstrument.__table__])
    db = sessionmaker(bind=engine)()

    rows = parse_futures_rows([_futures_row()])
    assert upsert_futures(db, rows) == (1, 0)
    assert upsert_futures(db, parse_futures_rows([_futures_row(name="螺纹钢2605改")])) == (0, 1)
    assert db.query(FuturesInstrument).count() == 1
    item = db.get(FuturesInstrument, "RB2605.SHFE")
    assert item.raw_symbol == "rb2605"
    assert item.name == "螺纹钢2605改"
    assert item.underlying == "rb"
