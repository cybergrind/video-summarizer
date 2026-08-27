# video-summarizer web UI. Runs as uid/gid 1000 so bind mounts (repo, caches,
# Brave profile, D-Bus socket) keep host ownership. The venv lives in /opt/venv
# (outside /app) so mounting the repo over /app cannot shadow it.
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

ARG UID=1000
ARG GID=1000
# Research agents (research.py) shell out to these CLIs; pinned to what the host runs.
ARG NODE_VERSION=24.19.0
ARG CODEX_VERSION=0.148.0
ARG PI_VERSION=0.84.2
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg curl ca-certificates unzip git bubblewrap \
    && rm -rf /var/lib/apt/lists/*

# yt-dlp needs a JS runtime for YouTube's challenge (--remote-components ejs:github).
# Use the official static build: distro packages may link against libs missing here.
RUN curl -fsSL -o /tmp/deno.zip https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip \
    && unzip -q /tmp/deno.zip -d /usr/local/bin && rm /tmp/deno.zip && chmod +x /usr/local/bin/deno

RUN groupadd -g "$GID" app && useradd -m -u "$UID" -g "$GID" -s /bin/bash app

ENV HOME=/home/app \
    PATH=/home/app/.local/bin:/opt/venv/bin:$PATH \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_CACHE_DIR=/home/app/.cache/uv \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    VSUM_IN_CONTAINER=1

# Pre-create mount points so bind mounts don't end up root-owned.
RUN mkdir -p /opt/venv /app /home/app/.cache/uv /home/app/.cache/yt-dlp /home/app/.cache/huggingface \
        /home/app/.config /home/app/.claude /home/app/.codex \
    && chown -R app:app /opt/venv /app /home/app

USER app
WORKDIR /app

# Default summarizer is headless `claude -p`; auth comes from the mounted ~/.claude.
RUN curl -fsSL https://claude.ai/install.sh | bash

# Research runners: Node (official tarball, user prefix ~/.local) + the codex and pi CLIs.
# codex auth comes from the mounted ~/.codex; pi needs KIMI_API_KEY from the environment.
RUN curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.gz" \
        | tar -xz -C /home/app/.local --strip-components=1 --exclude='*/share/doc' --exclude='*/include' \
    && npm install -g --no-fund --no-audit "@openai/codex@${CODEX_VERSION}" "@earendil-works/pi-coding-agent@${PI_VERSION}" \
    && npm cache clean --force

COPY --chown=app:app pyproject.toml uv.lock README.md ./
COPY --chown=app:app video_summarizer ./video_summarizer
RUN uv sync --frozen --no-dev

EXPOSE 8101
# Call the venv entrypoint directly: `uv run` would re-sync against uv.lock at
# every start, which needs network (and index credentials) the container lacks.
CMD ["vsum-web"]

# Host commit the image was built from (scripts/deploy.sh passes it); read back via `make status`.
# Last so a new commit does not invalidate the layer cache above (deploys rebuild in seconds).
ARG GIT_REV=unknown
LABEL git.rev=$GIT_REV
