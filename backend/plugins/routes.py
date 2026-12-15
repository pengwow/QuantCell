import asyncio
import contextlib
import json
import mimetypes
import os
import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.sse import EventSourceResponse, format_sse_event
from pydantic import BaseModel

from common.schemas import ApiResponse
from utils.auth import authenticate_request, get_current_user
from utils.logger import LogType, get_logger
from utils.paths import get_persistent_dir

logger = get_logger(__name__, LogType.APPLICATION)

# 插件资源目录基准路径，与 plugin_manager.py 保持一致；桌面下重定向到持久数据目录
_PLUGIN_ASSETS_BASE = get_persistent_dir(
    "data/installed_plugins",
    Path(__file__).resolve().parent.parent / "data" / "installed_plugins",
)

router = APIRouter(
    prefix="/api/v1/plugins",
    tags=["plugins"],
    responses={
        404: {"description": "插件不存在"},
        503: {"description": "插件管理器不可用"},
    },
)

_event_queues: list[asyncio.Queue] = []
_SSE_QUEUE_MAXSIZE = 256  # 有界队列：慢消费者只丢事件，不撑爆内存

# ponytail: 插件名防路径遍历
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$", re.ASCII)
_MAX_UPLOAD_SIZE = 50 * 1024 * 1024  # 50 MB


class GitInstallRequest(BaseModel):
    url: str
    branch: str | None = None


def _get_plugin_manager(request: Request):
    pm = getattr(request.app.state, "plugin_manager", None)
    if pm is None:
        raise HTTPException(status_code=503, detail="插件管理器不可用")
    return pm


def broadcast_event(event_type: str, data: dict):
    for queue in _event_queues:
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait({"event": event_type, "data": data})


async def _sse_generator(queue: asyncio.Queue):
    while True:
        event = await queue.get()
        event_type = event.get("event", "message")
        data = json.dumps(event.get("data", {}), ensure_ascii=False)
        yield format_sse_event(event=event_type, data_str=data)


@router.get("/", response_model=ApiResponse)
async def list_plugins(request: Request):
    try:
        pm = _get_plugin_manager(request)
        plugins = pm.get_all_plugins_info()
        return ApiResponse(code=0, message="获取插件列表成功", data={"plugins": plugins})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取插件列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/events")
async def plugin_events(request: Request, token: str | None = Query(None)):
    # SSE 认证走 query token（EventSource 无法自带请求头）
    await authenticate_request(request, token=token)
    queue: asyncio.Queue = asyncio.Queue(maxsize=_SSE_QUEUE_MAXSIZE)
    _event_queues.append(queue)

    async def event_stream():
        try:
            async for chunk in _sse_generator(queue):
                yield chunk
        finally:
            # 客户端断开时框架取消生成器，finally 保证队列回收
            with contextlib.suppress(ValueError):
                _event_queues.remove(queue)

    return EventSourceResponse(
        event_stream(),
        headers={"X-Accel-Buffering": "no"},
    )


