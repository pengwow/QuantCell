"""
应用配置统一入口（pydantic-settings）

管理所有环境级配置项，支持 .env 文件与环境变量覆盖。
main.py 及生命周期模块统一从这里读取配置，避免散落 os.environ 调用。

使用示例：
    from config.settings import get_settings

    settings = get_settings()
    print(settings.log_level, settings.cors_origin_list)
"""

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用全局配置

    环境变量名称对应字段名（大小写不敏感），例如：
    - LOG_LEVEL   -> log_level
    - CORS_ORIGINS -> cors_origins
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "QuantCell API"
    # 版本说明：根目录 VERSION 是全仓应用版本唯一事实源（scripts/sync_version.py 同步
    # backend/pyproject*.toml 与 desktop/src-tauri/Cargo.toml，`make version` 一键操作；
    # 前端与 Tauri 分别靠 vite 构建期注入、Cargo.toml 回退，不再各存一份）。
    # 这里的 default="dev" 是开发运行时兜底（插件兼容校验对 dev 跳过版本比较），不随
    # VERSION 文件同步；桌面端由 tauri 壳 spawn sidecar 时经 QUANTCELL_VERSION 注入真实版本。
    # 字段名与注入的变量名不一致，需显式 validation_alias 才能读到 QUANTCELL_VERSION；
    # 保留 APP_VERSION 使「环境变量名 = 字段名」的通用约定仍然成立
    app_version: str = Field(
        default="dev",
        validation_alias=AliasChoices("QUANTCELL_VERSION", "APP_VERSION"),
    )

    # 日志级别（uvicorn 与业务日志共用）；None 表示未显式配置，回退 config.toml
    log_level: str | None = None

    # CORS 允许来源，逗号分隔；生产环境通过环境变量覆盖
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://127.0.0.1:5173,http://127.0.0.1:5174"

    # 服务监听地址与端口（命令行参数优先，其次此配置）
    default_host: str = "localhost"
    default_port: int = 8000

    # 交易所网络代理（可选），例如 PROXY_URL=http://127.0.0.1:7897。
    # 供交易所连通性探测等出网请求使用；为空则直连。
    proxy_url: str | None = None

    # 作业池灰度开关（P0 横向扩展）：关闭时全部作业走原有线程路径。
    # 环境变量 QUANTCELL_JOB_POOL_ENABLED；None = 未设置，回退 config.toml [jobs].enabled。
    # 三态是必需的：默认 False 会让显式 false 无法覆盖 config.toml 的 true。
    job_pool_enabled: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("QUANTCELL_JOB_POOL_ENABLED", "JOB_POOL_ENABLED"),
    )

    # worker 绑核区间（如 "4-15" / "4,6,8"）；为空 = 不绑核。
    # 环境变量 QUANTCELL_JOB_CORES；未设置时回退 config.toml [jobs].cores
    job_cores: str | None = Field(
        default=None,
        validation_alias=AliasChoices("QUANTCELL_JOB_CORES", "JOB_CORES"),
    )

    # RL 训练并发上限（按显存配额排队）；None = 回退 config.toml [jobs].rl_max_workers，默认 1。
    # 环境变量 QUANTCELL_JOB_RL_MAX_WORKERS
    job_rl_max_workers: int | None = Field(
        default=None,
        validation_alias=AliasChoices("QUANTCELL_JOB_RL_MAX_WORKERS", "JOB_RL_MAX_WORKERS"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取应用配置单例（进程内缓存）"""
    return Settings()


def get_cors_origin_list() -> list[str]:
    """解析 CORS_ORIGINS 为来源列表（逗号分隔，自动忽略空白项）"""
    return [o.strip() for o in get_settings().cors_origins.split(",") if o.strip()]
