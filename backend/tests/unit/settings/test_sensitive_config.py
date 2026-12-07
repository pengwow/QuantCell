"""敏感配置标记与脱敏（2026-12 上线前安全梳理）单元测试。

背景：系统设置页的交易所 API 密钥、AI 模型密钥、SMTP/群机器人 webhook 凭证等
长期以 is_sensitive=0 落库，GET /config 与导出会明文带出。修复策略是
"出口兜底掩码 + 写入自动纠偏 + 敏感空值保护"，本测试锁定三条防线。

覆盖：
- is_sensitive_key 模式判定（字段名 / 整组 / 环境变量型 key）
- SystemConfig.set：自动标记、只升不降、敏感空值保护、清场逃生门
- set_flattened：逐字段自动标记与空值保护
- 出口脱敏：GET /config 分组、单条详情、交易所列表、环境变量列表
- 通知渠道：GET 掩码 + 保存空字段回填旧值（"空=不修改"）
- 日志不落敏感明文

策略：直接调用路由函数（无需走 HTTP 层），存储走 conftest 的 DB_FILE 临时副本库。
"""

import json
from types import SimpleNamespace

import pytest

from settings import routes
from settings.models import (
    SystemConfigBusiness as SystemConfig,
)
from settings.models import (
    is_sensitive_key,
    mask_config_value,
)
from settings.schemas import ConfigUpdateRequest


@pytest.fixture(autouse=True)
def _not_guest(monkeypatch):
    """路由层访客判定统一视为已登录，鉴权矩阵由 integration/api/test_auth.py 覆盖"""
    monkeypatch.setattr(routes, "is_guest_user", lambda request: False)


@pytest.fixture(autouse=True)
def _no_notification_reload(monkeypatch):
    """保存通知渠道会 reload 通知服务缓存，单测中置空避免拉起真实通知栈"""
    monkeypatch.setattr(
        "common.notifications.service.notification_service.reload_config",
        lambda: None,
        raising=False,
    )


def _fake_request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(configs={})))


# ---------------------------------------------------------------------------
# is_sensitive_key 模式判定
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key,name",
    [
        ("exchange.binance.api_key", "exchange"),
        ("exchange.binance.api_secret", "exchange"),
        ("exchange.binance.live_api_key", "exchange"),
        ("exchange.binance.testnet_api_secret", "exchange"),
        ("exchange.binance.proxy_password", "exchange"),
        ("exchange.okx.passphrase", "exchange"),
        ("ai_model.openrouter.api_key", "ai_model"),
        ("agent.tools.web_search.api_key", None),
        ("app.secret_key", "app"),
        ("notification_channel", "notification_channel"),  # 整组JSON含凭证
        ("feishu.config", "notification"),  # 通知渠道旧格式
        ("MY_DB_PASSWORD", "env"),  # 环境变量型 key（无点分）
        ("FOO_API_KEY", None),
        ("binance.account_token", None),
    ],
)
def test_is_sensitive_key_hits(key, name):
    assert is_sensitive_key(key, name) is True


@pytest.mark.parametrize(
    "key,name",
    [
        ("exchange.binance.trading_mode", "exchange"),
        ("exchange.binance.commission_rate", "exchange"),
        ("app.default_exchange", "app"),
        ("ai_model.openrouter.models", "ai_model"),
        ("worker.max_concurrency", None),
        ("notification.feishu.enabled", "notification"),  # 渠道开关非敏感
        ("general.theme", "general"),
    ],
)
def test_is_sensitive_key_misses(key, name):
    assert is_sensitive_key(key, name) is False


def test_mask_config_value():
    # 显式标记或 key 模式命中任一即掩码
    assert mask_config_value("app.token", "abc") == ""
    assert mask_config_value("app.theme", "abc", is_sensitive=True) == ""
    assert mask_config_value("app.theme", "light") == "light"