@router.get("/{name}", response_model=ApiResponse)
async def get_plugin(name: str, current_user: dict = Depends(get_current_user)):
    try:
        from plugins.plugin_store import PluginStore

        store = PluginStore()
        plugin = store.get_plugin(name)
        if plugin is None:
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        return ApiResponse(code=0, message="获取插件详情成功", data=plugin)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取插件详情失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/install/upload", response_model=ApiResponse)
async def install_plugin_upload(
    request: Request,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    try:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(content) > _MAX_UPLOAD_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"文件大小超过{_MAX_UPLOAD_SIZE // 1024 // 1024}MB限制",
            )

        suffix = ".zip"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        try:
            pm = _get_plugin_manager(request)
            success, msg = pm.install_from_zip(tmp_path)
            if not success:
                raise HTTPException(status_code=400, detail=msg)
            broadcast_event(
                "plugin_installed",
                {
                    "name": msg,
                    "status": "pending_restart",
                },
            )
            return ApiResponse(code=0, message="插件安装成功，重启后端服务后生效", data={"name": msg})
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"上传安装插件失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/install/git", response_model=ApiResponse)
async def install_plugin_git(
    request: Request,
    body: GitInstallRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        pm = _get_plugin_manager(request)
        success, msg = pm.install_from_git(body.url, body.branch)
        if not success:
            raise HTTPException(status_code=400, detail=msg)
        broadcast_event(
            "plugin_installed",
            {
                "name": msg,
                "status": "pending_restart",
            },
        )
        return ApiResponse(code=0, message="插件安装成功，重启后端服务后生效", data={"name": msg})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Git安装插件失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{name}", response_model=ApiResponse)
async def uninstall_plugin(request: Request, name: str, current_user: dict = Depends(get_current_user)):
    try:
        pm = _get_plugin_manager(request)
        result = pm.uninstall_plugin(name)
        if result is None:
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        broadcast_event(
            "plugin_uninstalled",
            {
                "name": name,
                "status": "uninstalled",
            },
        )
        return ApiResponse(code=0, message="插件卸载成功", data=result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"卸载插件失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{name}/enable", response_model=ApiResponse)
async def enable_plugin(request: Request, name: str, current_user: dict = Depends(get_current_user)):
    try:
        pm = _get_plugin_manager(request)
        result = pm.enable_plugin(name)
        if result is None:
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        broadcast_event(
            "plugin_loaded",
            {
                "name": name,
                "status": "pending_restart",
            },
        )
        return ApiResponse(code=0, message="插件已标记启用，重启后端服务后生效", data=result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"启用插件失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{name}/disable", response_model=ApiResponse)
async def disable_plugin(request: Request, name: str, current_user: dict = Depends(get_current_user)):
    try:
        pm = _get_plugin_manager(request)
        result = pm.disable_plugin(name)
        if result is None:
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        broadcast_event(
            "plugin_unloaded",
            {
                "name": name,
                "status": "disabled",
            },
        )
        return ApiResponse(code=0, message="插件禁用成功", data=result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"禁用插件失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _resolve_plugin_asset(name: str, path: str) -> Path | None:
    """把插件资产相对路径解析为基目录内的真实文件。

    pathlib 拼接时若右操作数是绝对路径会直接丢弃基目录，且 ``..`` 与符号链接
    都可能越出插件目录，因此必须在 resolve 后做包含校验，不能只做字符串检查。
    两个合法根：持久化安装目录、框架自带插件目录。
    """
    if not _SAFE_NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="插件名称不合法")

    relative = Path(path)
    if relative.is_absolute():
        raise HTTPException(status_code=400, detail="资源路径不合法")

    bases = (
        _PLUGIN_ASSETS_BASE,
        Path(__file__).resolve().parent.parent / "plugins",
    )
    for base in bases:
        # 旧路径结构：<base>/<name>/frontend/dist/<path>
        root = (base / name / "frontend" / "dist").resolve()
        candidate = (base / name / "frontend" / "dist" / relative).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    return None


@router.get("/{name}/assets/{path:path}")
async def serve_plugin_asset(name: str, path: str):
    # ponytail: 静态资源保持无认证——iframe/<script>/<link> 无法带请求头，
    # 加 query token 需要每个插件前端配合改 URL，收益不抵破坏面；资产本身非敏感
    try:
        plugin_dir = _resolve_plugin_asset(name, path)
        if plugin_dir is None:
            raise HTTPException(status_code=404, detail="资源文件不存在")

        content_type, _ = mimetypes.guess_type(str(plugin_dir))
        if not content_type:
            # 根据文件扩展名明确设置 MIME type
            ext = plugin_dir.suffix.lower()
            if ext == ".js":
                content_type = "application/javascript"
            elif ext == ".css":
                content_type = "text/css"
            elif ext == ".json":
                content_type = "application/json"
            elif ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"):
                content_type = f"image/{ext.lstrip('.')}"
            else:
                content_type = "application/octet-stream"

        return FileResponse(
            path=str(plugin_dir),
            media_type=content_type,
            filename=plugin_dir.name,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取插件资源失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{name}/config", response_model=ApiResponse)
async def get_plugin_config(name: str, current_user: dict = Depends(get_current_user)):
    try:
        from plugins.plugin_store import PluginStore

        store = PluginStore()
        plugin = store.get_plugin(name)
        if plugin is None:
            raise HTTPException(status_code=404, detail=f"插件 {name} 不存在")
        config_schema = plugin.get("config_schema")
        return ApiResponse(code=0, message="获取插件配置成功", data=config_schema)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取插件配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
