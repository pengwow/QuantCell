#!/usr/bin/env bash
# QuantCell Docker 一键安装 / 运维脚本。
#
#   ./scripts/docker-install.sh init        # 生成 .env + config.toml，构建并启动，引导管理员
#   ./scripts/docker-install.sh status      # 容器与健康状态
#   ./scripts/docker-install.sh logs        # 跟随日志
#   ./scripts/docker-install.sh backup      # sqlite backup API 备份 DB + 配置 + 策略
#   ./scripts/docker-install.sh restore F   # 从备份归档恢复（停止->解包->校验->启动）
#   ./scripts/docker-install.sh upgrade     # 先备份再重建镜像并滚动重启
#   ./scripts/docker-install.sh uninstall [--purge] [--yes]
#
# 说明：JWT 密钥只能通过 backend/config.toml 提供（后端没有 env 覆盖），
# 所以这里生成 config/config.toml 并只读挂载，而不是写进 .env。

set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
CONFIG_DIR="$PROJECT_DIR/config"
CONFIG_FILE="$CONFIG_DIR/config.toml"
ENV_FILE="$PROJECT_DIR/.env"
BACKUP_DIR="$PROJECT_DIR/backups"

if [ -t 1 ]; then
    RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''
fi

log()   { printf '%s[INFO]%s %s\n' "$BLUE" "$NC" "$*"; }
ok()    { printf '%s[ OK ]%s %s\n' "$GREEN" "$NC" "$*"; }
warn()  { printf '%s[WARN]%s %s\n' "$YELLOW" "$NC" "$*" >&2; }
die()   { printf '%s[FAIL]%s %s\n' "$RED" "$NC" "$*" >&2; exit 1; }

dc() { docker compose -f "$PROJECT_DIR/compose.yaml" --project-directory "$PROJECT_DIR" "$@"; }

random_hex() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }

load_env() {
    if [ -f "$ENV_FILE" ]; then
        set -a
        # shellcheck disable=SC1090
        . "$ENV_FILE"
        set +a
    fi
    : "${QC_HTTP_PORT:=8080}"
    : "${QC_BACKEND_PORT:=8000}"
    : "${QC_TIMEZONE:=Asia/Shanghai}"
    : "${QC_ADMIN_USER:=admin}"
    : "${QC_ADMIN_PASSWORD:=}"
    : "${QC_IMAGE_TAG:=local}"
    : "${QC_ENGINE_SOURCE:=pypi}"
    : "${QC_LIVE_TRADING:=true}"
    : "${QC_ALLOW_REGISTRATION:=false}"
}

preflight() {
    command -v docker >/dev/null 2>&1 || die "未找到 docker，请先安装 Docker Engine / Docker Desktop"
    docker info >/dev/null 2>&1 || die "Docker daemon 不可用（Linux 需要启动 dockerd，或把当前用户加入 docker 组）"
    docker compose version >/dev/null 2>&1 || die "需要 Docker Compose v2（docker compose 子命令）"

    local avail_kb
    avail_kb=$(df -Pk "$PROJECT_DIR" | awk 'NR==2 {print $4}')
    if [ -n "${avail_kb:-}" ] && [ "$avail_kb" -lt 15728640 ]; then
        warn "磁盘剩余 $((avail_kb / 1024)) MB，全量镜像（含 CUDA 依赖）需要 15GB 以上，构建可能失败"
    fi

    if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":${QC_HTTP_PORT} "; then
        die "端口 ${QC_HTTP_PORT} 已被占用（改 .env 里的 QC_HTTP_PORT）"
    fi
}

