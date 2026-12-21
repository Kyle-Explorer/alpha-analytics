#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

mkdir -p logs

# 存在 .env 时使用 Turso（与 GitHub Actions 同一库）；删除或改名 .env 则退回本地 SQLite
if [[ -f .env ]]; then
  set -a
  # shellcheck source=/dev/null
  source .env
  set +a
  echo "已加载 .env"
fi

if [[ -n "${TURSO_DATABASE_URL:-}" && -z "${TURSO_AUTH_TOKEN:-}" ]] ||
   [[ -z "${TURSO_DATABASE_URL:-}" && -n "${TURSO_AUTH_TOKEN:-}" ]]; then
  echo "请同时设置 TURSO_DATABASE_URL 和 TURSO_AUTH_TOKEN" >&2
  exit 1
fi

if [[ ! -d .venv ]]; then
  echo "未找到 .venv，请先运行: bash setup.sh"
  exit 1
fi

source .venv/bin/activate

collector_running() {
  if [[ -f logs/collector.pid ]] && kill -0 "$(cat logs/collector.pid)" 2>/dev/null; then
    return 0
  fi
  # 无 pid 文件时，可能是刚被 SIGTERM、还没退出的旧进程；等一下再判断
  if pgrep -f "collector/scheduler.py" >/dev/null 2>&1; then
    sleep 1
    if [[ -f logs/collector.pid ]] && kill -0 "$(cat logs/collector.pid)" 2>/dev/null; then
      return 0
    fi
    if pgrep -f "collector/scheduler.py" >/dev/null 2>&1; then
      return 0
    fi
  fi
  return 1
}

