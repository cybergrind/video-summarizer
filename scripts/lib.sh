#!/usr/bin/env bash
# Shared helpers for scripts/deploy.sh and scripts/restart.sh (sourced, not run).
# Never `docker compose down/stop` here: the container must keep serving (see AGENTS.md).

SERVICE=video-summarizer
CURL=/usr/bin/curl
GREP=/usr/bin/grep

step() { echo; echo "==> $*"; }

cd_repo() { cd "$(dirname "${BASH_SOURCE[0]}")/.."; }

container_id() { docker compose ps -q "$SERVICE" 2>/dev/null | head -n1; }

container_running() {
  local id
  id=$(container_id)
  [[ -n "$id" ]] && [[ "$(docker inspect -f '{{.State.Running}}' "$id" 2>/dev/null)" == "true" ]]
}

api_jobs() { docker compose exec -T "$SERVICE" "$CURL" -sf --max-time 5 http://localhost:8101/api/jobs; }

# Exit 1 with a message when any job is running (unless FORCE=1). Skipped when the container is down.
job_guard() {
  if ! container_running; then
    echo "container not running: skipping the job guard"
    return 0
  fi
  local jobs running
  if ! jobs=$(api_jobs); then
    echo "WARNING: /api/jobs unreachable; cannot check for running jobs"
    [[ "${FORCE:-0}" == "1" ]] && return 0
    echo "ABORT: refuse to proceed blind (FORCE=1 to override)"
    return 1
  fi
  running=$(printf '%s' "$jobs" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(" ".join(k for k, v in d.items() if isinstance(v, dict) and v.get("state") == "running"))
')
  if [[ -n "$running" ]]; then
    if [[ "${FORCE:-0}" == "1" ]]; then
      echo "WARNING: job(s) running ($running) but FORCE=1: proceeding, they will be killed"
      return 0
    fi
    echo "ABORT: job(s) running: $running. Wait, or \`make stop-job KIND=<kind>\`, or FORCE=1."
    return 1
  fi
  echo "no job running"
}

# Wait up to $1 s (default 60) for /api/jobs to answer with JSON.
wait_healthy() {
  local timeout=${1:-60} i
  for ((i = 0; i < timeout; i++)); do
    if api_jobs 2>/dev/null | python3 -c 'import json,sys; json.load(sys.stdin)' 2>/dev/null; then
      echo "healthy after ${i}s"
      return 0
    fi
    sleep 1
  done
  echo "ERROR: /api/jobs not healthy after ${timeout}s"
  return 1
}

# Bind-mounted code must match the host HEAD (skipped when git is missing in the image).
verify_code_rev() {
  local host_rev=$1 in_rev
  if ! in_rev=$(docker compose exec -T "$SERVICE" git rev-parse HEAD 2>/dev/null); then
    echo "git not usable inside the container: skipping code rev check"
    return 0
  fi
  in_rev=${in_rev//$'\r'/}
  if [[ "$in_rev" != "$host_rev" ]]; then
    echo "ERROR: container code rev $in_rev != host HEAD $host_rev"
    return 1
  fi
  echo "container code rev matches host HEAD ($host_rev)"
}