write_env() {
    if [ -f "$ENV_FILE" ]; then
        load_env
        log ".env 已存在，沿用现有配置"
    else
        QC_ADMIN_PASSWORD="$(random_hex 12)"
        {
            echo "# 由 scripts/docker-install.sh 生成（含管理员初始密码），勿提交"
            echo "QC_HTTP_PORT=${QC_HTTP_PORT}"
            echo "QC_BACKEND_PORT=${QC_BACKEND_PORT}"
            echo "QC_TIMEZONE=${QC_TIMEZONE}"
            echo "QC_ADMIN_USER=${QC_ADMIN_USER}"
            echo "QC_ADMIN_PASSWORD=${QC_ADMIN_PASSWORD}"
            echo "QC_IMAGE_TAG=${QC_IMAGE_TAG}"
            echo "QC_ENGINE_SOURCE=${QC_ENGINE_SOURCE}"
            echo "QC_LIVE_TRADING=${QC_LIVE_TRADING}"
            echo "QC_ALLOW_REGISTRATION=${QC_ALLOW_REGISTRATION}"
        } > "$ENV_FILE"
        chmod 0600 "$ENV_FILE"
        load_env
        ok "已生成 $ENV_FILE（管理员密码见该文件）"
    fi
}

# 生成后端配置：JWT 密钥 + 安全开关。allow_register 先开，引导完管理员再关。
write_config() {
    local allow_register="$1"
    mkdir -p "$CONFIG_DIR"
    chmod 0755 "$CONFIG_DIR"
    cat > "$CONFIG_FILE" <<EOF
# 由 scripts/docker-install.sh 生成。含 JWT 密钥，已被 .gitignore 忽略，勿提交。
# 后端只从本文件读 secret_key（没有环境变量覆盖），容器内以只读方式挂载。
[app]
secret_key = "$(random_hex 32)"

[security]
# APP_ENV=production 时认证始终强制校验，本开关仅表达"配置意图"
auth_enabled = true
allow_register = ${allow_register}
EOF
    chmod 0644 "$CONFIG_FILE"
}

ensure_config() {
    if [ -f "$CONFIG_FILE" ]; then
        log "config/config.toml 已存在，沿用现有 JWT 密钥"
        return
    fi
    write_config true
    ok "已生成 $CONFIG_FILE（新 JWT 密钥）"
}

set_register_flag() {
    local value="$1"
    [ -f "$CONFIG_FILE" ] || return 0
    sed "s|^allow_register = .*|allow_register = ${value}|" "$CONFIG_FILE" > "$CONFIG_FILE.tmp"
    mv "$CONFIG_FILE.tmp" "$CONFIG_FILE"
    chmod 0644 "$CONFIG_FILE"
}

container_id() { dc ps -q "$1" 2>/dev/null | head -1 || true; }

service_health() {
    local cid
    cid="$(container_id "$1")"
    [ -n "$cid" ] || { echo "missing"; return; }
    docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || echo "unknown"
}

container_health() { service_health backend; }

# 等待后端 readiness（/api/v1/system/health 会真查库；/health 恒 200 不算数）
wait_backend_healthy() {
    local timeout="${1:-360}" elapsed=0 state
    while [ "$elapsed" -lt "$timeout" ]; do
        state="$(container_health)"
        case "$state" in
            healthy) ok "后端就绪（${elapsed}s）"; return 0 ;;
            unhealthy) warn "后端 unhealthy（${elapsed}s）"; return 1 ;;
        esac
        sleep 3
        elapsed=$((elapsed + 3))
    done
    warn "等待后端就绪超时（${timeout}s），当前状态：$(container_health)"
    return 1
}

in_backend_python() {
    dc exec -T backend python - "$@"
}

# 引导管理员：注册接口返回 HTTP 200，业务码在 body.code（0=成功，409=已存在）
bootstrap_admin() {
    local out
    if out="$(in_backend_python "$QC_ADMIN_USER" "$QC_ADMIN_PASSWORD" <<'PY'
import json, os, sys, urllib.error, urllib.request

user, pwd = sys.argv[1], sys.argv[2]
port = os.environ.get("QC_BACKEND_PORT", "8000")
req = urllib.request.Request(
    "http://127.0.0.1:%s/api/v1/auth/register" % port,
    data=json.dumps({"username": user, "password": pwd}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    body = json.load(urllib.request.urlopen(req, timeout=15))
except urllib.error.HTTPError as exc:
    body = {"code": -1, "message": "HTTP %s" % exc.code}
except Exception as exc:  # noqa: BLE001 - 引导阶段只关心结果
    body = {"code": -1, "message": str(exc)}
print(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
PY
    )"; then
        case "$out" in
            *'"code":0'*)   ok "已创建管理员 ${QC_ADMIN_USER}" ;;
            *'"code":409'*) log "管理员 ${QC_ADMIN_USER} 已存在，跳过创建" ;;
            *)              warn "管理员创建未成功：${out}" ;;
        esac
    else
        warn "管理员创建失败（容器内请求异常），稍后可用 docker compose exec backend 手动重试"
    fi
}

