#!/usr/bin/env bash
# Safe deploy: build while the old container serves, guard against running jobs, recreate in
# place (never `down`), verify, roll back to the previous image on failure. See AGENTS.md.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cd_repo

GIT_REV=$(git rev-parse HEAD)
export GIT_REV
echo "deploying $GIT_REV"

step "1/6 build image (old container keeps serving)"
docker compose build

step "2/6 keep the current image as video-summarizer:prev"
if prev_image=$(docker inspect -f '{{.Image}}' "$(container_id)" 2>/dev/null) && [[ -n "$prev_image" ]]; then
  if docker tag "$prev_image" video-summarizer:prev 2>/dev/null; then
    echo "tagged $prev_image as video-summarizer:prev"
  elif docker commit "$(container_id)" video-summarizer:prev >/dev/null 2>&1; then
    # a long-running container can outlive its image (untagged by a rebuild, then pruned)
    echo "image $prev_image is gone: committed the running container as video-summarizer:prev"
  else
    # even commit needs the parent image's blobs; when those are pruned too there is
    # nothing to roll back to and refusing to deploy would not bring them back
    echo "WARNING: old image pruned and commit failed: deploying WITHOUT a rollback image"
  fi
else
  echo "no running container: nothing to tag"
fi

step "3/6 job guard"
job_guard

step "4/6 recreate the container in place"
docker compose up -d --no-build

rollback() {
  if docker image inspect video-summarizer:prev >/dev/null 2>&1; then
    step "ROLLBACK: restarting with video-summarizer:prev"
    IMAGE_TAG=prev docker compose up -d --no-build
    wait_healthy 60 || true
  else
    step "ROLLBACK IMPOSSIBLE: no video-summarizer:prev image; the container keeps the new image"
  fi
}

step "5/6 verify health"
if ! wait_healthy 60 || ! verify_code_rev "$GIT_REV"; then
  rollback
  exit 1
fi

step "6/6 image label"
label=$(docker inspect -f '{{index .Config.Labels "git.rev"}}' "$(container_id)")
if [[ "$label" != "$GIT_REV" ]]; then
  echo "ERROR: container image label git.rev=$label != $GIT_REV"
  rollback
  exit 1
fi
echo "deployed $GIT_REV"
