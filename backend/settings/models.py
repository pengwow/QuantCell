import json
from typing import TYPE_CHECKING, Any

from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

from collector.db.database import SessionLocal, init_database_config
from collector.db.models import SystemConfig

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


# ============ 敏感配置识别 ============
# 背景（2026-12 安全梳理）：系统设置里的交易所 API 密钥、AI 模型密钥、SMTP/群机器人
# webhook 凭证等长期以 is_sensitive=0 落库，GET /config 全量接口会明文返回，
# 导出 config.toml 也会明文带出，上线后是泄露面。
# 修复策略"出口兜底 + 写入纠偏"，不依赖调用方记得传 is_sensitive：
#   1) 读取/导出出口用 is_sensitive_key(key, name) 双条件兜底掩码（存量行标记缺失也遮住）；
#   2) set / set_flattened 写库时自动把命中模式的行标为 is_sensitive=1（只升不降）。
SENSITIVE_FIELD_NAMES = frozenset(
    {
        "api_key",
        "api_secret",
        "secret",
        "secret_key",
        "password",
        "passphrase",
        "private_key",
        "proxy_password",
        "token",
        "access_token",
        "refresh_token",
        "webhook_url",
    }
)

# 整组即敏感：notification_channel 行的 value 是整个渠道 JSON（含 SMTP 密码/群机器人
# webhook token），无法按字段拆分，按组整体视为敏感。
SENSITIVE_WHOLE_GROUPS = frozenset({"notification_channel"})


def is_sensitive_key(key: str, name: str | None = None) -> bool:
    """按 key 命名模式判定配置项是否为敏感凭证。

    与显式传入的 is_sensitive 取 OR 使用；误伤方向只会"过严"（多掩码、多标记），
    不会漏判。notification 渠道旧格式的 key 形如 {id}.config，同理整体敏感。
    """
    if name in SENSITIVE_WHOLE_GROUPS:
        return True
    if name == "notification" and key.endswith(".config"):
        return True
    last_segment = key.rsplit(".", 1)[-1].lower()
    if last_segment in SENSITIVE_FIELD_NAMES:
        return True
    # 带中缀的字段名：live_api_key / testnet_api_secret / smtp_password 等
    if last_segment.endswith(("_api_key", "_api_secret", "_password", "_secret", "_token", "_passphrase")):
        return True
    # 环境变量型 key（无点分，如 MY_DB_PASSWORD）：整名包含关键词即视为敏感
    if "." not in key and any(w in key.upper() for w in ("PASSWORD", "SECRET", "TOKEN", "API_KEY", "PASSPHRASE")):
        return True
    return False


def mask_config_value(key: str, value: str, is_sensitive: bool = False, name: str | None = None) -> str:
    """读取/导出出口的统一脱敏：显式标记或 key 模式命中其一即掩码（返回空串）。"""
    if is_sensitive or is_sensitive_key(key, name):
        return ""
    return value


def _parse_config_value(value: str):
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        if value == "1":
            return True
        elif value == "0":
            return False
        elif value.isdigit():
            return int(value)
        elif value.replace(".", "", 1).isdigit():
            return float(value)
        return value


