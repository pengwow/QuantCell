# syntax=docker/dockerfile:1.7
#
# QuantCell Web 部署镜像（多阶段）。
#
# 构建上下文 = 仓库根目录（前端构建要读根 VERSION，后端要读 backend/uv.lock）。
#   docker build -f docker/Dockerfile --target backend -t quantcell-backend .
#   docker build -f docker/Dockerfile --target web     -t quantcell-web .
#
# 引擎安装策略：默认从 PyPI 装 axon-quant==0.30.0（显式 --index-url，避免私有镜像源缺包）；
# 若 docker/wheels/ 下存在 wheel，则优先用本地 wheel（离线/带增量提交的构建）。
#
# 体积说明：默认 full（含 torch/stable-baselines3 的 CUDA 传递依赖，约 6.2GB venv）。
# 需要瘦身时另开变更把 torch 钉到 CPU 源，这里不做默认瘦身。

ARG PYTHON_IMAGE=python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
ARG NGINX_IMAGE=nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10

# ---------------------------------------------------------------------------
# 前端构建：bun 装依赖，tsc -b + vite build 产出 dist
# ---------------------------------------------------------------------------
FROM oven/bun:1.2-alpine AS fe-build

# bun 镜像里 JS 可执行文件（tsc / vite）的 shebang 需要真实 node
RUN apk add --no-cache nodejs

ENV NODE_OPTIONS=--max-old-space-size=4096

WORKDIR /src/frontend
COPY frontend/package.json frontend/bun.lock ./
RUN bun install --frozen-lockfile

COPY frontend/ ./
# vite.config.ts 读 ../VERSION（全仓版本唯一事实源），缺了会静默回退
COPY VERSION /src/VERSION
COPY i18n /src/i18n
RUN bun run build

# ---------------------------------------------------------------------------
# 后端依赖：uv 按 uv.lock 安装；引擎单独最后装
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS py-deps

COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /uvx /usr/local/bin/

# UV_PYTHON_DOWNLOADS=0：用镜像自带 CPython 3.15，不让 uv 去下 standalone 构建
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app/backend
# 先只拷依赖清单，命中缓存层
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./

# backend/pyproject.toml 里有 [tool.uv.sources] axon-quant = { path = "../../axon_quant" }，
# 单仓上下文里该路径不存在，--no-install-package 把它从安装计划里摘掉（实测可行）；
# --inexact 保证后续 sync 不会把手工安装的引擎包当成多余包卸载。
RUN uv sync --frozen --no-dev --no-install-project \
      --no-install-package axon-quant --inexact

ARG ENGINE_SOURCE=pypi
ARG ENGINE_VERSION=0.30.0
ARG ENGINE_INDEX_URL=https://pypi.org/simple
COPY docker/wheels/ /wheels/
RUN if ls /wheels/*.whl >/dev/null 2>&1; then \
      echo "engine: 使用本地 wheel"; \
      uv pip install --no-deps /wheels/*.whl; \
    else \
      echo "engine: 从 ${ENGINE_INDEX_URL} 安装 axon-quant==${ENGINE_VERSION}"; \
      uv pip install --no-deps --index-url "${ENGINE_INDEX_URL}" "axon-quant==${ENGINE_VERSION}"; \
    fi

# ---------------------------------------------------------------------------
# 后端运行镜像
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS backend

# tini 收僵尸+转发信号；libgomp1 是 numpy/scipy/torch 的 OpenMP 运行库
# bubblewrap：指标沙箱在 Linux 上 fail-closed（缺 bwrap 时指标分析/预览直接 400），
# 与 desktop 的 deb 依赖（tauri.conf.json 的 "bubblewrap"）同一份口径
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini libgomp1 ca-certificates bubblewrap \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 10001 --user-group --create-home --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /data \
             /app/backend/data/installed_plugins \
             /app/backend/logs \
             /app/backend/strategies \
             /app/i18n \
 && chown -R 10001:10001 /data /app

WORKDIR /app/backend

COPY --from=py-deps --chown=10001:10001 /app/backend/.venv /app/backend/.venv
COPY --chown=10001:10001 backend/ /app/backend/
# backend/i18n/utils.py 用 Path(__file__).parents[2] 定位 PROJECT_ROOT/i18n
COPY --chown=10001:10001 i18n/ /app/i18n/
COPY --chown=10001:10001 docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh

ENV PATH=/app/backend/.venv/bin:$PATH \
    VIRTUAL_ENV=/app/backend/.venv \
    QUANTCELL_DATA_DIR=/data \
    PORT_CONFIG_PATH=/data/port_config.json \
    MPLCONFIGDIR=/data/mpl-cache \
    HOME=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_ENV=production \
    TZ=Asia/Shanghai \
    QC_BACKEND_PORT=8000

USER 10001:10001
EXPOSE 8000

STOPSIGNAL SIGTERM

# readiness 用 /api/v1/system/health（会真查库，且在认证白名单里）；/health 恒 200 只算 liveness
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import json,os,sys,urllib.request as u;d=json.load(u.urlopen('http://127.0.0.1:%s/api/v1/system/health' % os.environ.get('QC_BACKEND_PORT','8000'),timeout=4));sys.exit(0 if d.get('code')==0 else 1)"

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]

# ---------------------------------------------------------------------------
# 前端静态站点（nginx，非 root 运行）
# ---------------------------------------------------------------------------
FROM ${NGINX_IMAGE} AS web

# 官方镜像的 master 默认以 root 起；这里改成 nginx 用户运行、pid/临时目录搬到 /tmp
RUN sed -i 's#^pid .*#pid /tmp/nginx.pid;#' /etc/nginx/nginx.conf \
 && chown -R nginx:nginx /var/cache/nginx /usr/share/nginx/html

COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=fe-build /src/frontend/dist /usr/share/nginx/html

USER nginx
EXPOSE 8080
STOPSIGNAL SIGQUIT

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
