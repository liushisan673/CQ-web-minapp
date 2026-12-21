# 本地降级启动脚本（docker/postgres/qdrant 不可用环境的直连进程形态）
# 用法：bash deploy/scripts/dev_local.sh [start|stop|status]
#
# 环境探测结论与偏差记录：docs/03-M1开发记录.md
# 恢复路径：环境具备 docker 后改用 deploy/docker-compose.yml（同入口同接口）。

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MONO="$(cd "$HERE/../.." && pwd)"          # products/cangqing
REPO="$(cd "$MONO/../.." && pwd)"          # 工作区根
# 运行时数据/进程文件默认放 /tmp：本沙箱对共享目录内「bash 进程写入」的文件
# 存在异步同步/会话回滚行为（代码文件经编辑工具写入不受影响），
# /tmp 写入已验证可靠；正式部署不受影响（compose 卷由 docker 管理）。
RUNTIME_ROOT="${CQ_RUNTIME_ROOT:-/tmp/cangqing-local}"
DATA_DIR="${CQ_DATA_DIR:-$RUNTIME_ROOT/data}"
RUN_DIR="${CQ_RUN_DIR:-$RUNTIME_ROOT/run}"
export CQ_DATA_DIR
export CQ_DB_URL="${CQ_DB_URL:-sqlite:///$DATA_DIR/cangqing.db}"
export CQ_LOCAL=1                          # 直连进程绑 127.0.0.1
# 模型接入：默认与本地 nanobot 同源（读 ~/.nanobot/config.json 或 CQ_NANOBOT_CONFIG）；
# 无可读 nanobot 配置时首次对话会报配置错误，可显式 CQ_LLM_PROVIDER=mock / openai_compatible。
export CQ_LLM_PROVIDER="${CQ_LLM_PROVIDER:-nanobot}"
# 产品服务 = products/cangqing/service（Python 包 cangqing_product）
export PYTHONPATH="$REPO:$MONO/service${PYTHONPATH:+:$PYTHONPATH}"
# W7：gateway 托管产品控制台并把 /api/* 反代到产品服务。
export CQ_CONSOLE_DIST="${CQ_CONSOLE_DIST:-$MONO/console/dist}"
export CQ_PRODUCT_URL="${CQ_PRODUCT_URL:-http://127.0.0.1:8101}"
export CQ_TRUST_TENANT_HEADER="${CQ_TRUST_TENANT_HEADER:-1}"
export CQ_TRUST_GATEWAY_HEADERS="${CQ_TRUST_GATEWAY_HEADERS:-1}"
# W9：产品服务进程内挂载 kernel/channel/gateway 认证，只启动 gateway + scheduler + product。
export CQ_RUNTIME_INPROCESS="${CQ_RUNTIME_INPROCESS:-1}"

if [ "$CQ_RUNTIME_INPROCESS" = "0" ]; then
    COMPONENTS=(gateway kernel channel connector scheduler product)
    PORTS=(8000 8001 8002 8003 8004 8101)
else
    COMPONENTS=(gateway scheduler product)
    PORTS=(8000 8004 8101)
fi

cmd="${1:-start}"

start() {
    mkdir -p "$DATA_DIR" "$RUN_DIR"
    echo "[1/3] 初始化数据库（SQLite 降级；CQ_DB_URL=$CQ_DB_URL）"
    (cd "$MONO/service" && python3 -m cangqing_product.runtime.storage.cli init)
    echo "[2/3] 启动组件进程（gateway:8000 scheduler:8004 product:8101；CQ_RUNTIME_INPROCESS=$CQ_RUNTIME_INPROCESS）"
    for i in "${!COMPONENTS[@]}"; do
        c="${COMPONENTS[$i]}"; p="${PORTS[$i]}"
        if [ -f "$RUN_DIR/$c.pid" ] && kill -0 "$(cat "$RUN_DIR/$c.pid")" 2>/dev/null; then
            echo "  $c 已在运行 (pid $(cat "$RUN_DIR/$c.pid"))"
            continue
        fi
        if [ "$c" = "product" ]; then
            (cd "$REPO" && CANGQING_PRODUCT_HOST=127.0.0.1 CANGQING_PRODUCT_PORT="$p" \
                nohup python3 -m cangqing_product.bff >"$RUN_DIR/$c.log" 2>&1 & echo $! >"$RUN_DIR/$c.pid")
        else
            (cd "$MONO/service" && CQ_PORT="$p" nohup python3 -m cangqing_product.runtime.services "$c" \
                >"$RUN_DIR/$c.log" 2>&1 & echo $! >"$RUN_DIR/$c.pid")
        fi
        echo "  $c pid=$(cat "$RUN_DIR/$c.pid") port=$p"
    done
    echo "[3/3] 健康检查（等待就绪）"
    sleep 2
    fail=0
    for i in "${!COMPONENTS[@]}"; do
        c="${COMPONENTS[$i]}"; p="${PORTS[$i]}"
        health="/healthz"
        [ "$c" = "product" ] && health="/health"
        body="$(curl -fsS --max-time 10 "http://127.0.0.1:$p$health" || true)"
        status="$(printf '%s' "$body" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status","unreachable"))' 2>/dev/null || echo unreachable)"
        echo "  $c http://127.0.0.1:$p$health → $status"
        [ "$status" = "down" ] || [ "$status" = "unreachable" ] && fail=1
    done
    if [ "$fail" = "0" ]; then echo "启动完成：全部组件 ok/degraded（降级不停摆）"; else echo "存在 down/unreachable 组件，查看 $RUN_DIR/*.log"; exit 1; fi
}

stop() {
    for c in "${COMPONENTS[@]}"; do
        if [ -f "$RUN_DIR/$c.pid" ]; then
            pid="$(cat "$RUN_DIR/$c.pid")"
            if kill "$pid" 2>/dev/null; then echo "  stopped $c (pid $pid)"; fi
            rm -f "$RUN_DIR/$c.pid"
        fi
    done
}

status() {
    for i in "${!COMPONENTS[@]}"; do
        c="${COMPONENTS[$i]}"; p="${PORTS[$i]}"
        health="/healthz"
        [ "$c" = "product" ] && health="/health"
        body="$(curl -fsS --max-time 5 "http://127.0.0.1:$p$health" || true)"
        printf '%s: %s\n' "$c" "${body:-<unreachable>}"
    done
}

case "$cmd" in
    start) start ;;
    stop) stop ;;
    status) status ;;
    *) echo "用法: $0 [start|stop|status]"; exit 2 ;;
esac
