#!/bin/sh
# QuantCell 容器入口：先把库建全，再用 CLI 入口起服务。
#
# 必须走 `python main.py` 而不是 `uvicorn main:app`：
#   - main.py 的 main() 才会跑 init_db()（create_all + 命令式迁移）
#   - init_db.py 额外补 thinking_chains / strategy_history（create_all 覆盖不到的独立 Base）
set -eu

cd /app/backend

: "${QC_BACKEND_PORT:=8000}"
: "${QUANTCELL_DATA_DIR:=/data}"

mkdir -p "$QUANTCELL_DATA_DIR" "$QUANTCELL_DATA_DIR/logs" "${MPLCONFIGDIR:-$QUANTCELL_DATA_DIR/mpl-cache}"

# config.toml 由 docker-install.sh 生成并只读挂载。缺失时后续仍能起，但 JWT 密钥是
# 进程内临时值（重启即失效），所以这里明确告警而不是静默继续。
if [ ! -r /app/backend/config.toml ]; then
    echo "[entrypoint] 警告: /app/backend/config.toml 不存在或不可读，JWT 将使用临时密钥（重启后所有 token 失效）。" >&2
    echo "[entrypoint] 请用 scripts/docker-install.sh init 生成配置，或挂载自备的 config.toml。" >&2
fi

echo "[entrypoint] 初始化数据库 …"
python init_db.py

echo "[entrypoint] 启动服务 0.0.0.0:${QC_BACKEND_PORT}"
exec python main.py --host 0.0.0.0 --port "${QC_BACKEND_PORT}"