# ---------------------------------------------------------------------------
# SystemConfig.set：自动标记 + 空值保护 + 逃生门
# ---------------------------------------------------------------------------


def test_set_auto_marks_sensitive():
    SystemConfig.set("exchange.binance.api_key", "real-key", name="exchange")
    detail = SystemConfig.get_with_details("exchange.binance.api_key")
    assert detail["value"] == "real-key"  # 库中保真值，供后端内部消费
    assert detail["is_sensitive"] is True  # 标记自动补齐


def test_set_does_not_downgrade_sensitive_flag():
    SystemConfig.set("exchange.binance.api_key", "real-key", name="exchange", is_sensitive=True)
    # 调用方漏传 is_sensitive 也不会把标记降回 0
    SystemConfig.set("exchange.binance.api_key", "real-key2", name="exchange")
    assert SystemConfig.get_with_details("exchange.binance.api_key")["is_sensitive"] is True


def test_set_keeps_old_value_on_empty_secret():
    SystemConfig.set("exchange.binance.api_key", "real-key", name="exchange")
    # 掩码回显后前端存回空串：空=不修改，防止把真实凭证抹掉
    SystemConfig.set("exchange.binance.api_key", "", name="exchange")
    assert SystemConfig.get("exchange.binance.api_key") == "real-key"


def test_set_clear_secret_with_escape_hatch():
    SystemConfig.set("exchange.binance.api_key", "real-key", name="exchange")
    # 删除/清场场景显式绕过空值保护
    SystemConfig.set("exchange.binance.api_key", "", name="exchange", keep_empty_sensitive=False)
    assert SystemConfig.get("exchange.binance.api_key") == ""


def test_set_non_sensitive_empty_overwrites():
    SystemConfig.set("app.default_exchange", "binance", name="app")
    SystemConfig.set("app.default_exchange", "", name="app")
    assert SystemConfig.get("app.default_exchange") == ""


def test_set_log_does_not_leak_secret():
    # loguru 单例：挂临时 sink 收集记录，验证敏感值不落明文日志
    from loguru import logger as _loguru_logger

    records: list[str] = []
    handler_id = _loguru_logger.add(lambda m: records.append(str(m)), level="INFO")
    try:
        SystemConfig.set("exchange.binance.api_key", "log-secret-value", name="exchange")
    finally:
        _loguru_logger.remove(handler_id)
    joined = "".join(records)
    assert "log-secret-value" not in joined
    assert "exchange.binance.api_key" in joined  # key 本身可记录，便于排查


# ---------------------------------------------------------------------------
# set_flattened：逐字段标记与空值保护
# ---------------------------------------------------------------------------


def test_set_flattened_marks_per_field():
    ok = SystemConfig.set_flattened(
        "exchange.okx",
        {"api_key": "okx-k", "api_secret": "okx-s", "trading_mode": "spot"},
        name="exchange",
    )
    assert ok is True
    db_rows = {
        k: SystemConfig.get_with_details(k)
        for k in ("exchange.okx.api_key", "exchange.okx.api_secret", "exchange.okx.trading_mode")
    }
    assert db_rows["exchange.okx.api_key"]["is_sensitive"] is True
    assert db_rows["exchange.okx.api_secret"]["is_sensitive"] is True
    assert db_rows["exchange.okx.trading_mode"]["is_sensitive"] is False


def test_set_flattened_keeps_old_secret_on_empty():
    SystemConfig.set_flattened("exchange.okx", {"api_key": "origin-key"}, name="exchange")
    SystemConfig.set_flattened("exchange.okx", {"api_key": ""}, name="exchange")
    assert SystemConfig.get("exchange.okx.api_key") == "origin-key"


# ---------------------------------------------------------------------------
# 读取出口脱敏
# ---------------------------------------------------------------------------


def test_get_all_configs_masks_secret():
    SystemConfig.set("exchange.binance.api_key", "raw-secret", name="exchange")
    SystemConfig.set("exchange.binance.trading_mode", "spot", name="exchange")

    data = routes.get_all_configs(_fake_request()).data
    assert data["exchange"]["exchange.binance.api_key"] == ""
    assert data["exchange"]["exchange.binance.trading_mode"] == "spot"