watchdog_running() {
  if [[ -f logs/watchdog.pid ]] && kill -0 "$(cat logs/watchdog.pid)" 2>/dev/null; then
    return 0
  fi
  if pgrep -f "collector/alerts.py" >/dev/null 2>&1 || pgrep -f "collector/watchdog" >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

alerts_enabled() {
  python - <<'PY'
from db.models import load_config
cfg = load_config().get("alerts") or {}
print("1" if cfg.get("enabled") else "0")
PY
}

daily_report_enabled() {
  python - <<'PY'
from db.models import load_config
cfg = load_config().get("daily_report") or {}
print("1" if cfg.get("enabled") else "0")
PY
}

away_snapshot_enabled() {
  python - <<'PY'
from db.models import load_config
cfg = load_config().get("away_snapshot_report") or {}
print("1" if cfg.get("enabled") else "0")
PY
}

ahr999_enabled() {
  python - <<'PY'
from db.models import load_config
cfg = load_config().get("ahr999") or {}
print("1" if cfg.get("enabled", True) else "0")
PY
}

daily_report_running() {
  if [[ -f logs/daily_report.pid ]] && kill -0 "$(cat logs/daily_report.pid)" 2>/dev/null; then
    return 0
  fi
  if pgrep -f "collector/daily_report.py" >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

away_snapshot_running() {
  if [[ -f logs/away_snapshot_report.pid ]] && kill -0 "$(cat logs/away_snapshot_report.pid)" 2>/dev/null; then
    return 0
  fi
  if pgrep -f "collector/away_snapshot_report.py" >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

ahr999_scheduler_running() {
  if [[ -f logs/ahr999_scheduler.pid ]] && kill -0 "$(cat logs/ahr999_scheduler.pid)" 2>/dev/null; then
    return 0
  fi
  if pgrep -f "collector/ahr999_scheduler.py" >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

start_detached() {
  local pid_file="$1"
  local log_file="$2"
  shift 2
  python - "$pid_file" "$log_file" "$@" <<'PY'
import os
import subprocess
import sys

pid_file, log_file, *cmd = sys.argv[1:]
log = open(log_file, "ab", buffering=0)
proc = subprocess.Popen(
    cmd,
    stdout=log,
    stderr=subprocess.STDOUT,
    stdin=subprocess.DEVNULL,
    start_new_session=True,
    env={**os.environ, "PYTHONUNBUFFERED": "1"},
)
with open(pid_file, "w", encoding="utf-8") as f:
    f.write(f"{proc.pid}\n")
PY
}

STREAMLIT_ADDRESS="${ALPHA_STREAMLIT_ADDRESS:-localhost}"

if [[ -f logs/dashboard.pid ]] && kill -0 "$(cat logs/dashboard.pid)" 2>/dev/null; then
  echo "仪表盘已在运行 (PID $(cat logs/dashboard.pid))"
else
  start_detached logs/dashboard.pid logs/dashboard.log \
    streamlit run dashboard/app.py \
    --server.headless true \
    --server.address "$STREAMLIT_ADDRESS" \
    --server.port 8501
  echo "仪表盘已启动 → http://localhost:8501 (PID $(cat logs/dashboard.pid))"
fi

# A Turso dashboard must not start a second uncoordinated collector or mail scheduler.
if [[ -n "${TURSO_DATABASE_URL:-}" || -n "${TURSO_AUTH_TOKEN:-}" ]]; then
  if collector_running; then
    echo "已有采集器在运行，切换版本前请先执行 bash stop_all.sh"
  else
    start_detached logs/collector.pid logs/collector.log \
      env ALPHA_SERVERLESS=true ALPHA_MAC_BACKUP=1 ALPHA_CYCLE_TIMEOUT_MINUTES=25 \
      python collector/scheduler.py
    echo "Turso 备用采集器已启动，仅在云端采集滞后时接手。日志见 logs/collector.log"
  fi
  echo "日报、分析和生命周期任务由云端工作流执行。停止请运行 bash stop_all.sh"
  exit 0
fi

if collector_running; then
  echo "采集器已在运行"
  pgrep -fl "collector/scheduler.py" || true
else
  rm -f logs/collector.pid
  # caffeinate -i：合盖仍会睡，但开盖空闲时尽量不因 idle sleep 卡住定时器
  if command -v caffeinate >/dev/null 2>&1; then
    start_detached logs/collector.pid logs/collector.log \
      caffeinate -i python collector/scheduler.py
  else
    start_detached logs/collector.pid logs/collector.log \
      python collector/scheduler.py
  fi
  echo "采集器已启动，首次采集约 4 分钟 (PID $(cat logs/collector.pid))"
fi

if [[ "$(alerts_enabled)" == "1" ]]; then
  if watchdog_running; then
    echo "告警 watchdog 已在运行"
  else
    rm -f logs/watchdog.pid
    start_detached logs/watchdog.pid logs/watchdog.log \
      python collector/alerts.py
    echo "告警 watchdog 已启动 (PID $(cat logs/watchdog.pid))"
  fi
else
  echo "告警未启用（config.yaml alerts.enabled=false）"
fi

if [[ "$(daily_report_enabled)" == "1" ]]; then
  if daily_report_running; then
    echo "日报调度已在运行"
  else
    rm -f logs/daily_report.pid
    start_detached logs/daily_report.pid logs/daily_report.log \
      python collector/daily_report.py
    echo "日报调度已启动 (PID $(cat logs/daily_report.pid))"
  fi
else
  echo "日报未启用（config.yaml daily_report.enabled=false）"
fi

if [[ "$(away_snapshot_enabled)" == "1" ]]; then
  if away_snapshot_running; then
    echo "外出守护快照邮件已在运行"
  else
    rm -f logs/away_snapshot_report.pid
    start_detached logs/away_snapshot_report.pid logs/away_snapshot_report.log \
      python collector/away_snapshot_report.py
    echo "外出守护快照邮件已启动 (PID $(cat logs/away_snapshot_report.pid))"
  fi
else
  echo "外出守护未启用（config.yaml away_snapshot_report.enabled=false）"
fi

if [[ "$(ahr999_enabled)" == "1" ]]; then
  if ahr999_scheduler_running; then
    echo "AHR999 调度已在运行"
  else
    rm -f logs/ahr999_scheduler.pid
    start_detached logs/ahr999_scheduler.pid logs/ahr999_scheduler.log \
      python collector/ahr999_scheduler.py
    echo "AHR999 调度已启动 (PID $(cat logs/ahr999_scheduler.pid))"
  fi
else
  echo "AHR999 未启用（config.yaml ahr999.enabled=false）"
fi

echo ""
echo "查看日志:"
echo "  tail -f logs/dashboard.log"
echo "  tail -f logs/collector.log"
echo "  tail -f logs/watchdog.log"
echo "  tail -f logs/daily_report.log"
echo "  tail -f logs/away_snapshot_report.log"
echo "  tail -f logs/ahr999_scheduler.log"
echo "停止服务: bash stop_all.sh"
