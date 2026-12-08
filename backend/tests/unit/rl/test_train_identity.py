"""RL 训练/部署的标的身份：instrument_id 是唯一标识，symbol/candle_type 是派生字段。

覆盖三件事：配置层派生与冲突拒绝；请求层只收完整 ID（旧字段 422）；部署 spec
优先用模型 meta 里记录的训练身份，旧模型（meta 无该键）保持留空。
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest

from services.rl_service import KERNEL_SPEC_VERSION, RLTrainConfig


class TestTrainConfigIdentity:
    def test_perp_id_derives_future(self):
        cfg = RLTrainConfig(instrument_id="BTCUSDT-PERP.OKX")
        assert cfg.instrument_id == "BTCUSDT-PERP.OKX"
        assert cfg.symbol == "BTCUSDT"
        assert cfg.candle_type == "future"

    def test_spot_id_derives_spot(self):
        cfg = RLTrainConfig(instrument_id="btcusdt.binance")
        # 小写输入被规范化，raw 与市场口径同步派生
        assert cfg.instrument_id == "BTCUSDT.BINANCE"
        assert cfg.symbol == "BTCUSDT"
        assert cfg.candle_type == "spot"

    def test_symbol_conflict_rejected(self):
        with pytest.raises(ValueError, match="不是同一标的"):
            RLTrainConfig(instrument_id="BTCUSDT.BINANCE", symbol="ETHUSDT")

    def test_candle_type_conflict_rejected(self):
        with pytest.raises(ValueError, match="合约类别不一致"):
            RLTrainConfig(instrument_id="BTCUSDT-PERP.BINANCE", candle_type="spot")

    def test_non_crypto_id_rejected(self):
        with pytest.raises(ValueError, match="只支持加密"):
            RLTrainConfig(instrument_id="600000.XSHG")

    def test_malformed_id_rejected(self):
        with pytest.raises(ValueError):
            RLTrainConfig(instrument_id="BTCUSDT")

    def test_legacy_raw_config_unchanged(self):
        # CLI / lifecycle 历史入口只传 raw：不做任何改写
        cfg = RLTrainConfig(symbol="BTCUSDT", candle_type="future")
        assert cfg.instrument_id == ""
        assert cfg.symbol == "BTCUSDT"
        assert cfg.candle_type == "future"


class _FakeQuery:
    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return None


class _FakeDB:
    def query(self, *args, **kwargs):
        return _FakeQuery()

    def add(self, row):
        row.id = 7

    def commit(self):
        pass

    def refresh(self, row):
        row.id = 7


def _write_model(tmp_path, meta_extra: dict) -> str:
    model_path = tmp_path / "m1_ppo_1.zip"
    model_path.write_bytes(b"fake-zip")
    meta = {"model_id": "m1_ppo_1", "spec_version": KERNEL_SPEC_VERSION, **meta_extra}
    (tmp_path / "m1_ppo_1.zip.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return str(model_path)


@pytest.fixture
def fake_db(monkeypatch):
    @contextmanager
    def _session():
        yield _FakeDB()

    monkeypatch.setattr("utils.db_session.get_db_session", _session)
    return _session


class TestDeploySpecIdentity:
    def test_uses_training_instrument_from_meta(self, tmp_path, fake_db):
        from services.rl_service import RLService

        model_path = _write_model(tmp_path, {"instrument_id": "BTCUSDT-PERP.OKX", "symbol": "BTCUSDT"})
        spec = RLService().build_deploy_spec(model_path)
        assert spec["worker"]["trading_config"]["instruments_config"]["instrument_ids"] == ["BTCUSDT-PERP.OKX"]

    def test_legacy_meta_without_instrument_leaves_empty(self, tmp_path, fake_db):
        from services.rl_service import RLService

        model_path = _write_model(tmp_path, {})
        spec = RLService().build_deploy_spec(model_path)
        # 旧模型 meta 没有训练身份：留空由前端补，绝不猜 BINANCE
        assert spec["worker"]["trading_config"]["instruments_config"]["instrument_ids"] == []

    def test_explicit_argument_overrides_meta(self, tmp_path, fake_db):
        from services.rl_service import RLService

        model_path = _write_model(tmp_path, {"instrument_id": "BTCUSDT-PERP.OKX"})
        spec = RLService().build_deploy_spec(model_path, instrument_id="BTCUSDT.BINANCE")
        assert spec["worker"]["trading_config"]["instruments_config"]["instrument_ids"] == ["BTCUSDT.BINANCE"]
