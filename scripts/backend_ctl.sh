#!/usr/bin/env bash
# Manage the Kalshi Quant Terminal backend (FastAPI + data workers on 127.0.0.1:8000).
#   scripts/backend_ctl.sh start|stop|restart|status
# - never starts a second copy (checks the process AND port 8000)
# - stop is graceful (SIGTERM → archiver flush), escalates only after 60 s
# - runs detached in its own session; logs to data/logs/backend.log
# Only matches this project's "python -m kqt.main"; other projects (e.g. port 3000) are never touched.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$ROOT/data/logs/backend.log"
pids() { pgrep -f "[Pp]ython.* -m kqt.main" || true; }
health() { curl -s -m 5 -o /dev/null -w "%{http_code}" http://127.0.0.1:8000/api/health || true; }

start() {
  if [ -n "$(pids)" ]; then echo "already running: pid $(pids | tr '\n' ' ')"; return 0; fi
  if lsof -nP -iTCP:8000 -sTCP:LISTEN >/dev/null 2>&1; then echo "port 8000 is in use by another process — not starting"; exit 1; fi
  mkdir -p "$ROOT/data/logs"
  /usr/bin/python3 - "$ROOT" "$LOG" <<'PY'
import subprocess, sys
root, log = sys.argv[1], sys.argv[2]
p = subprocess.Popen([f"{root}/scripts/run_backend.sh"], cwd=root, stdout=open(log, "ab"), stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, start_new_session=True)
print(f"started pid {p.pid}")
PY
  for _ in $(seq 1 60); do [ "$(health)" = "200" ] && { echo "healthy"; return 0; }; sleep 1; done
  echo "started but /api/health not 200 after 60 s — see $LOG"; exit 1
}

stop() {
  local p; p="$(pids)"
  if [ -z "$p" ]; then echo "not running"; return 0; fi
  kill -TERM $p
  for i in $(seq 1 60); do [ -z "$(pids)" ] && { echo "stopped after ${i}s"; return 0; }; sleep 1; done
  echo "still running after 60 s — sending SIGKILL"; kill -KILL $(pids) 2>/dev/null || true
}

status() {
  local p; p="$(pids)"
  echo "backend pid(s): ${p:-none}  health: $(health)"
  if [ -n "$p" ]; then ps -o pid,etime,rss,%cpu -p "$(echo $p | tr " " ",")"; fi
}

case "${1:-status}" in
  start) start ;; stop) stop ;; restart) stop; start ;; status) status ;;
  *) echo "usage: $0 start|stop|restart|status"; exit 2 ;;
esac
