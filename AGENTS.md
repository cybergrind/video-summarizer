# AGENTS.md

Guidance for AI agents (and humans) working in this repository.

## What this project is

A small CLI that downloads a video, transcribes it, and produces a structured
HTML summary. The pipeline is deliberately simple — three stages glued together,
no framework:

```
URL ──▶ download (yt-dlp) ──▶ transcribe (whisper) ──▶ summarize (claude -p) ──▶ summary.html
```

1. **Download** — `yt-dlp` pulls the audio, authenticating with cookies from the
   local Brave browser (secrets unlocked via the GNOME keyring / libsecret).
   Accepts any URL yt-dlp accepts (e.g.
   `https://www.youtube.com/watch?v=NNvemNmCYbQ`) — don't validate/parse URLs
   ourselves, hand them straight to yt-dlp.
2. **Transcribe** — `whisper` turns the audio into a timestamped transcript.
3. **Summarize** — the transcript is piped to `claude -p` (the default) with a
   prompt that emits a self-contained HTML page with three expandable sections.
   The summarizer is swappable: any command that reads the transcript on stdin
   and writes HTML to stdout works (`--agent-cmd`), so a custom agent/harness can
   replace `claude -p`.

## Output shape

The generated HTML has three collapsible (`<details>`) sections:

- **TLDR** — 1–2 paragraphs, freely rephrased.
- **Mid level** — mostly exact phrases from the video, each with a timestamp;
  rephrase only when strictly necessary. Arbitrary length.
- **Full** — the complete transcription, split into readable sections with the
  most important phrases/words emphasized (`<strong>` / `<mark>`).

## Conventions (must follow)

- **Python 3.14+**, run everything through **`uv`** (`uv run ...`, `uv sync`).
- **Do not overengineer.** Prefer plain functions and `subprocess` over
  abstractions, plugin systems, or class hierarchies. No new dependency unless it
  removes real complexity.
- Formatting/linting via **ruff** — single quotes, line length 120, 4-space
  indent. Type-checked with **pyrefly**.
- **pre-commit** must pass before any commit: `uv run pre-commit run --all-files`.
- Shell out to external tools (`yt-dlp`, `whisper`, `claude`) rather than
  reimplementing them. Treat them as the interface.

## Layout

```
video_summarizer/
  __init__.py
  cli.py          # argument parsing + orchestration
  download.py     # yt-dlp wrapper (cookies-from-browser brave)
  transcribe.py   # whisper wrapper -> timestamped segments
  summarize.py    # build prompt, call `claude -p`, write HTML
  prompt.md       # the summarization prompt template
  _run.py         # shared subprocess helper
pyproject.toml
README.md
```

## Working agreements

- Keep each stage independently runnable and inspectable. Intermediate artifacts
  (audio file, transcript JSON/text) are written to a working dir so a failed run
  can be resumed and so another agent can consume the transcript directly.
- When another agent only needs the text (to summarize itself), use
  `--transcript-only` and read the transcript instead of invoking `claude -p`.
- Verify changes by running the real pipeline on a short clip, not just unit
  tests. External tools are the hard part — exercise them.

## How agents invoke the tool

See `README.md` for full usage. Quick reference:

```bash
uv run vsum <video-url>                      # full pipeline -> ./out/<id>/summary.html
uv run vsum <video-url> --transcript-only    # stop after transcription
uv run vsum <video-url> --agent-cmd 'CMD'    # swap claude -p for a custom harness
```
