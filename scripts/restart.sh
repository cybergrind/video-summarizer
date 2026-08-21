#!/usr/bin/env bash
# Restart the running container for code-only changes (the repo is bind-mounted at /app).
# Guards against running jobs (FORCE=1 to bypass) and verifies health afterwards.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cd_repo

step "1/3 job guard"
job_guard

step "2/3 restart"
if container_running; then
  docker compose restart "$SERVICE"
else
  echo "container not running: starting it"
  docker compose up -d --no-build
fi

step "3/3 verify health"
wait_healthy 60
verify_code_rev "$(git rev-parse HEAD)"
