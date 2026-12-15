"""
系统设置模块API路由

提供系统配置管理和系统信息查询的RESTful API端点。

路由前缀:
    - /api/config: 配置管理
    - /api/system: 系统信息

标签: config-management, system-info

包含端点:
    - GET /api/config/: 获取所有配置
    - GET /api/config/{key}: 获取指定配置
    - PUT /api/config/{key}: 更新配置
    - POST /api/config/batch: 批量更新配置
    - GET /api/system/info: 获取系统信息
    - GET /api/system/health: 健康检查

作者: QuantCell Team
版本: 1.0.0
日期: 2026-02-12
"""

from datetime import datetime
from typing import Any, Literal

import bcrypt
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Request

from utils.logger import LogType, get_logger
from utils.rbac import is_guest_user

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)
# 导入统一认证依赖
from utils.auth import get_current_user
from utils.jwt_utils import generate_tokens


def hash_password(password: str) -> str:
    """对密码进行单向加密（bcrypt）

    Args:
        password: 原始密码

    Returns:
        str: bcrypt 哈希值
    """
    if not password:
        return ""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed_password: str) -> bool:
    """验证密码是否与存储的哈希值匹配

    兼容旧版 sha256 哈希：对 64 字符 hex 回退到 sha256 比较。
    """
    if not password or not hashed_password:
        return False
    # ponytail: 旧用户密码可能是 sha256 hex，做一次回退
    if len(hashed_password) == 64 and all(c in "0123456789abcdef" for c in hashed_password):
        import hashlib

        return hashlib.sha256(password.encode("utf-8")).hexdigest() == hashed_password
    return bcrypt.checkpw(password.encode("utf-8"), hashed_password.encode("utf-8"))


# 导入配置管理相关模块

from collector.db.models import SystemConfig as SystemConfigModel
from collector.db.models import UserBusiness

# 导入统一的ApiResponse模型
from common.schemas import ApiResponse

# 标的目录同步：整模块导入而非 from-import，调用时按模块属性取 manager 单例，
# 这样测试可以 monkeypatch services.instrument_sync.instrument_sync_manager 生效
from services import instrument_sync
from settings.models import SystemConfigBusiness as SystemConfig
from settings.models import is_sensitive_key, mask_config_value

# Schema 化设置（P2-05）：schema 定义与 values 读写的核心逻辑都在 schema.py
from settings.schema import (
    read_setting_values,
    serialize_schema,
    write_setting_values,
)

# 导入详细的Schema模型
from settings.schemas import (
    ConfigBatchUpdateRequest,
    ConfigUpdateRequest,
    ConfigValuesUpdateRequest,
)
from settings.services import SystemService
from utils.db_session import get_db_session

# 创建API路由实例
router = APIRouter()

# 创建认证API路由子路由（前缀收口到 router 声明，与其他子路由风格一致）
auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

# 创建配置管理API路由子路由
config_router = APIRouter(prefix="/api/v1/config", tags=["config-management"])

# 创建系统信息API路由子路由
system_router = APIRouter(prefix="/api/v1/system", tags=["system-info"])


