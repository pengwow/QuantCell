"""_resolve_exchange_proxy 守护测试（2026-11-29 testnet 驱动接代理）。

场景：币安 WS 域名直连被网络阻断，交易所设置里配了代理后，
testnet LiveDriver 的 ExchangeConfig 必须带上 proxy，否则握手 15s 超时。
"""

import settings.models
from worker.strategy_manager import _resolve_exchange_proxy


class _FakeBiz:
    """替身：模拟 SystemConfigBusiness.get_all 返回系统配置表"""

    data: dict[str, str] = {}

    @classmethod
    def get_all(cls) -> dict[str, str]:
        return cls.data


def _patch(monkeypatch, data: dict[str, str]) -> None:
    _FakeBiz.data = data
    monkeypatch.setattr(settings.models, "SystemConfigBusiness", _FakeBiz)


def test_disabled_returns_none(monkeypatch):
    _patch(monkeypatch, {"exchange.binance.proxy_url": "http://127.0.0.1:7890"})
    assert _resolve_exchange_proxy("binance") is None


def test_enabled_no_auth_returns_url(monkeypatch):
    _patch(
        monkeypatch,
        {"exchange.binance.proxy_enabled": "1", "exchange.binance.proxy_url": "http://127.0.0.1:7890"},
    )
    assert _resolve_exchange_proxy("binance") == "http://127.0.0.1:7890"


def test_enabled_with_credentials_joins_url(monkeypatch):
    _patch(
        monkeypatch,
        {
            "exchange.binance.proxy_enabled": "true",
            "exchange.binance.proxy_url": "http://127.0.0.1:7890",
            "exchange.binance.proxy_username": "user",
            "exchange.binance.proxy_password": "p@ss word",
        },
    )
    # 密码按 RFC 3986 转义
    assert _resolve_exchange_proxy("binance") == "http://user:p%40ss%20word@127.0.0.1:7890"


def test_url_already_has_auth_untouched(monkeypatch):
    _patch(
        monkeypatch,
        {
            "exchange.binance.proxy_enabled": "1",
            "exchange.binance.proxy_url": "http://u:p@127.0.0.1:7890",
            "exchange.binance.proxy_username": "user2",
        },
    )
    assert _resolve_exchange_proxy("binance") == "http://u:p@127.0.0.1:7890"


def test_global_fallback_when_exchange_scoped_absent(monkeypatch):
    _patch(monkeypatch, {"proxy_enabled": "1", "proxy_url": "http://10.0.0.1:1080"})
    assert _resolve_exchange_proxy("binance") == "http://10.0.0.1:1080"


def test_config_read_failure_returns_none(monkeypatch):
    class _Broken:
        @classmethod
        def get_all(cls):
            raise RuntimeError("no db")

    monkeypatch.setattr(settings.models, "SystemConfigBusiness", _Broken)
    assert _resolve_exchange_proxy("binance") is None
