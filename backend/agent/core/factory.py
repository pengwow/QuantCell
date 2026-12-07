"""Agent 工厂 - 创建和管理 Agent 单例实例"""

import json
import os
from pathlib import Path
from typing import Any

from axon_bridge.llm import create_llm_backend
from utils.logger import LogType, get_logger
from utils.paths import get_persistent_dir

from .loop import AgentLoop

logger = get_logger(__name__, LogType.APPLICATION)

_agent_instance: AgentLoop | None = None
# 当前实例使用的 LLM 配置签名（provider|host|key|model）；设置页保存后签名变化即热替换，
# 否则单例永远用首次快照——会话报错一直显示旧模型（2026-11-26 用户实测踩中）
_agent_signature: str | None = None


def get_ai_config() -> dict[str, Any] | None:
    """从系统配置获取AI模型配置

    直接实现配置读取，避免通过 ai_model.config_utils 导入导致的循环导入问题。
    参考策略模块的配置读取方式，但使用更安全的导入策略。
    """
    try:
        # 直接读取数据库配置，避免导入 settings.models 导致的循环导入
        from sqlalchemy import text

        from collector.db.database import SessionLocal, init_database_config

        init_database_config()
        db = SessionLocal()

        try:
            result = db.execute(text("SELECT key, value FROM system_config WHERE key LIKE 'ai_model.%'")).fetchall()

            if not result:
                return None

            all_configs = {row[0]: {"value": row[1]} for row in result}

            if not all_configs:
                return None

            providers = {}
            for key, config in all_configs.items():
                value = config.get("value")
                if not isinstance(value, str):
                    continue

                if key.startswith("ai_model."):
                    parts = key.split(".")
                    if len(parts) >= 3:
                        provider_id = parts[1]
                        field = ".".join(parts[2:])

                        if provider_id not in providers:
                            providers[provider_id] = {"id": provider_id}

                        if field == "models" and value:
                            try:
                                providers[provider_id][field] = json.loads(value)
                            except json.JSONDecodeError:
                                providers[provider_id][field] = []
                        elif field in ["is_default", "proxy_enabled"]:
                            providers[provider_id][field] = value in ("true", "1", True)
                        elif field == "is_enabled":
                            providers[provider_id][field] = value or None
                        else:
                            providers[provider_id][field] = value

            provider_list = list(providers.values())

            default_provider = None
            for provider in provider_list:
                if provider.get("is_default", False):
                    default_provider = provider
                    break

            if not default_provider:
                for provider in provider_list:
                    if provider.get("is_enabled"):
                        default_provider = provider
                        break

            if not default_provider:
                return None

            # is_enabled 存储的是启用的模型ID，需要在 models 列表中找到对应模型
            enabled_model_id = default_provider.get("is_enabled")
            all_models = default_provider.get("models", [])

            # 根据 is_enabled 查找启用的模型
            enabled_model = None
            if enabled_model_id:
                for m in all_models:
                    if isinstance(m, dict) and m.get("id") == enabled_model_id:
                        enabled_model = m
                        break

            # 如果没找到，使用第一个模型
            if not enabled_model and all_models:
                enabled_model = all_models[0] if isinstance(all_models[0], dict) else None

            if not enabled_model:
                logger.warning(f"提供商 {default_provider.get('id')} 没有可用的模型")
                return None

            result = {
                "provider": {
                    "id": default_provider.get("id"),
                    "name": default_provider.get("name", ""),
                    "provider": default_provider.get("provider", ""),
                    "api_key": default_provider.get("api_key", ""),
                    "api_host": default_provider.get("api_host", ""),
                },
                "enabled_model": {
                    "id": enabled_model.get("id"),
                    "name": enabled_model.get("name"),
                    "model_name": enabled_model.get("model_name"),
                },
            }

            logger.info(
                f"从系统配置加载AI模型: {result['provider']['name']}, 模型: {result['enabled_model']['name']} (ID: {result['enabled_model']['id']})"
            )
            return result

        finally:
            db.close()

    except ImportError as e:
        logger.debug(f"无法导入数据库模块: {e}")
        return None
    except Exception as e:
        logger.debug(f"获取系统AI配置失败: {e}")
        return None


