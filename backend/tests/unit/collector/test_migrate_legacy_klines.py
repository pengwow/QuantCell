"""遗留 K 线迁移脚本的合并口径：DB 只补缺口，不覆盖已有 parquet。"""

from decimal import Decimal
from types import SimpleNamespace

import pandas as pd

from collector.scripts import migrate_legacy_klines_and_drop as migrate


def _row(symbol: str, timestamp: int, close: Decimal) -> SimpleNamespace:
    return SimpleNamespace(
        symbol=symbol,
        interval="1h",
        timestamp=timestamp,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=Decimal(1),
    )


def test_frame_normalizes_symbol_and_mixed_timestamp_units():
    ns = 1_764_000_000_000_000_000
    us = ns // 1000
    frame = migrate._crypto_frame([_row("BTC/USDT", us, Decimal("1")), _row("BTCUSDT", ns, Decimal("2"))])

    assert frame["symbol"].tolist() == ["BTCUSDT", "BTCUSDT"]
    assert frame["timestamp"].tolist() == [ns, ns]


def test_merge_only_fills_missing_and_keeps_existing_parquet(tmp_path, monkeypatch):
    monkeypatch.setattr(migrate, "get_source_data_dir", lambda: tmp_path)
    path = tmp_path / "crypto" / "spot" / "klines" / "1h" / "BTCUSDT.parquet"
    path.parent.mkdir(parents=True)
    ns = 1_764_000_000_000_000_000
    us = ns // 1000
    pd.DataFrame({"timestamp": [us], "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]}).to_parquet(
        path, index=False
    )

    frame = migrate._crypto_frame(
        [
            _row("BTCUSDT", ns, Decimal("999")),  # 与 parquet 重复：保留 parquet 旧值
            _row("BTCUSDT", ns + 3_600_000_000_000, Decimal("2")),  # 缺口：追加
        ]
    )
    files, added = migrate._merge_crypto(frame, "spot")

    assert (files, added) == (1, 1)
    merged = pd.read_parquet(path)
    assert merged["timestamp"].tolist() == [us, us + 3_600_000_000]
    assert merged["close"].tolist() == [1.0, 2.0]
    assert migrate._verify_crypto([_row("BTCUSDT", ns, Decimal("1")), _row("BTCUSDT", ns + 3_600_000_000_000, Decimal("2"))], "spot") == 0