@auth_router.post("/login", response_model=ApiResponse)
def login(request: Request, credentials: dict[str, str] = Body(...)):
    """用户登录

    仅支持注册用户登录，不再支持访客模式。

    Args:
        request: FastAPI请求对象
        credentials: 登录凭据，包含username和password

    Returns:
        ApiResponse: 包含JWT token的响应
    """
    try:
        username = credentials.get("username", "").strip()
        password = credentials.get("password", "").strip()

        if not username or not password:
            return ApiResponse(code=400, message="请输入用户名和密码", data=None)

        logger.info(f"用户登录尝试: {username}")

        user_info = UserBusiness.authenticate(username, password)
        if not user_info:
            logger.warning(f"用户登录失败: {username}")
            return ApiResponse(code=401, message="用户名或密码错误", data=None)

        tokens = generate_tokens(str(user_info["id"]), user_info.get("nickname") or username, role="user")

        logger.info(f"用户登录成功: {username} (id={user_info['id']})")
        return ApiResponse(
            code=0,
            message="登录成功",
            data={
                "access_token": tokens["access_token"],
                "refresh_token": tokens["refresh_token"],
                "token_type": "Bearer",
                "user_id": user_info["id"],
                "username": username,
                "nickname": user_info.get("nickname"),
                "is_guest": False,
                "role": "user",
            },
        )
    except Exception as e:
        logger.error(f"登录失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@auth_router.post("/register", response_model=ApiResponse)
def register(request: Request, credentials: dict[str, str] = Body(...)):
    """用户注册

    创建新用户账号，注册后可直接使用用户名密码登录。

    Args:
        request: FastAPI请求对象
        credentials: 注册信息，包含username、password（可选confirm_password）

    Returns:
        ApiResponse: 包含注册结果的响应
    """
    try:
        username = credentials.get("username", "").strip()
        password = credentials.get("password", "").strip()

        if not username:
            return ApiResponse(code=400, message="用户名不能为空", data=None)
        if len(username) < 2:
            return ApiResponse(code=400, message="用户名至少需要2个字符", data=None)
        if len(username) > 50:
            return ApiResponse(code=400, message="用户名不能超过50个字符", data=None)
        if not password:
            return ApiResponse(code=400, message="密码不能为空", data=None)
        if len(password) < 6:
            return ApiResponse(code=400, message="密码至少需要6个字符", data=None)

        logger.info(f"用户注册尝试: {username}")

        user_info = UserBusiness.create(username, password)
        if not user_info:
            logger.warning(f"用户注册失败，用户已存在: {username}")
            return ApiResponse(code=409, message="用户名已被注册", data=None)

        logger.info(f"用户注册成功: {username} (id={user_info['id']})")
        return ApiResponse(
            code=0,
            message="注册成功",
            data={
                "user_id": user_info["id"],
                "username": user_info["username"],
                "nickname": user_info["nickname"],
            },
        )
    except Exception as e:
        logger.error(f"注册失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@auth_router.post("/logout", response_model=ApiResponse)
def logout(request: Request):
    """用户注销

    清除前端token即可完成注销。后端返回确认信息。
    前端需在调用此接口后清除本地存储的token并跳转到登录页。

    Args:
        request: FastAPI请求对象

    Returns:
        ApiResponse: 注销结果
    """
    try:
        auth_header = request.headers.get("Authorization", "")
        token = auth_header.split(" ")[1] if " " in auth_header else auth_header

        logger.info(f"用户注销请求: token={token[:20]}..." if token else "无token注销")

        return ApiResponse(code=0, message="注销成功", data=None)
    except Exception as e:
        logger.error(f"注销失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@auth_router.post(
    "/change-password",
    response_model=ApiResponse,
    summary="修改当前用户密码",
    description=(
        "需要登录态；依次校验旧密码正确性、新密码长度(≥6)与新旧不相同，"
        "校验通过后将新密码 bcrypt 哈希写入 users 表。"
        "不强制重新登录——当前 JWT 仍有效，用户可自行注销。"
    ),
)
def change_password(
    body: dict[str, str] = Body(..., description="请求体：old_password、new_password"),
    current_user: dict = Depends(get_current_user),
) -> ApiResponse:
    """修改当前用户密码

    只改密码（用户名锁定不可改），必须提供正确的旧密码作为身份验证。
    """
    from collector.db.database import SessionLocal, init_database_config
    from collector.db.models import User

    old_password = (body.get("old_password") or "").strip()
    new_password = (body.get("new_password") or "").strip()

    if not old_password or not new_password:
        raise HTTPException(status_code=400, detail="旧密码和新密码均不能为空")
    if len(new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码至少需要 6 个字符")
    if new_password == old_password:
        raise HTTPException(status_code=400, detail="新密码不能与旧密码相同")

    user_id = current_user.get("user_id") or current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="无效的登录态，请重新登录")

    init_database_config()
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(id=user_id, is_active=True).first()
        if not user:
            raise HTTPException(status_code=404, detail="当前用户不存在或已被禁用")

        if not verify_password(old_password, user.password_hash):
            raise HTTPException(status_code=400, detail="旧密码不正确")

        user.password_hash = hash_password(new_password)
        db.commit()
        db.refresh(user)
        logger.info(f"用户 {user.username} (id={user.id}) 密码修改成功")

        return ApiResponse(code=0, message="密码修改成功", data=None)
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"密码修改失败: {e}")
        raise HTTPException(status_code=500, detail=f"密码修改失败: {e}")
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Schema 化设置端点（P2-05）：
# 声明顺序必须在 GET /{key} 之前，否则 "schema" / "values" 会被当成 key 吞掉
# ---------------------------------------------------------------------------


@config_router.get("/schema", response_model=ApiResponse)
def get_config_schema():
    """获取设置项 Schema

    返回 backend/settings/schema.py 声明的分组与字段定义（含类型/默认值/
    options/advanced 标记），前端 schema 渲染器据此自动生成表单。
    新增配置项只需改 schema.py，无需动前端页面。

    Returns:
        ApiResponse[{"groups": [SchemaGroup...]}]
    """
    try:
        return ApiResponse(code=0, message="获取设置项 Schema 成功", data=serialize_schema())
    except Exception as e:
        logger.error(f"获取设置项 Schema 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.get("/values", response_model=ApiResponse)
def get_config_values():
    """获取设置项现值

    按 schema 全量返回各配置项的当前值（类型已还原，未配置项返回 default 兜底），
    key 与 GET /schema 中字段定义一一对应。

    Returns:
        ApiResponse[Dict[str, Any]]: 扁平 {字段key: 现值}
    """
    try:
        return ApiResponse(code=0, message="获取设置项现值成功", data=read_setting_values())
    except Exception as e:
        logger.error(f"获取设置项现值失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.put("/values", response_model=ApiResponse)
def update_config_values(request: Request, payload: ConfigValuesUpdateRequest):
    """按 Schema 批量更新设置项

    仅接受 schema 中已声明的 key，按字段类型校验（bool/number/select 越界），
    两阶段写入：全部校验通过才落库。访客用户无权限。

    Args:
        request: FastAPI 请求对象，用于访客判定
        payload: {values: {key: value}} 待更新键值对

    Returns:
        ApiResponse[{"updated_count": int}]
    """
    if is_guest_user(request):
        logger.warning("未认证用户尝试按 Schema 更新设置，已拦截")
        return ApiResponse(
            code=401,
            message="请先登录",
            data={"detail": "请登录后再修改系统设置"},
            timestamp=datetime.now(),
        )
    try:
        written = write_setting_values(payload.values)
        logger.info(f"Schema 化设置批量更新完成: {written}/{len(payload.values)} 项")
        return ApiResponse(code=0, message="设置已保存", data={"updated_count": written})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Schema 化设置批量更新失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.get("/", response_model=ApiResponse)
def get_all_configs(request: Request):
    """获取所有系统配置

    按 name 字段分组返回配置，格式为：
    {
        "exchange": {"binance": "...", "okx": "..."},
        "notification_channel": {"email": "...", "wecom": "..."}
    }

    Returns:
        ApiResponse[Dict[str, Dict[str, str]]]: 按 name 分组的配置数据

    Responses:
        200: 成功获取所有配置
        500: 获取配置失败
    """
    try:
        logger.info("开始获取所有系统配置")

        # 获取所有配置的详细信息
        configs = SystemConfig.get_all_with_details()

        # 按 name 字段分组构建配置数据
        grouped_configs: dict[str, dict[str, str]] = {}
        for key, config in configs.items():
            name = config.get("name") or "default"  # 如果没有 name，使用 "default"

            # 初始化该 name 的分组
            if name not in grouped_configs:
                grouped_configs[name] = {}

            # 敏感配置返回空字符串；is_sensitive=False 但 key 命中敏感模式的存量行也兜底掩码
            grouped_configs[name][key] = mask_config_value(
                key, config["value"], bool(config.get("is_sensitive", False)), name
            )

        logger.info(f"成功获取所有系统配置，共 {len(configs)} 项，分为 {len(grouped_configs)} 组")

        return ApiResponse(code=0, message="获取所有配置成功", data=grouped_configs)
    except Exception as e:
        logger.error(f"获取所有配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.get("/{key}", response_model=ApiResponse)
def get_config(
    key: str = Path(..., description="配置项的键名，用于唯一标识一个配置项"),
):
    """获取指定键的系统配置

    Args:
        key: 配置键名，用于唯一标识一个配置项

    Returns:
        ApiResponse[SystemConfigItem]: 包含指定配置详细信息的响应

    Responses:
        200: 成功获取配置
        404: 配置不存在
        500: 获取配置失败
    """
    try:
        logger.info(f"开始获取配置: {key}")

        # 获取配置
        config = SystemConfig.get_with_details(key)

        if config:
            # 敏感配置返回空字符串；deep 判定含 key 模式命中（自动覆盖存量标记缺失）
            sensitive = bool(config.get("is_sensitive", False)) or is_sensitive_key(key, config.get("name"))
            if sensitive:
                config["value"] = ""
                config["is_sensitive"] = True
            logger.info(f"成功获取配置: {key}")
            return ApiResponse(code=0, message="获取配置成功", data=config)
        else:
            logger.warning(f"配置不存在: {key}")
            return ApiResponse(code=1, message="配置不存在", data={"key": key})
    except Exception as e:
        logger.error(f"获取配置失败: key={key}, error={e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.post("/", response_model=ApiResponse)
def update_config(request: Request, config: ConfigUpdateRequest):
    """更新或创建系统配置

    Args:
        request: FastAPI请求对象，用于访问应用实例
        config: 配置更新请求体，包含配置的详细信息

    Returns:
        ApiResponse[SystemConfigItem]: 包含更新结果的响应

    Responses:
        200: 成功更新配置
        400: 请求数据格式错误
        403: 访客用户无权限
        500: 更新配置失败

    权限控制: 访客用户无法更新系统配置
    """
    # 检查是否为未认证用户
    if is_guest_user(request):
        logger.warning(f"未认证用户尝试更新配置(key={config.key})，已拦截")
        return ApiResponse(
            code=401,
            message="请先登录",
            data={"detail": "请登录后再修改系统配置"},
            timestamp=datetime.now(),
        )

    try:
        # 从Pydantic模型中获取配置字段
        key = config.key
        value = config.value
        description = config.description or ""
        plugin = config.plugin
        name = config.name
        is_sensitive = config.is_sensitive

        # 日志不打敏感明文（key 命中敏感模式即使未显式标记也不打）
        sensitive = bool(is_sensitive) or is_sensitive_key(key, name)
        logger.info(
            f"开始更新配置: key={key}, value={'<masked>' if sensitive else value}, "
            f"plugin={plugin}, name={name}, is_sensitive={sensitive}"
        )

        # 更新配置
        success = SystemConfig.set(key, value, description, plugin, name, is_sensitive)

        if success:
            logger.info(f"成功更新配置: key={key}")
            # 刷新应用上下文配置
            from utils.config_manager import load_system_configs

            request.app.state.configs = load_system_configs()
            logger.info("系统配置上下文已刷新")

            # 如果是敏感配置，返回空字符串
            response_value = "" if sensitive else value
            if sensitive:
                is_sensitive = True

            return ApiResponse(
                code=0,
                message="更新配置成功",
                data={
                    "key": key,
                    "value": response_value,
                    "description": description,
                    "plugin": plugin,
                    "name": name,
                    "is_sensitive": is_sensitive,
                },
            )
        else:
            logger.error(f"更新配置失败: key={key}")
            raise HTTPException(status_code=500, detail="更新配置失败")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"更新配置失败: error={e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.delete("/{key}", response_model=ApiResponse)
def delete_config(
    request: Request,
    key: str = Path(..., description="要删除的配置项键名"),
    current_user: dict = Depends(get_current_user),
):
    """删除指定键的系统配置

    Args:
        request: FastAPI请求对象，用于访问应用实例
        key: 要删除的配置项键名

    Returns:
        ApiResponse: 包含删除结果的响应

    Responses:
        200: 成功删除配置
        500: 删除配置失败
    """
    try:
        logger.info(f"开始删除配置: {key}")

        # 删除配置
        success = SystemConfig.delete(key)

        if success:
            logger.info(f"成功删除配置: {key}")
            # 刷新应用上下文配置
            from utils.config_manager import load_system_configs

            request.app.state.configs = load_system_configs()
            logger.info("系统配置上下文已刷新")

            return ApiResponse(code=0, message="删除配置成功", data={"key": key})
        else:
            logger.error(f"删除配置失败: {key}")
            raise HTTPException(status_code=500, detail="删除配置失败")
    except Exception as e:
        logger.error(f"删除配置失败: key={key}, error={e}")
        raise HTTPException(status_code=500, detail=str(e))


@config_router.post("/batch", response_model=ApiResponse)
def update_configs_batch(
    request: Request,
    configs: dict[str, str] | list[dict[str, Any]] | ConfigBatchUpdateRequest = Body(...),
):
    """批量更新系统配置

    Args:
        request: FastAPI请求对象，用于访问应用实例
        configs: 批量更新请求体，可以是以下三种格式之一：
            1. 键值对字典
            2. 配置项对象列表
            3. 包含configs字段的ConfigBatchUpdateRequest对象

    Returns:
        ApiResponse: 包含更新结果的响应

    Responses:
        200: 成功批量更新配置
        400: 请求数据格式错误
        403: 访客用户无权限
        500: 批量更新配置失败

    权限控制: 访客用户无法批量更新系统配置

    Request Examples:
        1. 字典格式:
           {
               "config1": "value1",
               "config2": "value2"
           }
        2. 列表格式:
           [
               {
                   "key": "config1",
                   "value": "value1",
                   "description": "配置项1",
                   "plugin": None,
                   "name": "基础配置",
                   "is_sensitive": false
               }
           ]
        3. ConfigBatchUpdateRequest格式:
           {
               "configs": {
                   "config1": "value1",
                   "config2": "value2"
               }
           }
    """
    # 检查是否为未认证用户
    if is_guest_user(request):
        logger.warning("未认证用户尝试批量更新配置，已拦截")
        return ApiResponse(
            code=401,
            message="请先登录",
            data={"detail": "请登录后再修改系统配置"},
            timestamp=datetime.now(),
        )

    try:
        logger.info("开始批量更新系统配置")
        updated_count = 0
        batch_configs = configs

        # 处理不同格式的请求体
        if isinstance(batch_configs, ConfigBatchUpdateRequest):
            batch_configs = batch_configs.configs

        if isinstance(batch_configs, dict):
            for key, value in batch_configs.items():
                if not key.startswith("__v"):
                    # 日志不打敏感明文（key 模式判定兜底）
                    logger.info(f"更新配置: key={key}, value={'<masked>' if is_sensitive_key(key) else value}")
                    SystemConfig.set(key, value)
                    updated_count += 1
        elif isinstance(batch_configs, list):
            # 遍历配置项对象列表，逐个更新
            for config_item in batch_configs:
                key = config_item["key"]
                value = config_item["value"]
                description = config_item.get("description", "")
                plugin = config_item.get("plugin", None)
                name = config_item.get("name", None)
                is_sensitive = config_item.get("is_sensitive", False)

                # 如果是用户密码配置，进行单向加密
                if key == "user.password" and value:
                    value = hash_password(value)
                    is_sensitive = True
                    logger.info("用户密码已加密存储")

                logger.info(
                    f"更新配置: key={key}, value={'******' if is_sensitive else value}, plugin={plugin}, name={name}, is_sensitive={is_sensitive}"
                )
                # 系统配置不使用user_id隔离，确保能按key精确匹配并更新已有记录
                SystemConfig.set(
                    key=key,
                    value=value,
                    description=description,
                    plugin=plugin,
                    name=name,
                    is_sensitive=is_sensitive,
                )
                updated_count += 1

        logger.info(f"批量更新的配置数量: {updated_count}")

        # is_default互斥处理：确保ai_model.*.is_default只有一条为'1'
        _ensure_single_default_provider(batch_configs)

        # 刷新应用上下文配置
        from utils.config_manager import load_system_configs

        request.app.state.configs = load_system_configs()
        logger.info("系统配置上下文已刷新")

        return ApiResponse(code=0, message="批量更新配置成功", data={"updated_count": updated_count})
    except Exception as e:
        logger.error(f"批量更新配置失败: error={e}")
        raise HTTPException(status_code=500, detail=str(e))


def _ensure_single_default_provider(batch_configs: Any) -> None:
    """确保ai_model.*.is_default只有一条记录为'1'，实现默认供应商的互斥唯一性

    当批量配置中包含ai_model.*.is_default='1'时，自动将其他所有供应商的is_default置为'0'
    """
    try:
        has_is_default_update = False
        configs_list = []

        if isinstance(batch_configs, list):
            configs_list = batch_configs
        elif isinstance(batch_configs, dict):
            configs_list = [{"key": k, "value": v} for k, v in batch_configs.items()]

        for item in configs_list:
            key = item.get("key", "") if isinstance(item, dict) else ""
            value = item.get("value", "") if isinstance(item, dict) else ""
            if key.endswith(".is_default") and value == "1":
                has_is_default_update = True
                break

        if not has_is_default_update:
            return

        with get_db_session() as db:
            default_records = (
                db.query(SystemConfigModel).filter(SystemConfigModel.key.like("ai_model.%.is_default")).all()
            )
            enabled_records = [r for r in default_records if r.value == "1"]

            if len(enabled_records) <= 1:
                return

            keep_record = enabled_records[0]
            for record in enabled_records[1:]:
                record.value = "0"
                logger.info(f"is_default互斥修正: {record.key} 从 '1' 置为 '0', 保留默认供应商: {keep_record.key}")

            db.commit()
            logger.warning(f"检测到{len(enabled_records)}条is_default=1记录，已自动修正为仅保留: {keep_record.key}")
    except Exception as e:
        logger.error(f"is_default互斥处理失败: {e}")


@config_router.get("/plugin/{plugin_name}", response_model=ApiResponse)
def get_plugin_config(
    plugin_name: str = Path(..., description="插件的名称，用于过滤插件相关的配置项"),
):
    """获取指定插件的所有配置

    Args:
        plugin_name: 插件的名称，用于过滤插件相关的配置项

    Returns:
        ApiResponse[Dict[str, str]]: 包含指定插件配置的响应，值为敏感配置时返回空字符串

    Responses:
        200: 成功获取插件配置
        500: 获取插件配置失败
    """
    try:
        logger.info(f"开始获取插件配置: {plugin_name}")

        # 获取所有配置的详细信息
        all_configs = SystemConfig.get_all_with_details()

        # 过滤出与指定插件相关的配置
        plugin_configs = {}
        for key, config in all_configs.items():
            if config.get("plugin") == plugin_name:
                # 如果是敏感配置，返回空字符串
                if config.get("is_sensitive", False):
                    plugin_configs[key] = ""
                else:
                    plugin_configs[key] = config["value"]

        logger.info(f"成功获取插件配置，共 {len(plugin_configs)} 项")

        return ApiResponse(code=0, message="获取插件配置成功", data=plugin_configs)
    except Exception as e:
        logger.error(f"获取插件配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@system_router.get("/info", response_model=ApiResponse)
def get_system_info():
    """获取系统信息

    Returns:
        ApiResponse[SystemInfo]: 包含系统信息的响应，包括版本信息、运行状态和资源使用情况

    Responses:
        200: 成功获取系统信息
        500: 获取系统信息失败
    """
    try:
        system_service = SystemService()
        result = system_service.get_system_info()

        if result["success"]:
            return ApiResponse(code=0, message=result["message"], data=result["system_info"])
        else:
            return ApiResponse(code=1, message=result["message"], data=result["error"])
    except Exception as e:
        logger.error(f"获取系统信息失败: {e}")
        return ApiResponse(code=1, message="获取系统信息失败", data=str(e))


@system_router.get("/sync-status", response_model=ApiResponse)
def get_sync_status():
    """获取标的目录同步状态（crypto / stock:cn_a / stock:us / futures 逐目标返回）

    同步查库（check_symbols_exist 是 COUNT 查询），用 def 让 FastAPI 放入线程池执行，
    避免阻塞事件循环。

    Returns:
        ApiResponse: data 以同步目标键平铺（crypto / stock:cn_a / stock:us / futures），各含字段：
            - status: 枚举字符串 idle / running / failed / success
            - is_syncing: 是否同步中（由同一次 status 快照派生，保证与 status 一致）
            - consecutive_failures: 连续失败次数
            - last_sync_time: 最近同步时间（ISO 字符串）或 null
            - has_symbols_data: 该目标标的有效数据是否存在
    """
    data = {}
    manager = instrument_sync.instrument_sync_manager
    for target in instrument_sync.SYNC_TARGETS:
        # 每个目标只取一次状态快照：status / is_syncing / last_sync_time 同源，
        # 避免多次加锁分别读取导致互相矛盾（如 status=running 但 is_syncing=False）
        st = manager.status(target)
        last = manager.last_sync_time(target)
        data[target] = {
            "status": st.value,
            "is_syncing": st is instrument_sync.SyncStatus.RUNNING,  # 与 status 同源派生，天然一致
            "consecutive_failures": manager.consecutive_failures(target),
            "last_sync_time": last.isoformat() if last else None,
            "has_symbols_data": manager.check_symbols_exist(target),
        }
    return {
        "code": 0,
        "message": "获取同步状态成功",
        "data": data,
    }


@system_router.post("/sync-symbols", response_model=ApiResponse)
async def trigger_sync_symbols(
    asset_class: Literal["crypto", "stock", "futures"] = "crypto",
    market: Literal["cn_a", "us"] | None = None,
):
    """手动触发标的目录同步（crypto / stock / futures 统一入口）

    服务端串行执行完才返回；同一目标已在同步中会直接拒绝。

    Args:
        asset_class: 资产类别，非法值由 FastAPI 返回 422
        market: 股票市场（cn_a / us），仅 asset_class=stock 可传；缺省 cn_a

    Returns:
        ApiResponse: 同步结果（success / message / count 等）
    """
    try:
        target = instrument_sync.resolve_target(asset_class, market)
    except ValueError as exc:
        # market 与资产类别不匹配（如 futures+us）属于参数错误，统一 422
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = await instrument_sync.instrument_sync_manager.async_perform_sync(target)
    if result.get("success"):
        return {"code": 0, "message": result.get("message", "同步完成"), "data": result}
    return {"code": 500, "message": result.get("message", "同步失败"), "data": result}


@system_router.get("/health", response_model=ApiResponse)
def health_check():
    """系统健康检查

    同步查库（check_symbols_exist 是 COUNT 查询），用 def 让 FastAPI 放入线程池执行，
    避免阻塞事件循环。

    Returns:
        ApiResponse: 健康状态（sync_status 为各同步目标的状态）
    """
    return {
        "code": 0,
        "message": "系统运行正常",
        "data": {
            "status": "healthy",
            "sync_status": {
                target: instrument_sync.instrument_sync_manager.status(target).value
                for target in instrument_sync.SYNC_TARGETS
            },
            # 健康检查口径保持 crypto 单类（历史语义：核心交易链路只依赖 crypto 目录）
            "has_symbols_data": instrument_sync.instrument_sync_manager.check_symbols_exist(),
        },
    }


# 创建通知设置API路由子路由
notification_router = APIRouter(prefix="/api/v1/notifications", tags=["notification-config"])


@notification_router.get("/channels", response_model=ApiResponse)
def get_notification_channels(
    current_user: dict = Depends(get_current_user),
):
    """获取所有通知渠道配置

    从系统配置中获取所有通知渠道配置，每个渠道作为一条记录，name=notification_channel。

    Args:
        request: FastAPI请求对象

    Returns:
        ApiResponse: 包含通知渠道配置的响应

    Responses:
        200: 成功获取配置
        401: 未授权访问
        500: 获取配置失败
    """
    try:
        logger.info("获取通知渠道配置")
        import json

        # 定义所有支持的渠道 (key: 渠道ID, value: 渠道显示名称)
        channel_configs = {
            "email": {
                "id": "email",
                "name": "email",
                "displayName": "邮件通知",
                "enabled": False,
                "isDefault": True,
                "config": {
                    "smtpHost": "",
                    "smtpPort": 465,
                    "security": "ssl",
                    "ignoreSSL": False,
                    "username": "",
                    "password": "",
                    "senderEmail": "",
                    "senderName": "",
                    "recipientEmail": "",
                },
            },
            "wecom": {
                "id": "wecom",
                "name": "wecom",
                "displayName": "企业微信",
                "enabled": False,
                "isDefault": False,
                "config": {
                    "webhookUrl": "",
                    "useCustomFormat": False,
                    "messageFormat": '{"msgtype": "text", "text": {"content": "${NOTIFIER_SUBJECT}\\n\\n${NOTIFIER_MESSAGE}"}}',
                },
            },
            "feishu": {
                "id": "feishu",
                "name": "feishu",
                "displayName": "飞书",
                "enabled": False,
                "isDefault": False,
                "config": {
                    "webhookUrl": "",
                    "useCustomFormat": False,
                    "messageFormat": '{"msg_type": "text", "content": {"text": "${NOTIFIER_SUBJECT}\\n\\n${NOTIFIER_MESSAGE}"}}',
                },
            },
        }

        channels = []

        # 从系统配置读取每个渠道的配置 (key=渠道ID, name=notification_channel)
        for channel_id, default_config in channel_configs.items():
            config = SystemConfig.get_with_details(channel_id)
            if config and config.get("value"):
                try:
                    channel_config = json.loads(config["value"])
                    # 确保有id字段
                    if "id" not in channel_config:
                        channel_config["id"] = channel_id
                    if "name" not in channel_config:
                        channel_config["name"] = channel_id
                    # 凭证字段脱敏返回（SMTP 密码 / 群机器人 webhook URL 内含 token）；
                    # 前端留空保存时由保存端点做字段级空值保护
                    config_fields = channel_config.get("config")
                    if isinstance(config_fields, dict):
                        for secret_field in ("password", "webhookUrl"):
                            if config_fields.get(secret_field):
                                config_fields[secret_field] = ""
                    channels.append(channel_config)
                except json.JSONDecodeError:
                    logger.warning(f"解析渠道配置失败: {channel_id}")
                    channels.append(default_config)
            else:
                # 使用默认配置
                channels.append(default_config)

        return ApiResponse(code=0, message="获取通知渠道配置成功", data={"channels": channels})
    except Exception as e:
        logger.error(f"获取通知渠道配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@notification_router.post("/channels", response_model=ApiResponse)
def save_notification_channels(
    request: Request,
    channels: list[dict[str, Any]] = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """保存通知渠道配置

    将每个通知渠道配置保存为一条系统配置记录，name=渠道名称，key=notification_channel。

    Args:
        request: FastAPI请求对象
        channels: 通知渠道配置列表

    Returns:
        ApiResponse: 包含保存结果的响应

    Responses:
        200: 保存成功
        400: 请求数据格式错误
        401: 未授权访问
        500: 保存失败
    """
    try:
        logger.info("保存通知渠道配置")
        import json

        success_count = 0
        for channel in channels:
            # 优先使用key字段，如果没有则使用id字段
            channel_id = channel.get("key") or channel.get("id")
            if not channel_id:
                logger.warning("跳过没有key或id的渠道配置")
                continue

            # 将渠道配置序列化为JSON
            channel_config = {
                "id": channel_id,
                "name": channel_id,
                "enabled": channel.get("enabled", False),
                "isDefault": channel.get("isDefault", False),
                "config": channel.get("config", {}),
            }
            # 敏感字段空值保护：读取端点把凭证掩码为空串，前端回显示后原样保存会
            # 把真实 SMTP 密码 / webhook URL 抹掉；空字段用库中旧值回填（"空=不修改"）
            saved = SystemConfig.get_with_details(channel_id)
            if saved and saved.get("value"):
                try:
                    old_config = saved["value"]
                    if isinstance(old_config, str):
                        old_config = json.loads(old_config)
                    old_fields = old_config.get("config", {}) if isinstance(old_config, dict) else {}
                    new_fields = channel_config.get("config")
                    if isinstance(new_fields, dict):
                        for secret_field in ("password", "webhookUrl"):
                            if not new_fields.get(secret_field) and old_fields.get(secret_field):
                                new_fields[secret_field] = old_fields[secret_field]
                except json.JSONDecodeError:
                    logger.warning(f"渠道旧配置解析失败，跳过空值保护: {channel_id}")
            config_json = json.dumps(channel_config, ensure_ascii=False)

            # 保存到系统配置，key=渠道ID，name=notification_channel
            success = SystemConfig.set(
                key=channel_id,
                value=config_json,
                description=f"{channel_id}通知配置",
                name="notification_channel",
            )

            if success:
                success_count += 1
                logger.info(f"保存渠道配置成功: {channel_id}")
            else:
                logger.error(f"保存渠道配置失败: {channel_id}")

        # 无论全部/部分成功都清通知服务配置缓存（60s TTL），
        # 否则保存后立刻真实发送会命中旧缓存，以为配置没保存上。
        # 函数内导入: 与下方 /test 端点一致, common.notifications 内部会延迟引用 settings 配置, 顶部导入存在循环依赖风险
        from common.notifications.service import notification_service

        notification_service.reload_config()

        if success_count == len(channels):
            # 刷新应用上下文配置
            from utils.config_manager import load_system_configs

            request.app.state.configs = load_system_configs()
            logger.info("所有通知渠道配置保存成功")
            return ApiResponse(code=0, message="保存通知渠道配置成功", data={"channels": channels})
        else:
            logger.warning(f"部分渠道配置保存失败: {success_count}/{len(channels)}")
            return ApiResponse(
                code=0,
                message=f"部分配置保存成功 ({success_count}/{len(channels)})",
                data={"channels": channels},
            )
    except Exception as e:
        logger.error(f"保存通知渠道配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@notification_router.post("/channels/validate", response_model=ApiResponse)
async def validate_notification_channels_endpoint(
    payload: dict[str, Any] = Body(default={"channels": []}),
    current_user: dict = Depends(get_current_user),
):
    """校验通知渠道可用性（启用/配置完整性/服务地址连通性）

    不发送任何真实消息，供前端在报警规则等场景的渠道下拉中
    置灰无效渠道并给出原因。
    """
    # 函数内导入: 与下方 /test 端点一致, common.notifications 内部会延迟引用 settings 配置, 顶部导入存在循环依赖风险
    from common.notifications.service import validate_notification_channels

    try:
        results = await validate_notification_channels(payload.get("channels") or [])
        return ApiResponse(code=0, message="校验完成", data={"results": results})
    except Exception as e:
        logger.error(f"校验通知渠道失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@notification_router.post("/test", response_model=ApiResponse)
async def test_notification(
    test_request: dict[str, Any] = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """测试通知渠道

    发送测试消息到指定的通知渠道。

    Args:
        request: FastAPI请求对象
        test_request: 测试请求，包含channel_id和配置信息

    Returns:
        ApiResponse: 包含测试结果的响应
    """
    from common.notifications import NotificationChannel, notification_service

    try:
        channel_id = test_request.get("channel_id")
        config = test_request.get("config", {})

        logger.info(f"测试通知渠道: {channel_id}")

        if not channel_id:
            return ApiResponse(code=400, message="缺少channel_id参数", data=None)

        # 将channel_id转换为NotificationChannel枚举
        channel_map = {
            "email": NotificationChannel.EMAIL,
            "wecom": NotificationChannel.WECOM,
            "feishu": NotificationChannel.FEISHU,
            "websocket": NotificationChannel.WEBSOCKET,
        }

        channel_type = channel_map.get(channel_id)
        if not channel_type:
            return ApiResponse(code=400, message=f"未知的通知渠道: {channel_id}", data=None)

        # ponytail: async def + await，避免 run_until_complete 死锁
        result = await notification_service.test_channel(channel_type, config or None)

        if result.get("success"):
            return ApiResponse(
                code=0,
                message=f"测试消息已成功发送到 {channel_id}",
                data={"channel_id": channel_id, "result": result},
            )
        else:
            return ApiResponse(
                code=500,
                message=f"测试发送失败: {result.get('error', '未知错误')}",
                data={"channel_id": channel_id, "error": result.get("error")},
            )

    except Exception as e:
        logger.error(f"测试通知渠道失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 创建交易所配置API路由子路由
exchange_router = APIRouter(prefix="/api/v1/exchange-configs", tags=["exchange-config"])


@exchange_router.get("/", response_model=ApiResponse)
def get_exchange_configs(
    current_user: dict = Depends(get_current_user),
):
    """获取所有交易所配置（扁平化存储）

    从扁平化存储中获取所有交易所配置，key格式为：exchange.{exchange_id}.{field}。

    Args:
        request: FastAPI请求对象

    Returns:
        ApiResponse: 包含交易所配置列表的响应
    """
    try:
        logger.info("获取交易所配置（扁平化存储）")

        # 使用扁平化存储方法获取所有交易所配置
        exchanges_data = SystemConfig.get_all_flattened_by_prefix("exchange")
        exchange_configs = []

        for exchange_id, config_data in exchanges_data.items():
            exchange_configs.append(
                {
                    "id": exchange_id,
                    "key": exchange_id,
                    "name": config_data.get("name", exchange_id),
                    "exchange_id": exchange_id,
                    "trading_mode": config_data.get("trading_mode", "spot"),
                    "quote_currency": config_data.get("quote_currency", "USDT"),
                    "commission_rate": config_data.get("commission_rate", 0.001),
                    # 凭证字段脱敏返回；前端留空保存时由 set_flattened 的空值保护保留旧值
                    "api_key": mask_config_value(
                        f"exchange.{exchange_id}.api_key", config_data.get("api_key", ""), name="exchange"
                    ),
                    "api_secret": mask_config_value(
                        f"exchange.{exchange_id}.api_secret", config_data.get("api_secret", ""), name="exchange"
                    ),
                    "proxy_enabled": config_data.get("proxy_enabled", False),
                    "proxy_url": config_data.get("proxy_url", ""),
                    "proxy_username": config_data.get("proxy_username", ""),
                    "proxy_password": mask_config_value(
                        f"exchange.{exchange_id}.proxy_password", config_data.get("proxy_password", ""), name="exchange"
                    ),
                    "is_enabled": config_data.get("is_enabled", False),
                    "is_default": config_data.get("is_default", False),
                }
            )

        return ApiResponse(
            code=0,
            message="获取交易所配置成功",
            data={"items": exchange_configs, "total": len(exchange_configs)},
        )
    except Exception as e:
        logger.error(f"获取交易所配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@exchange_router.post("/", response_model=ApiResponse)
def create_exchange_config(
    request: Request,
    config: dict[str, Any] = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """创建交易所配置（扁平化存储）

    将交易所配置以扁平化方式保存，key格式为：exchange.{exchange_id}.{field}。

    Args:
        request: FastAPI请求对象
        config: 交易所配置数据

    Returns:
        ApiResponse: 包含创建结果的响应
    """
    try:
        logger.info(f"创建交易所配置（扁平化存储）: {config.get('exchange_id')}")

        exchange_id = config.get("exchange_id")
        if not exchange_id:
            return ApiResponse(code=400, message="交易所ID不能为空", data=None)

        # 构建配置字典
        config_data = {
            "name": config.get("name", exchange_id),
            "trading_mode": config.get("trading_mode", "spot"),
            "quote_currency": config.get("quote_currency", "USDT"),
            "commission_rate": config.get("commission_rate", 0.001),
            "api_key": config.get("api_key", ""),
            "api_secret": config.get("api_secret", ""),
            "proxy_enabled": config.get("proxy_enabled", False),
            "proxy_url": config.get("proxy_url", ""),
            "proxy_username": config.get("proxy_username", ""),
            "proxy_password": config.get("proxy_password", ""),
            "is_enabled": config.get("is_enabled", False),
            "is_default": config.get("is_default", False),
        }

        # 使用扁平化存储方法保存配置
        prefix = f"exchange.{exchange_id}"
        success = SystemConfig.set_flattened(
            prefix=prefix,
            config_dict=config_data,
            name="exchange",
            description=f"{config.get('name', exchange_id)}交易所配置",
        )

        if success:
            # 刷新应用上下文配置（延迟导入避免与 config_manager 循环依赖）
            from utils.config_manager import load_system_configs

            request.app.state.configs = load_system_configs()
            logger.info(f"交易所配置创建成功: {exchange_id}")
            return ApiResponse(
                code=0,
                message="交易所配置创建成功",
                # 凭证字段不回显明文
                data={
                    "key": exchange_id,
                    "exchange_id": exchange_id,
                    **{
                        k: mask_config_value(f"{prefix}.{k}", v, name="exchange")
                        if k in ("api_key", "api_secret", "proxy_password")
                        else v
                        for k, v in config_data.items()
                    },
                },
            )
        else:
            logger.error(f"交易所配置创建失败: {exchange_id}")
            raise HTTPException(status_code=500, detail="创建配置失败")
    except Exception as e:
        logger.error(f"创建交易所配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@exchange_router.put("/{key}", response_model=ApiResponse)
def update_exchange_config(
    request: Request,
    key: str,
    config: dict[str, Any] = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """更新交易所配置（扁平化存储）

    以扁平化方式更新交易所配置。

    Args:
        request: FastAPI请求对象
        key: 交易所英文名称
        config: 交易所配置数据

    Returns:
        ApiResponse: 包含更新结果的响应
    """
    try:
        logger.info(f"更新交易所配置（扁平化存储）: {key}")

        # 构建配置字典
        config_data = {
            "name": config.get("name", key),
            "trading_mode": config.get("trading_mode", "spot"),
            "quote_currency": config.get("quote_currency", "USDT"),
            "commission_rate": config.get("commission_rate", 0.001),
            "api_key": config.get("api_key", ""),
            "api_secret": config.get("api_secret", ""),
            "proxy_enabled": config.get("proxy_enabled", False),
            "proxy_url": config.get("proxy_url", ""),
            "proxy_username": config.get("proxy_username", ""),
            "proxy_password": config.get("proxy_password", ""),
            "is_enabled": config.get("is_enabled", False),
            "is_default": config.get("is_default", False),
        }

        # 使用扁平化存储方法更新配置
        prefix = f"exchange.{key}"
        success = SystemConfig.set_flattened(
            prefix=prefix,
            config_dict=config_data,
            name="exchange",
            description=f"{config.get('name', key)}交易所配置",
        )

        if success:
            # 刷新应用上下文配置（延迟导入避免与 config_manager 循环依赖）
            from utils.config_manager import load_system_configs

            request.app.state.configs = load_system_configs()
            logger.info(f"交易所配置更新成功: {key}")
            return ApiResponse(
                code=0,
                message="交易所配置更新成功",
                # 凭证字段不回显明文
                data={
                    "key": key,
                    "exchange_id": key,
                    **{
                        k: mask_config_value(f"{prefix}.{k}", v, name="exchange")
                        if k in ("api_key", "api_secret", "proxy_password")
                        else v
                        for k, v in config_data.items()
                    },
                },
            )
        else:
            logger.error(f"交易所配置更新失败: {key}")
            raise HTTPException(status_code=500, detail="更新配置失败")
    except Exception as e:
        logger.error(f"更新交易所配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@exchange_router.delete("/{key}", response_model=ApiResponse)
def delete_exchange_config(
    request: Request,
    key: str,
    current_user: dict = Depends(get_current_user),
):
    """删除交易所配置（扁平化存储）

    删除指定交易所的所有扁平化配置记录。

    Args:
        request: FastAPI请求对象
        key: 交易所英文名称

    Returns:
        ApiResponse: 包含删除结果的响应
    """
    try:
        logger.info(f"删除交易所配置（扁平化存储）: {key}")

        # 使用扁平化存储方法删除配置
        prefix = f"exchange.{key}"
        success = SystemConfig.delete_flattened(prefix)

        if success:
            # 刷新应用上下文配置（延迟导入避免与 config_manager 循环依赖）
            from utils.config_manager import load_system_configs

            request.app.state.configs = load_system_configs()
            logger.info(f"交易所配置删除成功: {key}")
            return ApiResponse(code=0, message="交易所配置删除成功", data={"key": key})
        else:
            logger.error(f"交易所配置删除失败: {key}")
            raise HTTPException(status_code=500, detail="删除配置失败")
    except Exception as e:
        logger.error(f"删除交易所配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@exchange_router.get("/exchanges", response_model=ApiResponse)
def get_supported_exchanges(
    current_user: dict = Depends(get_current_user),
):
    """获取支持的交易所列表

    Returns:
        ApiResponse: 包含支持的交易所列表
    """
    try:
        exchanges = [
            {
                "id": "binance",
                "name": "币安",
                "description": "全球最大的加密货币交易所",
            },
            {"id": "okx", "name": "OKX", "description": "全球领先的数字资产交易平台"},
            {
                "id": "bybit",
                "name": "Bybit",
                "description": "全球领先的加密货币衍生品交易所",
            },
            {
                "id": "gate",
                "name": "Gate.io",
                "description": "全球领先的数字资产交易平台",
            },
            {
                "id": "kucoin",
                "name": "KuCoin",
                "description": "全球知名的加密货币交易所",
            },
            {
                "id": "bitget",
                "name": "Bitget",
                "description": "全球领先的加密货币交易平台",
            },
        ]

        return ApiResponse(code=0, message="获取支持的交易所列表成功", data={"exchanges": exchanges})
    except Exception as e:
        logger.error(f"获取支持的交易所列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 创建环境变量API路由子路由
env_var_router = APIRouter(prefix="/api/v1/env-vars", tags=["env-variables"])


@env_var_router.get("/", response_model=ApiResponse)
def get_env_variables(
    current_user: dict = Depends(get_current_user),
):
    """获取所有环境变量配置

    从系统配置中获取所有 name="env" 的环境变量配置

    Returns:
        ApiResponse: 包含环境变量列表的响应
    """
    try:
        logger.info("获取环境变量配置")

        all_configs = SystemConfig.get_all_with_details()
        env_vars = {}
        for key, config in all_configs.items():
            if config.get("name") == "env":
                # 双条件判定：用户显式标记或 key 命中敏感模式（如 *_PASSWORD/*_TOKEN）
                sensitive = bool(config.get("is_sensitive", False)) or is_sensitive_key(key, "env")
                env_vars[key] = {
                    "key": key,
                    "value": "" if sensitive else config.get("value", ""),
                    "description": config.get("description", ""),
                    "is_sensitive": sensitive,
                    "created_at": config.get("created_at"),
                    "updated_at": config.get("updated_at"),
                }

        items = list(env_vars.values())
        logger.info(f"成功获取环境变量配置，共 {len(items)} 项")

        return ApiResponse(
            code=0,
            message="获取环境变量配置成功",
            data={"items": items, "total": len(items)},
        )
    except Exception as e:
        logger.error(f"获取环境变量配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@env_var_router.post("/", response_model=ApiResponse)
def save_env_variables(request: Request, items: list[dict[str, Any]] = Body(...)):
    """批量保存环境变量配置

    接受环境变量列表，以 name="env" 存储到 system_config 表中

    Args:
        request: FastAPI请求对象
        items: 环境变量列表，每项包含 key, value, description, is_sensitive

    Returns:
        ApiResponse: 包含保存结果的响应
    """
    if is_guest_user(request):
        logger.warning("未认证用户尝试保存环境变量，已拦截")
        return ApiResponse(
            code=401,
            message="请先登录",
            data={"detail": "请登录后再修改环境变量配置"},
            timestamp=datetime.now(),
        )

    try:
        logger.info(f"批量保存环境变量配置，共 {len(items)} 项")

        batch_configs = []
        for item in items:
            batch_configs.append(
                {
                    "key": item.get("key", ""),
                    "value": str(item.get("value", "")),
                    "description": item.get("description", ""),
                    "name": "env",
                    "is_sensitive": item.get("is_sensitive", False),
                }
            )

        from utils.config_manager import load_system_configs

        updated_count = 0
        for config_item in batch_configs:
            key = config_item["key"]
            if not key:
                continue
            SystemConfig.set(
                key=key,
                value=config_item["value"],
                description=config_item["description"],
                name="env",
                is_sensitive=config_item.get("is_sensitive", False),
            )
            updated_count += 1

        request.app.state.configs = load_system_configs()
        logger.info(f"环境变量配置已保存: {updated_count}/{len(items)}")

        return ApiResponse(
            code=0,
            message="环境变量配置保存成功",
            data={"updated_count": updated_count},
        )
    except Exception as e:
        logger.error(f"保存环境变量配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@env_var_router.delete("/{key}", response_model=ApiResponse)
def delete_env_variable(
    request: Request,
    key: str = Path(..., description="要删除的环境变量键名"),
    current_user: dict = Depends(get_current_user),
):
    """删除指定环境变量配置

    Args:
        request: FastAPI请求对象
        key: 要删除的环境变量键名

    Returns:
        ApiResponse: 包含删除结果的响应
    """
    try:
        logger.info(f"删除环境变量: {key}")

        config = SystemConfig.get_with_details(key)
        if config and config.get("name") == "env":
            success = SystemConfig.delete(key)
            if success:
                from utils.config_manager import load_system_configs

                request.app.state.configs = load_system_configs()
                logger.info(f"环境变量已删除: {key}")
                return ApiResponse(code=0, message="环境变量删除成功", data={"key": key})

        return ApiResponse(code=1, message="环境变量不存在", data={"key": key})
    except Exception as e:
        logger.error(f"删除环境变量失败: key={key}, error={e}")
        raise HTTPException(status_code=500, detail=str(e))


# 注册子路由
router.include_router(auth_router)
router.include_router(config_router)
router.include_router(system_router)
router.include_router(notification_router)
router.include_router(exchange_router)
router.include_router(env_var_router)