def get_agent() -> AgentLoop:
    """获取或创建 Agent 实例

    每次调用都重读 system_config 的 ai_model.* 做签名比对：provider/host/key/model
    任一变化就重建 llm_backend 热替换进现有实例（会话历史/工具注册不受影响）。
    ponytail: 设置页保存低频，多一次 SELECT 开销可忽略；若未来要求「会话中途换模型
    立即生效于下一条消息」，签名比对已覆盖——模型报错文案里的 model 来自 self.model。
    """
    global _agent_instance, _agent_signature

    # 从系统配置获取AI模型配置（每次调用都读，见 docstring）
    ai_config = get_ai_config()

    if ai_config:
        provider_config = ai_config["provider"]
        enabled_model = ai_config.get("enabled_model", {})
        # 使用 name 进行API调用（与策略生成接口保持一致），如果没有则使用 id
        model_id = enabled_model.get("name") or enabled_model.get("id") if enabled_model else None
        new_signature = (
            "|".join(str(provider_config.get(k) or "") for k in ("id", "api_host", "api_key")) + f"|{model_id}"
        )
    else:
        provider_config = None
        model_id = None
        new_signature = "env"

    if _agent_instance is not None:
        if new_signature == _agent_signature:
            return _agent_instance
        # 配置变化：只换 LLM backend，保留会话内存与已注册工具
        logger.info(f"检测到 AI 模型配置变化，热替换 Agent LLM backend（{_agent_signature} -> {new_signature}）")

    if provider_config:
        model = model_id or os.environ.get("DEFAULT_MODEL", "gpt-4o-mini")
        llm_backend = create_llm_backend(
            api_key=provider_config.get("api_key") or "",
            base_url=provider_config.get("api_host") or "",
            model=model,
            temperature=0.1,
            max_tokens=4096,
        )
        logger.info(f"Agent使用系统配置: 提供商={provider_config['name']}, 模型={model}")
    else:
        # 使用环境变量配置
        model = os.environ.get("DEFAULT_MODEL", "gpt-4o-mini")
        llm_backend = create_llm_backend(
            api_key=os.environ.get("OPENAI_API_KEY", ""),
            base_url=os.environ.get("OPENAI_BASE_URL") or "",
            model=model,
            temperature=0.1,
            max_tokens=4096,
        )
        logger.info("Agent使用环境变量配置")

    if _agent_instance is not None:
        # 热替换：AgentLoop 内部一律经 self.llm_backend / self.model 取用（loop.py chat_to_dict 调用点）
        _agent_instance.llm_backend = llm_backend
        _agent_instance.model = model
        _agent_signature = new_signature
        return _agent_instance

    # Agent 工作区统一放到 data 目录下；桌面打包下落 QUANTCELL_DATA_DIR（临时解压目录重启即丢）
    workspace = get_persistent_dir(
        "data/agent_workspace",
        Path(__file__).parent.parent.parent / "data" / "agent_workspace",
    )
    workspace.mkdir(parents=True, exist_ok=True)

    # 创建 Agent
    _agent_instance = AgentLoop(
        llm_backend=llm_backend,
        workspace=workspace,
        model=model,
        max_iterations=40,
        temperature=0.1,
        max_tokens=4096,
        memory_window=100,
    )

    # 使用统一的工具注册机制（自动发现并注册所有工具）
    from agent.tools import create_registry

    tools_registry = create_registry(workspace)

    # 将工具注册到 Agent 实例
    for tool in tools_registry._tools.values():
        _agent_instance.register_tool(tool)
    # AgentLoop 内部裸建的 ToolRegistry 默认 allow_dangerous=False，只搬工具会把
    # env 信任模式/审批超时配置丢掉（refresh_agent_dynamic_tools 已同步这两个字段，
    # 此处对齐）
    _agent_instance.tools.allow_dangerous = tools_registry.allow_dangerous
    _agent_instance.tools.approval_timeout = tools_registry.approval_timeout

    _agent_signature = new_signature
    logger.info("Agent 实例已初始化")

    return _agent_instance
