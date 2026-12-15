"""ModelRegistryService — axon_quant.registry wrapper."""

from __future__ import annotations

import glob
import json
import os
import threading
from datetime import datetime
from typing import Any

from services.oos_gate import OosGateError, check_oos_gate
from utils import get_data_dir
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# 训练产物与注册表共用同一目录(rl_service MODELS_DIR,与 get_data_dir 同锚点);
# 顶层只放 *.zip + .meta.json。必须走数据根目录解析:相对 "data" 在桌面
# sidecar(CWD=/ 只读)下 seed 直接 OSError [Errno 30],打包后启动即崩
# (2026-11-18 打包验证实录)
DEFAULT_MODELS_DIR = str(get_data_dir() / "models")

try:
    # 0.27.0 起官方入口：registro 是 PEP 810 懒加载子模块，首次属性访问才
    # 链接 Rust .so（内部等价于 _native.registry）。不再触碰私有 _native 路径。
    import axon_quant.registry as _registry_mod

    AVAILABLE = True
except ImportError:
    AVAILABLE = False

# Rust ModelRegistry 的 index 是纯内存(DashMap):registry.json 只写不读、
# 构造时不从磁盘恢复,即每次新建实例都是一张空注册表。若不共享实例,lifespan
# seed 完成后 API 路由每请求新建 svc 将看不到任何已注册模型,seed 形同虚设。
# 故按绝对 storage_path 缓存底层 Rust registry,让 seed / API / 测试共享同一 index。
# ponytail: 天花板 = 仅进程内共享、磁盘态不回填(跨进程仍各为空,依赖重启 seed
# 自愈);升级路径是 Rust ModelRegistry 支持从 registry.json 恢复 index 后移除缓存。
_registry_cache: dict[str, Any] = {}
_registry_cache_lock = threading.Lock()


def _get_shared_registry(storage_path: str) -> Any:
    """按 storage_path 取(或创建)共享的底层 Rust ModelRegistry 实例。"""
    key = os.path.abspath(storage_path)
    with _registry_cache_lock:
        registry = _registry_cache.get(key)
        if registry is None:
            persist_dir = os.path.join(storage_path, ".persist")
            os.makedirs(persist_dir, exist_ok=True)
            local_storage = _registry_mod.LocalStorage(storage_path)
            registry = _registry_mod.ModelRegistry(local_storage, persist_dir)
            _registry_cache[key] = registry
        return registry


#: 训练期 meta 的 unified 行透传字段(前端 UnifiedModelRow 契约,见 frontend/src/api/modelApi.ts)
_TRAINING_META_FIELDS = ("obs_mode", "obs_window", "obs_features", "data_type", "reward_terms", "transaction_cost")


