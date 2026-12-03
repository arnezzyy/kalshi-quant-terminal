#!/usr/bin/env bash
# Manage the Kalshi Quant Terminal dashboard (Next.js production server on http://localhost:3100).
#   scripts/frontend_ctl.sh start|stop|restart|rebuild|status
# Targets ONLY the process listening on port 3100 (and its npm parent). Other Next.js apps (e.g. port 3000) are never touched.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$ROOT/data/logs/frontend.log"
PORT=3100
listener() { lsof -nP -iTCP:$PORT -sTCP:LISTEN -t 2>/dev/null | head -1 || true; }
code() { curl -s -m 5 -o /dev/null -w "%{http_code}" http://localhost:$PORT/ || true; }

stop() {
  local p pp; p="$(listener)"
  if [ -z "$p" ]; then echo "not running"; return 0; fi
  # only act if the listener is this project's Next.js server
  if ! lsof -a -p "$p" -d cwd -Fn 2>/dev/null | grep -q "^n$ROOT/frontend"; then echo "port $PORT is used by another app — not touching it"; exit 1; fi
  pp="$(ps -o ppid= -p "$p" | tr -d ' ')"
  if ps -o command= -p "$pp" 2>/dev/null | grep -q "npm"; then kill -TERM "$pp" 2>/dev/null || true; fi
  kill -TERM "$p" 2>/dev/null || true
  for i in $(seq 1 30); do [ -z "$(listener)" ] && { echo "stopped after ${i}s"; return 0; }; sleep 1; done
  echo "still listening after 30 s"; exit 1
}

start() {
  if [ -n "$(listener)" ]; then echo "port $PORT already in use (pid $(listener))"; return 0; fi
  [ -d "$ROOT/frontend/.next" ] || { echo "no build — run: $0 rebuild"; exit 1; }
  mkdir -p "$ROOT/data/logs"
  /usr/bin/python3 - "$ROOT" "$LOG" "$PORT" <<'PY'
import subprocess, sys
root, log, port = sys.argv[1:4]
p = subprocess.Popen(["npm", "run", "start", "--", "-p", port], cwd=f"{root}/frontend", stdout=open(log, "ab"),
                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
print(f"started npm pid {p.pid}")
PY
  for _ in $(seq 1 60); do [ "$(code)" = "200" ] && { echo "dashboard up on :$PORT"; return 0; }; sleep 1; done
  echo "not responding after 60 s — see $LOG"; exit 1
}

rebuild() { (cd "$ROOT/frontend" && npm run build) && stop && start; }

case "${1:-status}" in
  start) start ;; stop) stop ;; restart) stop; start ;; rebuild) rebuild ;;
  status) echo "port $PORT listener: $(listener || true)  http: $(code)" ;;
  *) echo "usage: $0 start|stop|restart|rebuild|status"; exit 2 ;;
esac
