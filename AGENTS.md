# AGENTS.md

Guidance for AI agents (and humans) working in this repository.

## What this project is

A small CLI that downloads a video, transcribes it, and produces a structured
HTML summary — plus, on top of it, a personal listening curator: a recommender
(`vsum-recommend`), a markdown knowledge base derived from feedback events
(`vsum-kb`), research agents (`vsum-research`), an evaluation harness
(`vsum-eval`), ad-segment marking (`vsum-segments`), server-side jobs
(`/api/jobs`), a web UI / phone API (`vsum-web`) and an Android queue player.
Design: `guides/discovery-design.html`; the core pipeline is deliberately
simple — three stages glued together, no framework:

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
  cli.py             # vsum: argument parsing + orchestration
  pipeline.py        # process(url): download -> segments (SponsorBlock) -> transcribe -> segments (LLM) -> summarize -> claims
  download.py        # yt-dlp wrapper; meta.json {id,title,url,upload_date,channel,published_at}
  transcribe.py      # whisper wrapper -> timestamped segments (CUDA, CPU fallback)
  summarize.py       # build prompt, call `claude -p`, write HTML
  prompt.md          # the summarization prompt template
  claims.py          # claims.json (key claims + references) per run; vsum-claims backfill|show
  claims_prompt.md   # the claims-extraction prompt
  segments.py        # segments.json (sponsor/selfpromo/... ranges): SponsorBlock hash-prefix API + LLM fallback; vsum-segments backfill|show
  segments_prompt.md # the ad-segment prompt over the timestamped transcript
  jobs.py            # single-flight background jobs curate|research|reconcile: out/jobs/<kind>.{lock,json,log}, queued follow-up,
                     #   `then` chains (research -> reconcile -> curate), schedules (reconcile then curate); lock sentinel
                     #   {pid,host,started}, MAX_AGE per kind (process-group kill), status stale flag, running->failed on restart
  webapp.py          # vsum-web: FastAPI API, /api/manifest, /api/feedback/events|audio (whisper worker), /api/jobs, --curate-at/--curate-every
  nav.py             # /api/nav tree (Mine / Runs) and safe /api/ls listing
  ui/index.html      # the single-file web UI (vanilla JS, hash-routed)
  feedback.py        # events.jsonl append (flock, dedupe, ISO ts), effective_state fold, audio receipts
  kb.py              # vsum-kb: out/kb/ vault (videos/ topics/ channels/ asks/ profile.md rules.md research/), context(),
                     #   folds the reconcile.json overlay (topic aliases, summaries, profile lines) into every rebuild
  reconcile.py       # vsum-kb reconcile: agent brief -> validated merge_topics/close_asks/topic_notes/profile ->
                     #   kb/reconcile.json + ask_done events + append-only kb/reconcile.md changelog (best effort, exit 0)
  reconcile_prompts/ # brief.md (the reconcile agent's brief + output contract)
  sources.py         # Candidate + feed Sources (RSS, trusted, related, adapters) and the stage-1 prefilter / rules.md
  research.py        # vsum-research: questions from the vault, runners claude/pi/codex, research notes
  evaluate.py        # vsum-eval: Spearman / top-N / per-source precision, proposed rules, out/eval/<date>.html
  recommend.py       # vsum-recommend: sources -> prefilter -> batched rank -> picker (hours budget) -> audio-first summarize -> assess -> digest
  recommend_prompts/ # profile.md, rank.md, assess.md
  research_prompts/  # brief.md (one brief for every research agent)
  _run.py            # shared subprocess helper
.agents/skills/      # agent skills (Codex/Gemini/Copilot read this); .claude/skills is a symlink to it —
                     #   add new skills here, never inside .claude/
android/             # Kotlin/Compose listen-queue app (see android/README.md)
guides/              # never committed: discovery-design.html, listen-queue-plan.html, playbook, reviews, handoff.md
tests/               # pytest (test_claims, test_download, test_evaluate, test_feedback, test_jobs, test_kb, test_recommend,
                     #   test_reconcile, test_research, test_segments, test_sources, test_summarize, test_webapp);
                     #   tests/ui/*.test.mjs run with `node --test tests/ui/*.test.mjs`
```

## Working agreements

- Keep each stage independently runnable and inspectable. Intermediate artifacts
  (audio file, transcript JSON/text) are written to a working dir so a failed run
  can be resumed and so another agent can consume the transcript directly.
- When another agent only needs the text (to summarize itself), use
  `--transcript-only` and read the transcript instead of invoking `claude -p`.
- Verify changes by running the real pipeline on a short clip, not just unit
  tests. External tools are the hard part — exercise them.
- Feedback is **append-only events** (`out/feedback/events.jsonl`); everything
  derived (vault, manifest, retirement) is rebuilt from them through
  `feedback.effective_state`. Never edit `out/kb/` by hand except `rules.md`.
- Secrets (`KIMI_API_KEY`, proxies) only via the gitignored `.envrc`; never
  print them. On this host use `/usr/bin/grep` / `/usr/bin/curl` and never
  `pkill -f` (the rtk hook garbles wrapped commands).
- Before a commit: `uv run pytest -q`, `node --test tests/ui/*.test.mjs`,
  `uv run pre-commit run --all-files`; Android: `JAVA_HOME=/opt/android-studio/jbr
  ./gradlew :app:testDebugUnitTest` in `android/`.

## Deploy & container rules

The `video-summarizer` compose service is `restart: always` with the repo
bind-mounted at `/app`; a curate/research job may be running inside it at any
time. An agent once ran `docker compose down && build && up -d` in one call,
was killed between `down` and `up`, and the service stayed down — hence:

- **Never** `docker compose down` / `rm` / `stop` on this service.
- Deploy only via **`make deploy`** (`scripts/deploy.sh`: build first while the
  old container serves, tag the current image `video-summarizer:prev`, job
  guard, `up -d` recreate in place, health + `git.rev` verify, rollback to
  `prev` on failure). Code-only changes (Python/UI, bind-mounted) need only
  **`make restart`**; a rebuild is needed only for `Dockerfile`, `pyproject.toml`
  or `uv.lock` changes.
- Both refuse to proceed while a job is `running` — cancel it with
  **`make stop-job KIND=curate|research|reconcile`** (`DELETE /api/jobs/<kind>`)
  or pass `FORCE=1`. Check **`make status`** (read-only) before any `up -d`.
- Never chain `down`/`build`/`up` in one Bash call; each step is its own command.
- The orchestrator must never `TaskStop` an agent mid-deploy — wait for it to return.
- `rtk` rewrites `docker ps -q`; use `docker ps --format '{{.ID}}'` (the
  scripts use `docker compose ps -q`, which is not rewritten).

## How agents invoke the tool

See `README.md` for full usage. Quick reference:

```bash
uv run vsum <video-url>                      # full pipeline -> ./out/<id>/summary.html
uv run vsum <video-url> --transcript-only    # stop after transcription
uv run vsum <video-url> --agent-cmd 'CMD'    # swap claude -p for a custom harness
```
