---
name: summarizing-videos
description: Use when a task needs the content of a video, podcast or audio recording (YouTube/Vimeo/any yt-dlp URL, or a local mp4/mp3/m4a/wav file) - a transcript, a summary, action items, or an answer to "what did they say about X" - from any project on this machine.
---

# Summarizing videos (one-off, from any project)

## Overview

The local `vsum` tool (repo `/mnt/extra/1000/devel/github/video-summarizer`) does
download (yt-dlp + Brave cookies) → transcribe (whisper large-v3-turbo, GPU) → summarize
(`claude -p`). Don't install whisper/yt-dlp or write your own pipeline. Call this one.

**Core rule:** every one-off run writes to `--out` **outside the repo's `out/`**. The
repo's `out/` belongs to the personal curator. Its vault and web UI pick up every
`out/**/meta.json`, so a one-off run there pollutes them.

- **The user wants it to stay in their own tree:** set `--out` to a dir they name. The
  scratchpad is fine for throwaway answers, but it can be wiped.
- **The user explicitly wants it in their web UI / knowledge base, or asks for the
  repo's `out/`:** that is their call. Run `uv run --directory "$REPO" vsum '<url>'`
  with no `--out`, and mention once that the vault and web UI will pick the run up.
- **The user wants it in their phone queue:** that queue serves only curator picks
  (`out/agents/`), and no command adds a single URL to it. Tell the user; don't write
  into `out/agents/` yourself.

## Recipe

```bash
REPO=/mnt/extra/1000/devel/github/video-summarizer
OUT=<scratchpad or user-named dir>/vsum      # created automatically; NEVER $REPO/out
uv run --project "$REPO" vsum '<url>' --out "$OUT" [--transcript-only]
```

- **Use `--project`.** It keeps your cwd; `--directory` moves into the repo.
- **Always use Bash `run_in_background: true`** and wait for the completion
  notification. Expected time:
  - Fixed overhead: about 1 min (probe, download, model load).
  - Whisper on the GPU: about 2 min per hour of audio.
  - Each `claude -p` call: 0.5–5 min. A full run makes 1–3 of them.
  - For videos over about 90 min, add `--agent-timeout 1500` (the default is 600 s).
- **One whisper at a time.** The GPU (8 GB) is shared with the curator and with games.
  Before starting, check `nvidia-smi --query-compute-apps=process_name,used_memory
  --format=csv`. A game alone is fine; it worked with 3.3 GB held. Wait only if another
  `whisper-ctranslate2` is listed. For several URLs, use one background loop that runs them one after
  another, even if the user asks for parallel. Explain that a second whisper makes both
  fail, while sequential costs little since transcription is the fast part:
  `for u in ...; do uv run --project "$REPO" vsum "$u" --out "$OUT" || echo "FAILED $u"; done`
- The last stdout line is the artifact path. Files land in `$OUT/<video-id>-<title-slug>/`:
  `transcript.txt` (`[mm:ss] text`), `transcript.json`, `meta.json`, `segments.json`,
  `audio.mp3`. A full run also writes `summary.html` and `claims.json`. Re-running with
  the same `--out` reuses finished stages.
- **Transcripts are whisper output:** there are no speaker labels and some words are
  misheard (e.g. "fronts" for "trunks"). Quote them with that caveat, and fix obvious
  mishearings from context.

## Pick the mode

| User wants | Do |
|---|---|
| Answer about the content, action items, quotes | `--transcript-only` (skips the summary; may still make one small ad-detection `claude -p` call). Then grep `transcript.txt` for the topic plus synonyms and Read windows around the hits (Read it whole only if it's short). Cite `[mm:ss]` |
| A shareable summary page | Full run. `summary.html` is self-contained HTML (TLDR / mid-level / full). For a markdown target, write the `.md` yourself from `summary.html` + `claims.json` |
| Local file (not a URL) | vsum **rejects** it (yt-dlp: "not a valid URL" / "file:// URLs are disabled"). Call only the transcribe stage, below |

Local file (pass `device='cpu'` to `transcribe()` for CPU):

```bash
mkdir -p "$OUT/rec" && uv run --project "$REPO" python -c "
import sys; from pathlib import Path
from video_summarizer.transcribe import transcribe
print(transcribe(Path(sys.argv[1]), Path(sys.argv[2])))" /path/to/rec.mp4 "$OUT/rec"
```

## Errors

| Symptom | Fix |
|---|---|
| `whisper produced no output ... try --whisper-device cpu` | whisper exited 0 without writing anything, so there's no automatic CPU fallback. Usually another whisper or a game is holding VRAM (check `nvidia-smi`). Wait and retry, or use `--whisper-device cpu` / `device='cpu'` (about real-time, so tell the user) |
| GPU held by the curator's whisper and the user wants it freed | Run `make status` with cwd `$REPO`, then `make stop-job KIND=curate\|research\|reconcile`. Never `kill`/`pkill` it yourself |
| yt-dlp 403 / cookie / keyring errors | Brave must be logged in to the site and the GNOME keyring unlocked. Tell the user; don't hand-roll cookies |
| `summarizer ... did not return HTML` or a timeout | Retry with a larger `--agent-timeout`. The transcript is already cached. Don't add `--force`, which redoes every stage, including the download |

## Don't

- Don't use `$REPO/out` for one-offs, and don't omit `--out` (the default is `./out` in
  your cwd).
- Don't run `uv run --project "$REPO" yt-dlp`: yt-dlp isn't a dependency, and vsum calls
  `uvx yt-dlp@latest` itself. Don't use `pip install`.
- Don't touch docker or the `video-summarizer` compose service. vsum runs on the host.
- Don't edit files in `$REPO` for a one-off task.

Cleanup: after you've delivered the result, delete your throwaway run dirs
(`audio.mp3` is large). Keep the ones the user asked to keep.