def _read_sidecar_meta(zip_path: str | None) -> dict[str, Any]:
    """读 zip 旁车 `<zip>.meta.json`;缺失/损坏/非对象一律返回 {}。

    调用方把 {} 当作"没有训练期 meta"降级为缺省字段 —— 单行旁车坏掉不该让
    整个 unified 列表失败(与 oos_gate 读旁车的容错口径一致)。
    """
    if not zip_path:
        return {}
    try:
        with open(f"{zip_path}.meta.json", encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _training_meta_fields(sidecar: dict[str, Any], registry_meta: dict[str, Any]) -> dict[str, Any]:
    """提取 unified 行上的 7 个训练期字段;缺键 → None(前端渲染「—」)。

    磁盘旁车优先(训练产物真源,不受注册时间点快照影响),注册表 metadata 兜底
    (文件缺失行没有旁车;seed 注册时已把 meta 顶层键并入 metadata)。`oos` 依次
    回退 walk_forward.oos / walk_forward_oos(seed 裁剪后的键),再不行给 None。
    """
    meta = {**registry_meta, **sidecar}
    oos = meta.get("oos")
    if not isinstance(oos, dict):
        walk_forward = meta.get("walk_forward")
        oos = walk_forward.get("oos") if isinstance(walk_forward, dict) else None
    if not isinstance(oos, dict):
        oos = meta.get("walk_forward_oos")
    return {**{key: meta.get(key) for key in _TRAINING_META_FIELDS}, "oos": oos if isinstance(oos, dict) else None}


def seed_demo_models(count: int = 3, storage_path: str = DEFAULT_MODELS_DIR) -> list[str]:
    """把最近训练的 RL 模型产物幂等 seed 进模型注册表(开箱即用)。

    幂等策略:注册表非空即跳过。重启后 Rust 内存 index 归零(registry.json
    只写不读),此函数同时也是重启自愈入口——重新 register 时版本计数从
    1.0.0 起步,fs::copy 覆盖旧文件,无脏目录累积。

    Returns:
        本次实际注册的模型名列表;已跳过或无可 seed 产物时返回 []。
    """
    if not AVAILABLE:
        logger.warning("axon_quant.registry 不可用,跳过模型注册表 seed")
        return []
    try:
        svc = ModelRegistryService(storage_path=storage_path)
        if svc.list_models():
            return []
    except Exception:
        logger.warning("模型注册表不可用,跳过 seed", exc_info=True)
        return []

    candidates = sorted(
        glob.glob(os.path.join(storage_path, "*.zip")),
        key=os.path.getmtime,
        reverse=True,
    )
    registered: list[str] = []
    for zip_path in candidates:
        if len(registered) >= count:
            break
        meta_path = zip_path + ".meta.json"
        if not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            name = meta["model_id"]
            # walk-forward 只并入 OOS 汇总:folds 明细无消费方,不进注册表;
            # 其余(含 observation_stats)原样保留,作为模型卡的数据源
            walk_forward = meta.get("walk_forward")
            wf_aggregate = walk_forward.get("aggregate") if isinstance(walk_forward, dict) else None
            wf_oos = walk_forward.get("oos") if isinstance(walk_forward, dict) else None
            card_meta = {k: v for k, v in meta.items() if k != "walk_forward"}
            svc.register_model(
                name=name,
                model_path=zip_path,
                metadata={
                    **card_meta,
                    "feature_count": len(meta.get("features", [])),
                    "walk_forward_aggregate": wf_aggregate,
                    # 本轮 OOS 报告(小字典):promote 门槛可从注册表侧读取,
                    # 同时不影响 folds 明细不落注册表的既有裁剪
                    "walk_forward_oos": wf_oos,
                },
            )
            registered.append(name)
        except (OSError, ValueError, KeyError):
            logger.warning("跳过无法解析的模型产物: %s", zip_path, exc_info=True)

    # 第一个示例晋升为 Production,页面状态列可呈现完整生命周期
    if registered:
        # seed 是启动自愈/开箱即用路径,不能因历史 OOS 连续不达标把启动流程卡死;
        # 正式晋升(action=promote)仍走默认开启的 OOS 门槛
        svc.promote_to_production(registered[0], enforce_oos_gate=False)
        logger.info("模型注册表 seed 完成: %s", registered)
    return registered


class ModelRegistryService:
    """Model registry service wrapping axon_quant ModelRegistry."""

    def __init__(self, storage_path: str | None = None):
        if not AVAILABLE:
            msg = "axon_quant.registry not available"
            raise RuntimeError(msg)
        storage_path = storage_path or DEFAULT_MODELS_DIR
        # 底层 registry 进程内按路径共享,理由见模块级 _registry_cache 注释
        self._registry = _get_shared_registry(storage_path)
        # get_artifact_path 的路径逃逸校验需要拿它做 realpath 前缀比对
        self._storage_path = storage_path

    def register_model(
        self,
        name: str,
        model_path: str,
        metadata: dict[str, Any] | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> str:
        """Register a model and return its ID."""
        desc = json.dumps({"metadata": metadata or {}, "metrics": metrics or {}})
        result = self._registry.register(name, model_path, desc)
        return result["version"]

    def _get_any(self, model_id: str) -> dict[str, Any] | None:
        """最新记录:优先 production,否则取 get_latest(最新一条、不限 stage)。

        为什么两段查询:Rust 侧只有 get_production(仅晋升记录)与 get_latest
        (最新记录不限 stage)两个查询口,没有"任意 stage 详情"接口;未晋升
        模型(注册后 stage=staging)只能靠 get_latest 兜底。异常一律吞成
        None,与 get_model 的容错风格一致,上层只关心有或没有。
        """
        for getter in (self._registry.get_production, self._registry.get_latest):
            try:
                return getter(model_id)
            except Exception:
                continue
        return None

    def list_models(self) -> list[dict[str, Any]]:
        """List all registered models with full contract.

        Rust list_models() 只返回模型名,version/metrics/stage 需逐条回查:
        优先 production 记录,无 production 时用 get_latest 兜底 —— 未晋升行
        因此也能展示真实版本、指标与 staging 状态,而非 development 空占位。
        """
        rows: list[dict[str, Any]] = []
        for name in self._registry.list_models():
            record = self._get_any(name)
            metrics: dict[str, Any] = {}
            version = ""
            stage = "development"
            if record:
                version = record.get("version", "")
                stage = record.get("stage", "development")
                try:
                    metrics = json.loads(record.get("description", "{}")).get("metrics", {})
                except (TypeError, ValueError):
                    metrics = {}
            rows.append(
                {
                    "id": name,
                    "name": name,
                    "version": version,
                    "stage": stage,
                    "metrics": metrics,
                }
            )
        return rows

    def list_unified_models(self) -> list[dict[str, Any]]:
        """统一模型表:「文件 = 唯一事实」的全量视图。

        join 锚点:Rust register 会把 artifact 复制为 {name}/{version}/model.bin,
        记录的 storage_uri 并非源 zip 路径 —— 故优先 metadata.model_path 显式指向
        目录内 zip(统一页注册时写入),其次目录约定 {注册名}.zip(训练产物
        model_id == zip stem == seed/统一页注册名)。同一 zip 命中多条注册条目时
        取 metadata.created_at 最新一条(ISO 字符串字典序即时间序);条目盖不住的
        文件 → 未注册行,盖不住文件的条目 → 「文件缺失」行(注册表无 delete,
        孤立项保留可见)。

        行上另透传 7 个训练期字段(obs_mode/obs_window/obs_features/data_type/
        reward_terms/transaction_cost/oos),值取 zip 旁车 .meta.json,注册表
        metadata 兜底;缺键为 None,旁车损坏只影响本行。
        """
        files: dict[str, dict[str, Any]] = {}
        for f in glob.glob(os.path.join(self._storage_path, "*.zip")):
            st = os.stat(f)
            files[os.path.abspath(f)] = {
                "path": f,
                "size_mb": round(st.st_size / (1024 * 1024), 2),
                "created": st.st_ctime,
            }

        # zip abspath -> (created_at 排序键, 行数据);重复命中保留 created_at 更新的条目
        best: dict[str, tuple[str, dict[str, Any]]] = {}
        missing: list[dict[str, Any]] = []
        for name in self._registry.list_models():
            record = self._get_any(name)
            if not record:
                continue
            try:
                desc = json.loads(record.get("description", "{}"))
            except (TypeError, ValueError):
                desc = {}
            meta = desc.get("metadata")
            meta = meta if isinstance(meta, dict) else {}
            entry: dict[str, Any] = {
                "file_name": "",
                "path": None,
                "size_mb": None,
                "created": None,
                "algorithm": self._infer_algorithm(meta, name),
                "registered": True,
                "model_id": name,
                "version": record.get("version", ""),
                "stage": record.get("stage", ""),
                "metrics": desc.get("metrics", {}) or {},
            }
            created_iso = str(meta.get("created_at") or "")
            candidates: list[str] = []
            source_path = meta.get("model_path")
            if source_path:
                candidates.append(os.path.abspath(str(source_path)))
            candidates.append(os.path.abspath(os.path.join(self._storage_path, f"{name}.zip")))
            zip_key = next((c for c in candidates if c in files), None)
            if zip_key is None:
                # 文件缺失行:路径尽力回显(来源路径 or 目录约定路径),时间回退条目 created_at
                entry["path"] = str(source_path) if source_path else os.path.join(self._storage_path, f"{name}.zip")
                entry["file_name"] = os.path.basename(entry["path"])
                entry.update(_training_meta_fields({}, meta))
                if created_iso:
                    try:
                        entry["created"] = datetime.fromisoformat(created_iso).timestamp()
                    except ValueError:
                        pass
                missing.append(entry)
                continue
            if zip_key not in best or created_iso > best[zip_key][0]:
                f = files[zip_key]
                entry.update(path=f["path"], size_mb=f["size_mb"], created=f["created"])
                entry["file_name"] = os.path.basename(f["path"])
                entry.update(_training_meta_fields(_read_sidecar_meta(f["path"]), meta))
                best[zip_key] = (created_iso, entry)

        rows = [entry for _, entry in best.values()]
        for abspath, f in files.items():
            if abspath in best:
                continue
            file_name = os.path.basename(f["path"])
            rows.append(
                {
                    "file_name": file_name,
                    "path": f["path"],
                    "size_mb": f["size_mb"],
                    "created": f["created"],
                    "algorithm": self._infer_algorithm({}, file_name[: -len(".zip")]),
                    "registered": False,
                    "model_id": None,
                    "version": "",
                    "stage": "",
                    "metrics": {},
                    **_training_meta_fields(_read_sidecar_meta(f["path"]), {}),
                }
            )
        rows.extend(missing)
        rows.sort(key=lambda r: (r["created"] is not None, r["created"] or 0), reverse=True)
        return rows

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        """Get production model by name."""
        try:
            return self._registry.get_production(model_id)
        except Exception:
            return None

    def get_model_detail(self, model_id: str) -> dict[str, Any] | None:
        """模型详情(模型卡);优先 production,未晋升模型用最新记录兜底。

        模型卡扩展字段全部从注册时并入的 metadata 聚合,旧数据缺字段时
        以占位值展示,不报错、不做历史迁移。stage 透传 Rust 记录里的真实值
        (production/staging),不再强制 production。
        """
        record = self._get_any(model_id)
        if not record:
            return None
        try:
            desc = json.loads(record.get("description", "{}"))
        # description 是注册时写入的 JSON 字符串,损坏不应导致 500
        except (TypeError, ValueError):
            desc = {}
        meta = desc.get("metadata", {})
        if not isinstance(meta, dict):
            # description 结构异常(metadata 不是对象)按空处理
            meta = {}
        return {
            "name": record.get("name", model_id),
            "version": record.get("version", ""),
            "stage": record.get("stage", ""),
            "metadata": meta,
            "metrics": desc.get("metrics", {}),
            "artifact_size_bytes": record.get("artifact_size_bytes", 0),
            "artifact_hash": record.get("artifact_hash", ""),
            "storage_uri": record.get("storage_uri", ""),
            "algorithm": self._infer_algorithm(meta, record.get("name", model_id)),
            "trained_at": meta.get("created_at") or self._artifact_mtime_iso(model_id),
            "spec_version": meta.get("spec_version", "-"),
            "window_size": meta.get("window_size", "-"),
            "features": self._normalize_features(meta.get("features")),
            "observation_stats_present": bool(meta.get("observation_stats")),
            "walk_forward": meta.get("walk_forward_aggregate") or {},
        }

    @staticmethod
    def _infer_algorithm(meta: dict[str, Any], model_name: str) -> str:
        """算法取值:metadata.algorithm 优先;旧数据无该字段时从 seed 命名
        `<name>_<algo>_<unixts>` 中段兜底,尾段必须是纯数字时间戳,避免
        rl_model_a 这类普通名误判出 "model"。
        ponytail: 升级路径是训练必写 metadata.algorithm 后删除此兜底。"""
        algo = meta.get("algorithm")
        if algo:
            return str(algo)
        parts = model_name.rsplit("_", 2)
        if len(parts) == 3 and parts[2].isdigit():
            return parts[1]
        return "-"

    def _artifact_mtime_iso(self, model_id: str) -> str:
        """trained_at 兜底:artifact 落盘 mtime 转 ISO 8601 毫秒时间串。
        created_at 未记录时,register 的 fs::copy 落盘时间≈训练完成时间;
        allow_unpromoted 使未晋升模型(get_latest 记录)同样算得出 trained_at。
        取不到返回占位。"""
        path = self.get_artifact_path(model_id, allow_unpromoted=True)
        if not path:
            return "-"
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return "-"
        return datetime.fromtimestamp(mtime).astimezone().isoformat(timespec="milliseconds")

    @staticmethod
    def _normalize_features(raw: Any) -> list[dict[str, Any]]:
        """meta 的 features 归一为展示结构;缺 name/source 的元素跳过。"""
        result: list[dict[str, Any]] = []
        for item in raw or []:
            if not isinstance(item, dict) or "name" not in item or "source" not in item:
                continue
            source = item["source"]
            if isinstance(source, dict) and source:
                # {"PriceField": "close"} → "PriceField:close"
                key, value = next(iter(source.items()))
                source_display = f"{key}:{value}"
            else:
                source_display = str(source)
            result.append(
                {
                    "name": item["name"],
                    "source_display": source_display,
                    "normalizer": item.get("normalizer"),
                    "clip_range": item.get("clip_range"),
                }
            )
        return result

    def get_artifact_path(self, model_id: str, *, allow_unpromoted: bool = False) -> str | None:
        """取 artifact 的本地路径;路径逃逸或文件缺失时返回 None。

        默认只认 production 记录 —— 下载端点"无生产版本 → 404"的语义与前端
        下载入口(仅 production 行渲染)都依赖这一点;allow_unpromoted=True
        时用 get_latest 兜底,供未晋升模型的详情(如 trained_at mtime)使用。
        """
        record = self._get_any(model_id) if allow_unpromoted else self.get_model(model_id)
        if not record:
            return None
        uri = record.get("storage_uri", "")
        if not uri:
            return None
        # Rust 侧 storage_uri 是相对 storage_path 的相对路径(如 name/1.0.0/model.bin),
        # 必须先拼回 storage_path 再 realpath 才能与 base 同基比较(os.path.join
        # 遇到绝对路径时直接使用绝对路径,故 storage_uri 为绝对路径时行为不变);
        # 只放行 storage_path 内的路径,防 storage_uri 被改后变成任意文件下载;
        # base + os.sep 前缀同时挡住同级目录(如 data/models-evil)的逃逸
        base = os.path.realpath(self._storage_path)
        real = os.path.realpath(os.path.join(self._storage_path, uri))
        if not real.startswith(base + os.sep) or not os.path.isfile(real):
            return None
        return real

    def promote_to_production(self, model_id: str, *, enforce_oos_gate: bool = True) -> bool:
        """Promote model to production.

        默认先过 OOS 门槛:最近 2 轮同族 walk-forward OOS 连续不达标时抛
        `OosGateError`(路由回 409)。`enforce_oos_gate=False` 只给内部
        bootstrap(seed)用,API 不暴露 bypass。

        ponytail: Rust 无 list_versions API,拿不到"最新版本",这里晋升首版
        1.0.0;已有 Production 时 no-op 返回 False(语义修正:晋升已有生产版
        本不是成功操作)。升级路径:Rust 增加版本列表 API 后改传最新 version。
        """
        names = self._registry.list_models()
        if model_id not in names:
            return False
        prod = None
        try:
            prod = self._registry.get_production(model_id)
        except Exception:
            prod = None
        if prod:
            return False
        if enforce_oos_gate:
            gate = check_oos_gate(model_id, self._storage_path)
            if gate["blocked"]:
                raise OosGateError(gate)
        self._registry.promote_to_production(model_id, "1.0.0")
        return True

    def unpromote_model(self, model_id: str) -> bool:
        """取消晋升:production 记录移回 staging。

        Rust 状态机无 production→staging 直连,unpromote 内部走
        archived→staging 两段流转;无 production 或模型不存在时返回 False
        (no-op,与 promote 的幂等语义一致)。底层调用抛 RuntimeError 时
        交给路由层转 503,与现有错误风格一致。
        """
        if model_id not in self._registry.list_models():
            return False
        if not self.get_model(model_id):
            return False
        self._registry.unpromote(model_id)
        return True
