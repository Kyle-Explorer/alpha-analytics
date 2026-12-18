#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

stop_pid_file() {
  local name="$1"
  local file="logs/${name}.pid"
  if [[ -f "$file" ]]; then
    local pid
    pid="$(cat "$file")"
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      echo "已停止 ${name} (PID ${pid})"
    fi
    rm -f "$file"
  fi
}

stop_orphan_collectors() {
  local pids
  pids="$(pgrep -f "collector/scheduler.py" 2>/dev/null || true)"
  if [[ -n "$pids" ]]; then
    while read -r pid; do
      [[ -z "$pid" ]] && continue
      kill "$pid" 2>/dev/null || true
      echo "已停止 orphan collector (PID ${pid})"
    done <<< "$pids"
  fi
  # SIGTERM 后进程还会打印 Shutting down，避免 start_all 立刻 pgrep 到旧进程
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if ! pgrep -f "collector/scheduler.py" >/dev/null 2>&1; then
      break
    fi
    sleep 0.3
  done
}

stop_orphan_watchdogs() {
  local pids
  pids="$(pgrep -f "collector/alerts.py" 2>/dev/null || true)"
  if [[ -n "$pids" ]]; then
    while read -r pid; do
      [[ -z "$pid" ]] && continue
      kill "$pid" 2>/dev/null || true
      echo "已停止 orphan watchdog (PID ${pid})"
    done <<< "$pids"
  fi
}

stop_orphan_daily_reports() {
  local pids
  pids="$(pgrep -f "collector/daily_report.py" 2>/dev/null || true)"
  if [[ -n "$pids" ]]; then
    while read -r pid; do
      [[ -z "$pid" ]] && continue
      kill "$pid" 2>/dev/null || true
      echo "已停止 orphan daily_report (PID ${pid})"
    done <<< "$pids"
  fi
}

stop_orphan_away_snapshots() {
  local pids
  pids="$(pgrep -f "collector/away_snapshot_report.py" 2>/dev/null || true)"
  if [[ -n "$pids" ]]; then
    while read -r pid; do
      [[ -z "$pid" ]] && continue
      kill "$pid" 2>/dev/null || true
      echo "已停止 orphan away_snapshot_report (PID ${pid})"
    done <<< "$pids"
  fi
}

stop_orphan_ahr999_schedulers() {
  local pids
  pids="$(pgrep -f "collector/ahr999_scheduler.py" 2>/dev/null || true)"
  if [[ -n "$pids" ]]; then
    while read -r pid; do
      [[ -z "$pid" ]] && continue
      kill "$pid" 2>/dev/null || true
      echo "已停止 orphan ahr999_scheduler (PID ${pid})"
    done <<< "$pids"
  fi
}

stop_pid_file dashboard
stop_pid_file collector
stop_pid_file watchdog
stop_pid_file daily_report
stop_pid_file away_snapshot_report
stop_pid_file ahr999_scheduler
stop_orphan_collectors
stop_orphan_watchdogs
stop_orphan_daily_reports
stop_orphan_away_snapshots
stop_orphan_ahr999_schedulers
