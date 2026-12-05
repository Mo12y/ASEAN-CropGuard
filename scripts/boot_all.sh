#!/usr/bin/env bash
# =============================================================================
# 一键启动：HDFS → Spark（master + slave）→ T5 服务（真实模式，启动即刷新 T4 数据）
# 用法:
#   bash scripts/boot_all.sh            启动全部
#   bash scripts/boot_all.sh --status   只查状态（不改动任何东西）
# =============================================================================
set -u
ROOT=/opt/agri_project
PY=/opt/miniconda3/envs/bigdata/bin/python
HADOOP_HOME=${HADOOP_HOME:-/opt/hadoop}
SPARK_HOME=${SPARK_HOME:-/opt/spark}
PORT=${AGRI_PORT:-8000}

log() { echo "[boot] $*"; }

health() {
  $PY - <<'EOF' 2>/dev/null || true
import urllib.request, json
try:
    print(json.load(urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)).get('status', '?'))
except Exception:
    print('down')
EOF
}

status_all() {
  echo "- HDFS : $(jps 2>/dev/null | grep -q NameNode && echo running || echo down)"
  echo "- Spark: $(jps 2>/dev/null | grep -q Master && echo running || echo down)"
  echo "- service: $(health) (port $PORT)"
}

if [ "${1:-}" = "--status" ]; then status_all; exit 0; fi

log "1/4 check HDFS"
if jps 2>/dev/null | grep -q NameNode; then
  log "  HDFS already running"
else
  log "  starting HDFS (master + slave1) ..."
  bash "$HADOOP_HOME/sbin/start-dfs.sh" >/dev/null 2>&1 || log "  start-dfs returned non-zero (usually already running), continue"
fi

log "2/4 check Spark"
if jps 2>/dev/null | grep -q Master; then
  log "  Spark already running"
else
  log "  starting Spark (master + workers) ..."
  bash "$SPARK_HOME/sbin/start-all.sh" >/dev/null 2>&1 || log "  start-all returned non-zero (usually already running), continue"
fi

log "3/4 start T5 service (real mode; refreshes T4 aggregates = data processing)"
# 远端输出转 GBK，避免 Windows 控制台中文乱码；无 iconv 时原样输出
T5OUT=$(cd "$ROOT" && bash scripts/t5_start.sh restart 2>&1); T5RC=$?
printf '%s\n' "$T5OUT" | iconv -f UTF-8 -t GBK 2>/dev/null || printf '%s\n' "$T5OUT"
[ "$T5RC" -eq 0 ] || { log "t5_start.sh restart failed (rc=$T5RC)"; exit "$T5RC"; }

log "4/4 waiting for service (max 60s)"
for _ in $(seq 1 30); do
  if [ "$(health)" = "ok" ]; then
    IP=$(hostname -I 2>/dev/null | awk '{print $1}')
    log "READY: http://${IP:-127.0.0.1}:$PORT"
    status_all
    exit 0
  fi
  sleep 2
done
log "NOT READY in 60s: check $ROOT/logs/ or run scripts/t5_start.sh status"
exit 1
