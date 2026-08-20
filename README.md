# video-summarizer

Download a video, transcribe it, and get a structured HTML summary.

```
URL ──▶ yt-dlp (download) ──▶ whisper (transcript) ──▶ claude -p (summarize) ──▶ summary.html
```

- **Download** with `yt-dlp`, authenticating via cookies from your local **Brave**
  browser (decrypted through the GNOME keyring / libsecret).
- **Transcribe** the audio with **whisper** into timestamped segments.
- **Summarize** with `claude -p` (or any custom agent/harness) into a
  self-contained HTML page with three expandable sections.

## Requirements

- Python **3.14+** and [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` — used by yt-dlp for audio extraction and by whisper
- [`deno`](https://deno.com/) — a JS runtime yt-dlp uses to solve YouTube's
  challenge (`--remote-components ejs:github`)
- [`claude`](https://docs.anthropic.com/en/docs/claude-code) CLI (for the default
  summarizer) — or your own agent command, see below
- Brave browser with a logged-in session, and the GNOME keyring unlocked

The whisper CLI (`whisper-ctranslate2`) is a Python dep installed by `uv sync` —
you don't install it separately. `yt-dlp` is deliberately *not* pinned: the
downloader runs `uvx yt-dlp@latest` (with `secretstorage` for GNOME-keyring
cookies), so every run uses the newest release — old yt-dlp versions get 403'd
by YouTube within weeks.

## Install

```bash
uv sync
```

### GPU vs CPU

Transcription runs on the **GPU by default** (`--whisper-device cuda`). The CUDA 12
cuBLAS/cuDNN libraries whisper needs are installed by `uv sync` (Linux) and added
to the loader path automatically — no extra setup. Requires an NVIDIA GPU + driver.

No GPU? Fall back to CPU:

```bash
uv run vsum '<url>' --whisper-device cpu
```

## Usage

Pass any URL that yt-dlp accepts (YouTube, Vimeo, direct links, …):

```bash
uv run vsum 'https://www.youtube.com/watch?v=NNvemNmCYbQ'
```

This writes everything under `out/<video-id>-<title-slug>/` (older `out/<video-id>/` dirs are reused as-is):

```
out/<video-id>-<title-slug>/
  audio.mp3         # extracted audio
  transcript.json   # whisper segments (start, end, text)
  transcript.txt    # human-readable, with [mm:ss] timestamps
  summary.html      # the final summary  ← open this
```

### Options

```bash
uv run vsum <url> [options]

  --out DIR              output root (default: ./out)
  --whisper-model NAME   whisper model: tiny|base|small|medium|large-v3|large-v3-turbo (default: large-v3-turbo)
  --whisper-cmd CMD      whisper CLI to invoke (default: whisper-ctranslate2)
  --whisper-device DEV   auto|cpu|cuda (default: cuda)
  --transcript-only      stop after transcription (no summary)
  --force                ignore cached artifacts and re-run every stage
  --cookies-from-browser SPEC
                         yt-dlp cookies spec BROWSER[+KEYRING][:PROFILE_PATH]
                         (default: brave+gnomekeyring:<brave config dir>)
  --agent-cmd 'CMD'      custom summarizer command (see below)
  --agent-timeout SECS   kill the summarizer if it overruns (default: 600)
```

Re-running is cheap: each stage skips work whose artifact already exists. Use
`--force` to redo everything.

## The summary

`summary.html` is a single self-contained file with three collapsible sections:

- **TLDR** — 1–2 paragraphs, freely rephrased.
- **Mid level** — mostly exact phrases from the video, each with a timestamp;
  rephrased only when necessary. Arbitrary length.
- **Full** — the complete transcript, split into readable sections with the most
  important phrases emphasized.

## Web UI

A FastAPI app with a two-pane browser over everything under `out/`:

```bash
uv run vsum-web                         # serves on http://0.0.0.0:8101 (GPU by default)
uv run vsum-web --whisper-device cpu    # CPU transcription
uv run vsum-web --port 9000 --out ./out
```

- **Left pane** (collapsible, `⌘/`): a filter box, **Mine** (videos you queued
  with **+**) and **Runs** (curator runs, newest first, `summarized/picked`
  counter). Each run expands to its **Digest** and its picks ordered by
  priority; every row shows a status dot (done / pending / processing /
  failed), channel, age of the video and duration.
- **Right pane**: breadcrumb, artifact tabs (**Summary · Transcript · Audio ·
  Meta · Curator · Segments · Audio info · Files**; runs get **Digest · Picks ·
  Profile · Files**), a strip with channel / upload age / views / priority /
  the curator's reason, and actions: ▶ open on YouTube, ↗ raw file, ⟳ retry
  (resumes from the failed step), ✕ delete.
- Hash-routed (`#/agents/<run>/<item>/<file>`), so reload and back/forward keep
  your place; the tree refreshes every 5 s without losing the selection.

API: `GET /api/nav` (the tree), `GET /api/ls?path=` (safe file listing),
`GET/POST /api/videos`, `POST /api/videos/{id}/retry`, `DELETE /api/videos/{id}`,
`GET /api/manifest` + `POST /api/feedback/events` (phone sync, see below).
Files are served read-only under `/out/`.

## Curator and listen queue

`vsum-recommend` builds a daily listening digest: it reads your YouTube history
and local summaries into `profile.md`, collects fresh candidates
(`:ytrec`, `:ytsubs`, Google-Trends topics for `--geo`), ranks them with
`claude -p` (`recommend_prompts/rank.md`), downloads audio for **all** picks
first, then transcribes/summarizes them in priority order and finally runs an
**assessment** step per summary (`recommend_prompts/assess.md`) that can
`boost`, `demote`, `keep` or `skip` an item based on its content and on what
you already listened to or rated. Everything is cached per run directory:

```bash
uv run vsum-recommend --summarize 14                      # new run out/agents/<date>-<hex>/
uv run vsum-recommend --run out/agents/2026-08-20-d529 --summarize 14   # resume
VSUM_PROXY='socks5h://user:pass@host:port' uv run vsum-recommend        # region search via proxy
```

Each pick lives in `out/agents/<run>/<id>-<slug>/` with the usual artifacts
plus `curator.json` (`priority`, `channel`, `reason`, `assessed{verdict,
priority, reason}`). `GET /api/manifest` lists every item that has audio
(summarized or not) with its effective priority and verdict, minus items you
finished or skipped; the Android app in `android/` syncs from it and posts
`progress / finished / skip / rating / note` events to
`POST /api/feedback/events` (stored in `out/feedback/events.jsonl`). See
`android/README.md` and `guides/listen-queue-plan.html` for the design.

## Docker

`Dockerfile` + `docker-compose.yaml` run the web UI in a container behind
[Traefik](https://traefik.io/) as `http://video.lan/`:

```bash
docker compose up -d --build
```

- Runs as **uid/gid 1000**, so everything it writes (`out/`, caches) keeps your
  ownership. The repo is bind-mounted at `/app`, so code edits are live and
  `out/` is shared with local `uv run vsum` runs.
- **Whisper models** are the HuggingFace hub cache, mounted from
  `~/.cache/huggingface` — the same models serve local and Docker runs, nothing
  is downloaded twice.
- **Cookies**: the Brave profile is mounted read-only and the host's session
  D-Bus socket (`/run/user/1000/bus`) is mounted so yt-dlp can fetch Brave's
  cookie key from the GNOME keyring — the keyring must be unlocked, exactly as
  for local runs. Age-restricted videos work.
- **claude**: `~/.claude` and `~/.claude.json` are mounted, so the container
  uses your existing `claude` login.
- **GPU**: uses the `nvidia` container runtime (`runtime: nvidia` +
  `NVIDIA_VISIBLE_DEVICES`). Set `WHISPER_DEVICE=cpu` / `WHISPER_MODEL=...` in a
  `.env` file to change defaults.
- **Traefik**: the service carries `traefik.http.routers.video.rule=Host(\`video.lan\`)`
  on the `web` entrypoint (port 8101 inside); no ports are published directly.
  `video.lan` must resolve to the Docker host (e.g. an `/etc/hosts` entry or your
  LAN DNS).

## Custom agent / harness

By default the transcript is summarized by headless claude, restricted to a
single pre-approved Write tool so it saves `summary.html` itself (a bare
`claude -p` sometimes tries tools it has no permission for and dies with
`Execution error`). To use a different agent or harness, pass `--agent-cmd`.
The prompt (including the target file path) + transcript are sent on **stdin**;
the command either writes the target file or prints the HTML to **stdout**:

```bash
# any command that reads stdin and writes the target file or prints HTML
uv run vsum <url> --agent-cmd 'claude -p --setting-sources "" --tools Write --allowedTools Write'
uv run vsum <url> --agent-cmd 'my-agent --prompt-file video_summarizer/prompt.md'
uv run vsum <url> --agent-cmd 'ollama run llama3'
```

The summarization prompt lives in `video_summarizer/prompt.md` — point your
harness at it (or inline it) so the output matches the three-section contract.

## Interactive / from another agent

Often another agent (or you, mid-Claude-session) just wants the text and will do
the summarizing itself. Stop after transcription and read the transcript:

```bash
uv run vsum '<url>' --transcript-only
cat out/<video-id>/transcript.txt        # timestamped, ready to summarize
```

From inside a Claude Code session you can then ask the model to summarize
`transcript.txt` directly, or feed it to any tool — no need to call `claude -p`
through this CLI.

## Development

```bash
uv sync
uv run pre-commit install
uv run pre-commit run --all-files   # ruff + ruff-format + pyrefly
```

See `AGENTS.md` for conventions and architecture.
