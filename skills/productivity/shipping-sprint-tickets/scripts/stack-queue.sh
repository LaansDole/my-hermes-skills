#!/bin/bash
# FIFO queue for a shared local dev stack (backend, frontend, webhook forwarder, mail catcher).
# One row per agent session; the oldest row owns the stack. Rows whose session process died are purged.
#   stack-queue.sh acquire <ticket>   join the queue, block until this session is head, write the claim
#   stack-queue.sh release            drop this session's row and its claim
#   stack-queue.sh status             print the queue, head first
# Session id: STACK_QUEUE_SESSION, else omp's PI_SESSION_ID. Liveness pid: STACK_QUEUE_PID, else omp's OMP_BASH_SESSION pid.
# ponytail: liveness = `kill -0` on the session pid; a recycled pid keeps a dead row alive (fix by hand: status, then sqlite DELETE).
set -euo pipefail
DB=${STACK_QUEUE_DB:-$HOME/.local/state/stack-queue/queue.db}
CLAIM=${STACK_QUEUE_CLAIM:-$(dirname "$DB")/stack.claim}
ME=${STACK_QUEUE_SESSION:-${PI_SESSION_ID:?set STACK_QUEUE_SESSION (or run inside omp)}}
PID=${STACK_QUEUE_PID:-${OMP_BASH_SESSION##*@}}
[[ $PID =~ ^[0-9]+$ ]] || { echo "set STACK_QUEUE_PID to the long-lived agent process pid" >&2; exit 2; }
mkdir -p "$(dirname "$DB")"
sql() { sqlite3 -cmd '.timeout 10000' "$DB" "$@"; }
esc() { local q="'"; printf %s "${1//$q/$q$q}"; }
sql "CREATE TABLE IF NOT EXISTS queue(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT UNIQUE NOT NULL,
  pid INTEGER NOT NULL, ticket TEXT, joined_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')))"

purge() {
  local id pid
  while IFS='|' read -r id pid; do
    kill -0 "$pid" 2>/dev/null || sql "DELETE FROM queue WHERE id=$id"
  done < <(sql "SELECT id, pid FROM queue")
}
head_session() { sql "SELECT session_id FROM queue ORDER BY id LIMIT 1"; }
status() { sql -header -column "SELECT id, session_id, pid, ticket, joined_at FROM queue ORDER BY id"; }

case ${1:-} in
  acquire)
    ticket=${2:?usage: acquire <ticket>}
    sql "INSERT OR IGNORE INTO queue(session_id, pid, ticket) VALUES('$(esc "$ME")', $PID, '$(esc "$ticket")')"
    while purge; [ "$(head_session)" != "$ME" ]; do
      echo "WAITING behind: $(sql "SELECT ticket || ' (' || session_id || ')' FROM queue ORDER BY id LIMIT 1")"
      sleep 30
    done
    echo "session=$ticket agent=$ME claimed=$(date -u +%FT%TZ)" > "$CLAIM"
    echo "ACQUIRED $ticket"
    ;;
  release)
    sql "DELETE FROM queue WHERE session_id='$(esc "$ME")'"
    if grep -qsF "agent=$ME " "$CLAIM"; then rm -f "$CLAIM"; fi
    echo "RELEASED"; purge; status
    ;;
  status) purge; status ;;
  *) echo "usage: $0 acquire <ticket> | release | status" >&2; exit 2 ;;
esac