verify_login() {
    if in_backend_python "$QC_ADMIN_USER" "$QC_ADMIN_PASSWORD" <<'PY'
import json, os, sys, urllib.error, urllib.request

user, pwd = sys.argv[1], sys.argv[2]
port = os.environ.get("QC_BACKEND_PORT", "8000")
req = urllib.request.Request(
    "http://127.0.0.1:%s/api/v1/auth/login" % port,
    data=json.dumps({"username": user, "password": pwd}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    body = json.load(urllib.request.urlopen(req, timeout=15))
except urllib.error.HTTPError as exc:
    sys.exit("login HTTP %s" % exc.code)
if body.get("code") != 0 or not body.get("data", {}).get("access_token"):
    sys.exit("login failed: %s" % body.get("message"))
PY
    then
        ok "管理员登录校验通过"
    else
        warn "管理员登录校验失败（密码可能已被修改过）"
    fi
}

print_urls() {
    ok "访问地址：http://localhost:${QC_HTTP_PORT}"
    log "管理员账号：${QC_ADMIN_USER}（密码见 ${ENV_FILE}）"
    log "数据目录：docker volume quantcell_qc-data（DB: /data/quantcell_sqlite.db）"
    log "备份目录：${BACKUP_DIR}"
}

cmd_init() {
    load_env
    preflight
    write_env
    ensure_config
    [ -n "$QC_ADMIN_PASSWORD" ] || die "QC_ADMIN_PASSWORD 为空，请检查 .env"

    log "构建镜像（全量约 6GB，首次构建时间较长）…"
    dc build
    log "启动服务 …"
    dc up -d
    wait_backend_healthy 600 || die "后端未就绪，查看日志：docker compose logs --tail=200 backend"

    bootstrap_admin
    if [ "$QC_ALLOW_REGISTRATION" != "true" ]; then
        log "关闭自助注册 …"
        set_register_flag false
        dc restart backend >/dev/null
        wait_backend_healthy 300 || die "重启后后端未就绪，查看日志：docker compose logs --tail=200 backend"
    fi
    verify_login
    print_urls
}

cmd_status() {
    load_env
    dc ps
    printf '\n'
    printf 'backend: %s\n' "$(service_health backend)"
    printf 'web:     %s\n' "$(service_health web)"
    printf 'URL:     http://localhost:%s\n' "$QC_HTTP_PORT"
}

cmd_logs() {
    load_env
    if [ "$#" -gt 0 ]; then
        dc logs -f --tail=200 "$1"
    else
        dc logs -f --tail=200
    fi
}

cmd_backup() {
    load_env
    mkdir -p "$BACKUP_DIR"
    chmod 0700 "$BACKUP_DIR"
    local ts archive
    ts="$(date +%Y%m%d-%H%M%S)"
    archive="$BACKUP_DIR/quantcell-${ts}.tar.gz"

    log "备份 SQLite（sqlite backup API，不停服）…"
    in_backend_python "$ts" <<'PY'
import pathlib, sqlite3, sys

ts = sys.argv[1]
snap_dir = pathlib.Path("/data/backups") / ("snapshot-" + ts)
snap_dir.mkdir(parents=True, exist_ok=True)
target = snap_dir / "quantcell_sqlite.db"
src = sqlite3.connect("/data/quantcell_sqlite.db")
dst = sqlite3.connect(str(target))
try:
    with dst:
        src.backup(dst)
finally:
    dst.close()
    src.close()
print("dumped:", target)
PY

    # 归档布局：quantcell_sqlite.db（恢复到 /data）、strategies/（恢复到 /data）、config.toml（恢复到 /app/backend）
    dc exec -T backend tar --ignore-failed-read -czf - \
        -C "/data/backups/snapshot-${ts}" quantcell_sqlite.db \
        -C /data strategies \
        -C /app/backend config.toml > "$archive"
    chmod 0600 "$archive"
    dc exec -T backend rm -rf "/data/backups/snapshot-${ts}"
    ok "备份完成：$archive（$(du -h "$archive" | cut -f1)）"
}

cmd_restore() {
    load_env
    local archive="${1:-}"
    [ -n "$archive" ] || die "用法：$0 restore <backups/xxx.tar.gz>"
    [ -f "$archive" ] || die "备份文件不存在：$archive"
    tar tzf "$archive" >/dev/null 2>&1 || die "不是有效的 tar.gz：$archive"
    archive="$(cd -- "$(dirname -- "$archive")" && pwd)/$(basename -- "$archive")"

    warn "恢复会覆盖当前数据卷与 config.toml，先停后端 …"
    dc stop backend >/dev/null

    # config.toml 在容器里是 ro 挂载，只能回宿主机写；DB 与 strategies 落在数据卷
    mkdir -p "$CONFIG_DIR"
    tar xzf "$archive" -C "$CONFIG_DIR" config.toml
    chmod 0644 "$CONFIG_FILE"

    dc run --rm --no-deps --user 0:0 --entrypoint sh \
        -v "$archive:/restore/backup.tar.gz:ro" backend -c \
        "tar xzf /restore/backup.tar.gz -C /data --exclude config.toml \
         && chown -R 10001:10001 /data"

    dc run --rm --no-deps --entrypoint python backend -c \
        "import sqlite3,sys; r=sqlite3.connect('/data/quantcell_sqlite.db').execute('PRAGMA integrity_check').fetchone()[0]; print('integrity_check:', r); sys.exit(0 if r=='ok' else 1)" \
        || die "备份归档的数据库完整性校验失败，未启动服务"

    dc up -d backend >/dev/null
    wait_backend_healthy 300 || die "恢复后后端未就绪，查看日志：docker compose logs --tail=200 backend"
    ok "恢复完成"
}

cmd_upgrade() {
    load_env
    cmd_backup
    log "重建镜像（--pull 拉取最新基础镜像）…"
    dc build --pull
    dc up -d
    if wait_backend_healthy 300; then
        ok "升级完成"
    else
        die "升级后后端未就绪。回滚：$0 restore ${BACKUP_DIR}/<最近的归档>"
    fi
}

cmd_uninstall() {
    load_env
    local purge=false assume_yes=false
    for arg in "$@"; do
        case "$arg" in
            --purge) purge=true ;;
            --yes|-y) assume_yes=true ;;
            *) die "未知参数：$arg" ;;
        esac
    done

    if [ "$purge" = true ]; then
        if [ "$assume_yes" != true ]; then
            printf '将删除容器、镜像卷（含数据库与行情数据）以及 .env/config.toml。继续？[y/N] '
            read -r reply
            case "$reply" in y|Y|yes|YES) ;; *) die "已取消" ;; esac
        fi
        dc down --volumes --remove-orphans
        rm -rf "$CONFIG_DIR" "$ENV_FILE"
        ok "已卸载并清除数据卷与本地配置（备份保留在 $BACKUP_DIR）"
    else
        dc down
        ok "已停止并移除容器；数据卷与配置保留，重新 ./scripts/docker-install.sh init 即可恢复使用"
    fi
}

usage() {
    sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

main() {
    local cmd="${1:-init}"
    shift || true
    case "$cmd" in
        init|install)   cmd_init ;;
        status|ps)      cmd_status ;;
        logs)           cmd_logs "$@" ;;
        backup)         cmd_backup ;;
        restore)        cmd_restore "$@" ;;
        upgrade)        cmd_upgrade ;;
        uninstall|down) cmd_uninstall "$@" ;;
        help|-h|--help) usage ;;
        *) die "未知命令：$cmd（可用：init status logs backup restore upgrade uninstall）" ;;
    esac
}

main "$@"
