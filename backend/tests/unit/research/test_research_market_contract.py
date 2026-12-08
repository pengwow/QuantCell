"""research 市场身份校验：有 instrument_ids 时必须走共享能力矩阵。"""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from research.routes import _validate_research_market
from research.schemas import ResearchCreateReq


def _req(**overrides):
    payload = {
        "scenario": "factor",
        "symbols": ["BTCUSDT"],
        "instrument_ids": ["BTCUSDT.BINANCE"],
        "candle_type": "spot",
        "start": "2025-01-01",
        "end": "2025-06-01",
    }
    payload.update(overrides)
    return ResearchCreateReq(**payload)


def test_research_accepts_crypto_venue():
    _validate_research_market(_req())


def test_research_accepts_legacy_request_without_instrument_ids():
    _validate_research_market(_req(instrument_ids=None))


def test_research_rejects_stock_market():
    with pytest.raises(HTTPException) as exc:
        _validate_research_market(_req(symbols=["600519"], instrument_ids=["600519.XSHG"]))
    assert exc.value.status_code == 400
    assert "仅支持加密" in str(exc.value.detail)


def test_research_rejects_multiple_venues():
    with pytest.raises(HTTPException) as exc:
        _validate_research_market(
            _req(
                symbols=["BTCUSDT", "ETHUSDT"],
                instrument_ids=["BTCUSDT.BINANCE", "ETHUSDT.OKX"],
            )
        )
    assert exc.value.status_code == 400
    assert "一个 Venue" in str(exc.value.detail)


def test_research_schema_rejects_candle_type_mismatch():
    with pytest.raises(ValidationError, match="永续"):
        _req(symbols=["BTCUSDT"], instrument_ids=["BTCUSDT-PERP.BINANCE"], candle_type="spot")
