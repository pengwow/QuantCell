"""因子取数的标的身份：instrument_id 与历史 raw 入口的边界。

覆盖三件事：完整 ID 按 Venue/类别取盘；raw 入口保持旧行为；Parquet 落盘
读取能按 Venue 唯一定位、缺 Venue 多命中时报歧义。
"""

from __future__ import annotations

import pandas as pd
import pytest

from factor.engine import FactorExpressionError, _kline_target, load_raw_ohlcv
from quality.parquet_provider import ParquetDataProvider
from utils.parquet_layout import AmbiguousKlineFile, crypto_kline_path


def _bars(n: int = 5) -> pd.DataFrame:
    ts = pd.date_range("2026-01-01", periods=n, freq="h")
    return pd.DataFrame({"timestamp": ts, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10.0})


class _RecordingProvider:
    """记录每次取数的 (raw, candle_type, venue)，并回放固定 K 线。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None]] = []

    def get_kline_data(self, symbol, interval, candle_type, start, end, columns=None, venue=None):
        self.calls.append((symbol, candle_type, venue))
        return _bars()


class TestKlineTarget:
    def test_full_id_keeps_venue_and_class(self):
        assert _kline_target("BTCUSDT-PERP.OKX", "spot") == (
            "BTCUSDT-PERP.OKX",
            "BTCUSDT",
            "future",
            "OKX",
        )

    def test_legacy_raw_keeps_request_candle_type(self):
        assert _kline_target("ETHUSDT", "future") == ("ETHUSDT", "ETHUSDT", "future", None)

    def test_blank_rejected(self):
        with pytest.raises(FactorExpressionError):
            _kline_target("  ", "spot")

    def test_non_crypto_id_rejected(self):
        with pytest.raises(FactorExpressionError, match="只支持加密"):
            _kline_target("600000.XSHG", "spot")

    def test_unknown_venue_rejected(self):
        with pytest.raises(FactorExpressionError, match="无法解析"):
            _kline_target("BTCUSDT.NOPE", "spot")


class TestLoadRawOhlcv:
    def test_panel_key_is_instrument_id_and_venue_passed_through(self):
        provider = _RecordingProvider()
        raw_map = load_raw_ohlcv(["BTCUSDT-PERP.OKX"], "1h", "spot", None, None, provider=provider)
        assert set(raw_map) == {"BTCUSDT-PERP.OKX"}
        # ID 自己的 spot/future 优先于请求里的 candle_type，并显式带上 venue
        assert provider.calls == [("BTCUSDT", "future", "OKX")]

    def test_legacy_raw_call_unchanged(self):
        provider = _RecordingProvider()
        raw_map = load_raw_ohlcv(["ETHUSDT"], "1h", "spot", None, None, provider=provider)
        assert set(raw_map) == {"ETHUSDT"}
        assert provider.calls == [("ETHUSDT", "spot", None)]

    def test_mixed_request_keeps_both_keys(self):
        provider = _RecordingProvider()
        raw_map = load_raw_ohlcv(["BTCUSDT.BINANCE", "ETHUSDT"], "1h", "spot", None, None, provider=provider)
        assert set(raw_map) == {"BTCUSDT.BINANCE", "ETHUSDT"}
        assert provider.calls == [("BTCUSDT", "spot", "BINANCE"), ("ETHUSDT", "spot", None)]


class TestParquetVenueLookup:
    def _write(self, root, venue: str, raw: str, close: float) -> None:
        path = crypto_kline_path(root, venue, "spot", "1h", raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        bars = _bars()
        bars["close"] = close
        bars.to_parquet(path, index=False)

    def test_venue_selects_its_own_file(self, tmp_path):
        self._write(tmp_path, "BINANCE", "BTCUSDT", 100.0)
        self._write(tmp_path, "OKX", "BTCUSDT", 200.0)
        provider = ParquetDataProvider(base_dir=tmp_path)

        assert provider.get_kline_data("BTCUSDT", "1h", "spot", venue="OKX")["close"].iloc[0] == 200.0
        assert provider.get_kline_data("BTCUSDT", "1h", "spot", venue="BINANCE")["close"].iloc[0] == 100.0

    def test_missing_venue_is_ambiguous(self, tmp_path):
        self._write(tmp_path, "BINANCE", "BTCUSDT", 100.0)
        self._write(tmp_path, "OKX", "BTCUSDT", 200.0)
        provider = ParquetDataProvider(base_dir=tmp_path)
        with pytest.raises(AmbiguousKlineFile):
            provider.get_kline_data("BTCUSDT", "1h", "spot")

    def test_legacy_layout_still_readable(self, tmp_path):
        legacy = tmp_path / "crypto" / "spot" / "klines" / "1h"
        legacy.mkdir(parents=True)
        bars = _bars()
        bars["close"] = 42.0
        bars.to_parquet(legacy / "OLDUSDT.parquet", index=False)
        provider = ParquetDataProvider(base_dir=tmp_path)
        assert provider.get_kline_data("OLDUSDT", "1h", "spot")["close"].iloc[0] == 42.0