class SystemConfigBusiness:
    @staticmethod
    def get(key: str, default: Any = None) -> Any:
        init_database_config()
        db: Session = SessionLocal()
        try:
            config = db.query(SystemConfig).filter_by(key=key).first()
            return config.value if config else default
        except Exception as e:
            logger.error(f"获取配置失败: key={key}, error={e}")
            return default
        finally:
            db.close()

    @staticmethod
    def set(
        key: str,
        value: str,
        description: str = "",
        plugin: str | None = None,
        name: str | None = None,
        is_sensitive: bool = False,
        keep_empty_sensitive: bool = True,
    ) -> bool:
        """写入单条配置。

        keep_empty_sensitive=True（默认）时，敏感项写空串且旧行有值 → 保留旧值：
        前端在敏感项回显为掩码空值，用户不重填就点保存会把真实凭证抹成空串，
        "空=不改"是密码表单的通行语义。确需清空（如删除模型时清场）传 False。
        """
        init_database_config()
        db: Session = SessionLocal()
        try:
            config = db.query(SystemConfig).filter_by(key=key).first()

            str_value = ("1" if value else "0") if isinstance(value, bool) else str(value)
            # 敏感判定取 OR：显式标记优先，key 命中模式也标（只升不降，自动纠偏存量行）
            sensitive = bool(is_sensitive) or is_sensitive_key(key, name)

            if config:
                if sensitive and keep_empty_sensitive and str_value == "" and config.value:
                    str_value = config.value
                    logger.info(f"敏感配置空值保护，保留旧值: key={key}")
                config.value = str_value
                if description:
                    config.description = description
                if plugin is not None:
                    config.plugin = plugin
                if name is not None:
                    config.name = name
                config.is_sensitive = sensitive
            else:
                config = SystemConfig(
                    key=key,
                    value=str_value,
                    description=description,
                    plugin=plugin,
                    name=name,
                    is_sensitive=sensitive,
                )
                db.add(config)
            db.commit()
            # 敏感配置值不打明文日志，只记长度防泄露
            shown = f"<masked len={len(str_value)}>" if sensitive else str_value
            logger.info(f"配置已更新: key={key}, value={shown}, plugin={plugin}, name={name}, is_sensitive={sensitive}")
            return True
        except Exception as e:
            db.rollback()
            logger.error(f"更新配置失败: key={key}, error={e}")
            return False
        finally:
            db.close()

    @staticmethod
    def update_description_if_empty(key: str, description: str) -> bool:
        """仅当行已存在且 description 为空时回填描述，不创建行、不改 value。

        专为 settings.schema 的启动幂等回填设计：存量行可能是旧版配置管理页
        写入的（带语义化描述），绝不能被覆盖；行不存在也不能凭空造出只有
        描述没有值的配置。
        """
        init_database_config()
        db: Session = SessionLocal()
        try:
            config = db.query(SystemConfig).filter_by(key=key).first()
            if config is None or config.description:
                return False
            config.description = description
            db.commit()
            logger.info(f"已回填配置描述: key={key}")
            return True
        except Exception as e:
            db.rollback()
            logger.error(f"回填配置描述失败: key={key}, error={e}")
            return False
        finally:
            db.close()

    @staticmethod
    def delete(key: str) -> bool:
        init_database_config()
        db: Session = SessionLocal()
        try:
            config = db.query(SystemConfig).filter_by(key=key).first()
            if config:
                db.delete(config)
                db.commit()
                logger.info(f"配置已删除: key={key}")
            return True
        except Exception as e:
            db.rollback()
            logger.error(f"删除配置失败: key={key}, error={e}")
            return False
        finally:
            db.close()

    @staticmethod
    def get_all() -> dict[str, str]:
        init_database_config()
        db: Session = SessionLocal()
        try:
            configs = db.query(SystemConfig).all()
            result = {config.key: config.value for config in configs}
            return result
        except Exception as e:
            logger.error(f"获取所有配置失败: error={e}")
            return {}
        finally:
            db.close()

    @staticmethod
    def get_all_with_details() -> dict[str, dict[str, Any]]:
        import pytz

        init_database_config()
        db: Session = SessionLocal()
        try:

            def format_datetime(dt):
                if dt is None:
                    return None
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=pytz.utc)
                return dt.astimezone(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")

            configs = db.query(SystemConfig).all()
            result = {}
            for config in configs:
                result[config.key] = {
                    "key": config.key,
                    "value": config.value,
                    "description": config.description,
                    "plugin": config.plugin,
                    "name": config.name,
                    "is_sensitive": config.is_sensitive,
                    "created_at": format_datetime(config.created_at),
                    "updated_at": format_datetime(config.updated_at),
                }
            return result
        except Exception as e:
            logger.error(f"获取所有配置详情失败: error={e}")
            return {}
        finally:
            db.close()

    @staticmethod
    def get_with_details(key: str) -> dict[str, Any] | None:
        import pytz

        init_database_config()
        db: Session = SessionLocal()
        try:
            config = db.query(SystemConfig).filter_by(key=key).first()
            if config:

                def format_datetime(dt):
                    if dt is None:
                        return None
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=pytz.utc)
                    return dt.astimezone(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")

                return {
                    "key": config.key,
                    "value": config.value,
                    "description": config.description,
                    "plugin": config.plugin,
                    "name": config.name,
                    "is_sensitive": config.is_sensitive,
                    "created_at": format_datetime(config.created_at),
                    "updated_at": format_datetime(config.updated_at),
                }
            return None
        except Exception as e:
            logger.error(f"获取配置详情失败: key={key}, error={e}")
            return None
        finally:
            db.close()

    @staticmethod
    def get_name_with_details(name: str) -> dict[str, Any] | None:
        result = {}
        init_database_config()
        db: Session = SessionLocal()
        try:
            configs = db.query(SystemConfig).filter_by(name=name)
            for config in configs:
                details = SystemConfigBusiness.get_with_details(config.key)
                if details:
                    result[config.key] = details
            return result
        except Exception as e:
            logger.error(f"获取配置名称详情失败: name={name}, error={e}")
            return None
        finally:
            db.close()

    @staticmethod
    def set_flattened(prefix: str, config_dict: dict, name: str | None = None, description: str = "") -> bool:
        """扁平化写入（key = prefix.field），按字段名模式自动标记敏感并做空值保护。

        exchange.{id}.api_key / proxy_password 等字段曾长期以 is_sensitive=0 落库，
        这里逐字段判定，不再依赖调用方区分。
        """
        init_database_config()
        db: Session = SessionLocal()
        try:
            success_count = 0
            total_count = len(config_dict)

            for field_name, value in config_dict.items():
                key = f"{prefix}.{field_name}"

                if isinstance(value, bool):
                    str_value = "1" if value else "0"
                elif isinstance(value, (dict, list)):
                    str_value = json.dumps(value, ensure_ascii=False)
                else:
                    str_value = str(value)

                config = db.query(SystemConfig).filter_by(key=key).first()
                sensitive = is_sensitive_key(key, name)

                if config:
                    if sensitive and str_value == "" and config.value:
                        str_value = config.value  # 掩码回显后前端存回空串，空=不改
                    config.value = str_value
                    if description:
                        config.description = description
                    if name is not None:
                        config.name = name
                    config.is_sensitive = sensitive
                else:
                    config = SystemConfig(
                        key=key,
                        value=str_value,
                        description=description,
                        name=name,
                        is_sensitive=sensitive,
                    )
                    db.add(config)
                success_count += 1

            db.commit()
            logger.info(f"扁平化配置已保存: prefix={prefix}, fields={success_count}/{total_count}")
            return success_count == total_count
        except Exception as e:
            db.rollback()
            logger.error(f"保存扁平化配置失败: prefix={prefix}, error={e}")
            return False
        finally:
            db.close()

    @staticmethod
    def get_flattened(prefix: str) -> dict:
        init_database_config()
        db: Session = SessionLocal()
        try:
            configs = db.query(SystemConfig).filter(SystemConfig.key.like(f"{prefix}.%")).all()

            result = {}
            prefix_len = len(prefix) + 1

            for config in configs:
                field_name = config.key[prefix_len:]
                result[field_name] = _parse_config_value(config.value)

            logger.info(f"扁平化配置已加载: prefix={prefix}, fields={len(result)}")
            return result
        except Exception as e:
            logger.error(f"加载扁平化配置失败: prefix={prefix}, error={e}")
            return {}
        finally:
            db.close()

    @staticmethod
    def get_all_flattened_by_prefix(base_prefix: str) -> dict[str, dict]:
        init_database_config()
        db: Session = SessionLocal()
        try:
            base_prefix_len = len(base_prefix) + 1

            configs = db.query(SystemConfig).filter(SystemConfig.key.like(f"{base_prefix}.%")).all()

            result: dict[str, dict] = {}
            for config in configs:
                key_without_base = config.key[base_prefix_len:]
                parts = key_without_base.split(".", 1)
                if len(parts) < 1:
                    continue
                sub_prefix = parts[0]
                field_name = parts[1] if len(parts) > 1 else "value"
                if sub_prefix not in result:
                    result[sub_prefix] = {}
                result[sub_prefix][field_name] = _parse_config_value(config.value)

            logger.info(f"扁平化配置已分组加载: base_prefix={base_prefix}, groups={len(result)}")
            return result
        except Exception as e:
            logger.error(f"加载分组扁平化配置失败: base_prefix={base_prefix}, error={e}")
            return {}
        finally:
            db.close()

    @staticmethod
    def delete_flattened(prefix: str) -> bool:
        init_database_config()
        db: Session = SessionLocal()
        try:
            configs = db.query(SystemConfig).filter(SystemConfig.key.like(f"{prefix}.%")).all()

            for config in configs:
                db.delete(config)

            db.commit()
            logger.info(f"扁平化配置已删除: prefix={prefix}, count={len(configs)}")
            return True
        except Exception as e:
            db.rollback()
            logger.error(f"删除扁平化配置失败: prefix={prefix}, error={e}")
            return False
        finally:
            db.close()
