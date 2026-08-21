#!/usr/bin/env bash
# Read-only: container, image label, host HEAD and one line per job.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cd_repo

echo "host HEAD:  $(git rev-parse HEAD)"
id=$(container_id)
if [[ -z "$id" ]]; then
  echo "container:  (none)"
  exit 0
fi
docker inspect -f 'container:  {{.Id | printf "%.12s"}}  {{.State.Status}}  created {{.Created}}  image {{.Config.Image}}
image rev:  {{with index .Config.Labels "git.rev"}}{{.}}{{else}}(no git.rev label: built before scripts/deploy.sh){{end}}' "$id"
if jobs=$(api_jobs 2>/dev/null); then
  printf '%s' "$jobs" | python3 -c '
import json, sys
for k, v in json.load(sys.stdin).items():
    if not isinstance(v, dict):
        continue
    extra = " queued" if v.get("queued") else ""
    extra += " STALE" if v.get("stale") else ""
    err = f" error={v['"'"'error'"'"']!r}" if v.get("error") else ""
    print(f"job {k:<10} {v.get('"'"'state'"'"')}{extra} started={v.get('"'"'started'"'"')} finished={v.get('"'"'finished'"'"')}{err}")
'
else
  echo "jobs:       /api/jobs unreachable"
fi