def test_get_config_single_masks_secret():
    SystemConfig.set("ai_model.openrouter.api_key", "ai-secret", name="ai_model")
    result = routes.get_config(key="ai_model.openrouter.api_key")
    assert result.data["value"] == ""
    assert result.data["is_sensitive"] is True


def test_get_exchange_configs_masks_credentials():
    SystemConfig.set_flattened(
        "exchange.binance",
        {"api_key": "bin-k", "api_secret": "bin-s", "proxy_password": "proxy-pw", "trading_mode": "spot"},
        name="exchange",
    )
    data = routes.get_exchange_configs(current_user={}).data
    item = next(i for i in data["items"] if i["id"] == "binance")
    assert item["api_key"] == ""
    assert item["api_secret"] == ""
    assert item["proxy_password"] == ""
    assert item["trading_mode"] == "spot"  # 非敏感字段正常返回


def test_get_env_variables_masks_by_pattern():
    # 未显式标记 is_sensitive，仅靠变量名模式也应被识别
    SystemConfig.set("QUANTCELL_DB_PASSWORD", "env-secret", name="env")
    data = routes.get_env_variables(current_user={}).data
    item = next(i for i in data["items"] if i["key"] == "QUANTCELL_DB_PASSWORD")
    assert item["value"] == ""
    assert item["is_sensitive"] is True


# ---------------------------------------------------------------------------
# 通知渠道：GET 掩码 + 保存字段级回填
# ---------------------------------------------------------------------------


def _channel_banner(channels: list, channel_id: str) -> dict:
    return next(c for c in channels if c["id"] == channel_id)


def test_notification_save_and_read_blackbox():
    # 首次保存带真实凭证
    payload = [
        {"id": "email", "enabled": True, "config": {"password": "smtp-pw", "username": "a@b.c"}},
        {"id": "feishu", "enabled": True, "config": {"webhookUrl": "https://open.feishu.cn/hook/tk-abc"}},
    ]
    r = routes.save_notification_channels(_fake_request(), payload, current_user={})
    assert r.code == 0

    row = SystemConfig.get_with_details("email")
    assert row["is_sensitive"] is True  # 整组自动标记
    assert json.loads(row["value"])["config"]["password"] == "smtp-pw"  # 库中保真值

    # GET 出口掩码
    channels = routes.get_notification_channels().data["channels"]
    assert _channel_banner(channels, "email")["config"]["password"] == ""
    assert _channel_banner(channels, "feishu")["config"]["webhookUrl"] == ""
    # 非敏感字段正常回显
    assert _channel_banner(channels, "email")["config"]["username"] == "a@b.c"

    # 掩码回显后前端原样保存：空字段用库中旧值回填，不抹凭证
    resave = [
        {"id": "email", "enabled": True, "config": {"password": "", "username": "c@d.e"}},
        {"id": "feishu", "enabled": True, "config": {"webhookUrl": ""}},
    ]
    routes.save_notification_channels(_fake_request(), resave, current_user={})
    assert json.loads(SystemConfig.get("email"))["config"]["password"] == "smtp-pw"
    assert json.loads(SystemConfig.get("email"))["config"]["username"] == "c@d.e"
    assert json.loads(SystemConfig.get("feishu"))["config"]["webhookUrl"] == "https://open.feishu.cn/hook/tk-abc"


def test_notification_new_channel_no_stale_fill():
    # 新渠道无旧值：空字段就保持空，不引入幻觉凭证
    routes.save_notification_channels(
        _fake_request(),
        [{"id": "wecom", "enabled": False, "config": {"webhookUrl": ""}}],
        current_user={},
    )
    assert json.loads(SystemConfig.get("wecom"))["config"]["webhookUrl"] == ""
