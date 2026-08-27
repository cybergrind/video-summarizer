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

### Commands at a glance

| command | what it does | details |
|---|---|---|
| `vsum <url>` | download → transcribe → summarize one video (+ `claims.json`) | **Usage** |
| `vsum-web` | FastAPI web UI + the phone API (`/api/manifest`, `/api/feedback/*`, `/api/jobs`), scheduled curate runs | **Web UI**, **Jobs** |
| `vsum-recommend` | the curator: candidates → stage-1 filter → LLM ranking → picker → audio-first summaries → assessment → digest | **Curator and listen queue** |
| `vsum-kb rebuild\|show\|context` | derive the markdown vault `out/kb/` from events + artifacts | **Knowledge base** |
| `vsum-claims backfill\|show` | key claims / references for runs summarized before claims existed | **Claims** |
| `vsum-segments backfill\|show` | ad / self-promo ranges per run (SponsorBlock, LLM fallback) → `segments.json`, auto-skipped by the app | **Segments** |
| `vsum-research questions\|run` | form questions from the vault, run claude / pi (Kimi K3) / codex, write research notes | **Research and feed sources** |
| `vsum-eval` | replay runs against your feedback: Spearman, top-5, per-source precision, proposed rules | **Evaluation** |

The Android app in `android/` (see `android/README.md`) is the listening client:
offline queue, background playback, and every kind of feedback (rating, tags,
positioned text and voice notes, asks, disputes).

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
  claims.json       # 5–10 key claims (news|evergreen) + references, for the knowledge base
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

### Claims

After each summary a second, small `claude -p` call reads the transcript (head
and tail, ≤40 KB) plus the summary and writes `claims.json`:

```json
{"claims": [{"text": "...", "kind": "news" | "evergreen"}],
 "references": [{"kind": "talk" | "person" | "paper" | "url" | "video", "text": "...", "url": "..." | null}],
 "lang": "en"}
```

A failure here is logged and never fails the summary. Prompt:
`video_summarizer/claims_prompt.md`. For runs summarized before this existed:

```bash
uv run vsum-claims backfill [--out out] [--limit N] [--force]   # newest first, skips dirs that already have claims.json
uv run vsum-claims show out/<run-dir>
```

### Segments (ads inside the video)

Every video also gets `segments.json` next to `audio.mp3` marking the parts a
listener may skip. Right after the download the pipeline asks
[SponsorBlock](https://sponsor.ajay.app) (plain `urllib`, 5 s timeout, no proxy,
privacy-preserving hash-prefix endpoint; 404 = no data). Only when SponsorBlock
knows no `sponsor`/`selfpromo` for the video, one small `claude -p` call reads
the timestamped transcript (≤60 KB, head and tail) after transcription and
marks sponsor reads / self-promo / "like and subscribe" blocks:

```json
{"segments": [{"start_s": 12.0, "end_s": 58.5, "category": "sponsor", "source": "sponsorblock",
               "confidence": 0.9, "label": null}],
 "source_notes": "sponsorblock: 1 segment(s); llm: skipped (sponsorblock has ads)",
 "sponsorblock": "done", "llm": "skipped"}
```

Categories: `sponsor | selfpromo | interaction | intro | outro | preview | filler`
(the LLM only emits the first three). Segments are sorted, non-overlapping
(overlaps merged), at least 3 s long and clamped to the video duration. The
`sponsorblock` / `llm` fields record `not-run | done | skipped | error` so a
failed lookup is retried on the next call and the LLM is never called twice.
Failures are logged and never fail the run. The web manifest exposes the list as
`segments` per item. Prompt: `video_summarizer/segments_prompt.md`.

```bash
uv run vsum-segments backfill [--out out] [--limit N] [--force] [--no-llm]   # newest audio first, skips dirs with segments.json
uv run vsum-segments show out/<run-dir>
```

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
`GET/POST /api/videos`, `POST /api/videos/{id}/retry`, `DELETE /api/videos/{id}`
(delete/retry act only on real video directories — `feedback/`, `kb/`, `agents/`,
`eval/` and anything without `meta.json`/`summary.html` answer 404),
`GET /api/manifest` + `GET/POST /api/feedback/events` + `POST /api/feedback/audio`
(phone sync, see **Feedback** below), `GET /api/jobs` + `POST`/`DELETE /api/jobs/{curate|research}`
(background jobs, see **Jobs** below).
Files are served read-only under `/out/`.

### Jobs: curate / research from the server

The server runs the curator and the research agents itself, so the queue stays
fresh without a terminal:

```bash
/usr/bin/curl -X POST http://video.lan/api/jobs/curate                      # a curate run (vsum-recommend)
/usr/bin/curl -X POST http://video.lan/api/jobs/curate -H 'content-type: application/json' -d '{"hours": 2}'
/usr/bin/curl -X POST http://video.lan/api/jobs/research                    # research open asks (vsum-research run)
/usr/bin/curl http://video.lan/api/jobs                                     # status of both
/usr/bin/curl -X DELETE http://video.lan/api/jobs/curate                    # cancel the running curate (kills its process group; 404 when idle)
```

- `POST /api/jobs/{kind}` answers `202` with the job status: `{"kind", "state":
  waiting|running|done|failed, "started", "finished", "error", "opts",
  "queued", "progress", "counts"}`. One job per kind runs at a time; a second
  `POST` while it runs queues exactly one follow-up (latest body wins).
  Optional body: `{"hours": N}` for curate, `{"questions": N}` for research.
- `GET /api/jobs` returns `{"curate": {...}, "research": {...}}`; `progress` is
  the last log line, `counts` is `{"run", "picks", "summarized"}` for curate and
  `{"open_asks", "notes"}` (notes written today) for research.
- On disk: `out/jobs/<kind>.json` (status), `out/jobs/<kind>.log` (the CLI's
  output) and `out/jobs/<kind>.lock` — the same lock `vsum-recommend` /
  `vsum-research` take, so a manual run and the server never overlap (the CLI
  exits 2 with "another run is in progress" instead).
- **Asks are processed as they arrive**: every accepted `ask` event (typed, or
  an audio ask once transcribed) schedules a research job ~30 s later, followed
  automatically by a curate run, so the picks for the ask (tagged
  `reason: ask:<slug>` in the manifest) reach the phone on the next sync as soon
  as their audio is downloaded.
- **Freshness on a schedule**: `vsum-web --curate-at 06:30` runs curate daily at
  06:30 (server local time), `--curate-every 6` every 6 hours (both off by
  default for a bare `vsum-web`, combinable). **The Docker container curates
  every 4 h by default** (`docker-compose.yaml` passes `--curate-every
  ${CURATE_EVERY:-4}`; set `CURATE_EVERY` in `.env` to change it, `0` disables).
  Or use cron against the endpoint:

  ```cron
  30 6 * * *  /usr/bin/curl -fsS -X POST http://video.lan/api/jobs/curate >/dev/null
  ```

- Audio notes/asks have a hallucination guard: clips with under 1 s of speech,
  segments whisper flags as no-speech, or known whisper filler ("Thank you.",
  "you", "Субтитры …") are stored as `text: ""` with `error: "no speech"` and
  never trigger research.

## Curator and listen queue

`vsum-recommend` builds a daily listening digest: it reads your YouTube history
and local summaries into `profile.md`, collects fresh candidates
(`:ytrec`, `:ytsubs`, Google-Trends topics for `--geo`, RSS/trusted channels,
research notes), and ranks them in two stages:

1. **Stage 1 (code)** — `sources.prefilter`: drops everything you were already
   exposed to (events, vault, local artifacts), `rules.md` blocks, and items
   outside the duration bounds (`--max-minutes`, default 240).
2. **Stage 2 (LLM)** — `claude -p` over `recommend_prompts/rank.md` with the
   vault context (`vsum-kb context --for rank`: rules first, profile, topic
   notes with examples, open asks) plus the history profile, in batches of
   `--batch` (30) candidates merged by priority. Every pick gets a canonical
   `topic` slug (existing `kb/topics/*.md` slugs are reused), 1–3 `reason_tags`
   from a controlled list (`matches-profile`, `trusted-channel`, `asked`,
   `research-agreed`, `explore`, `off-profile`, `significant-news`,
   `likely-clickbait`, `second-hand`, `below-level`), a one-line `reason` and
   optional vault `links`.

The **picker** then fills an hours budget (`--hours`, default 5.0) by priority
— unknown durations count as 20 min, an item that does not fit is skipped so a
shorter one further down can still make it — and reserves `--explore` (0.15)
of the budget for picks tagged `explore`/`off-profile`. Freshness is a mild
preference at both stages: the ranker sees each candidate's `published_at` and
age (`5h ago` / `3d ago`) and is told to prefer the newer of two comparable
items, and the picker fills at least `--fresh-share` (0.5, `0` = off) of the
main budget first from items published within 48 h (when that many exist —
otherwise it takes whatever fresh items there are), breaking equal priorities
newest-first. Two diversity rules keep
a queue from being three videos of one feed on one topic: at most
`--max-per-channel` (default 2, `0` = off) picks per channel, and each pass
takes the best-priority candidate that still fits from the least-represented
topic / source-family / duration-bin bucket (falls back to plain best-by-priority
once a single bucket is left), and long items may take at most `long_share`
(0.4) of the budget, so one 135-minute talk cannot eat half the queue. The log
and the digest report a "diversity" line (distinct channels / topics / sources
and the duration mix in the budget). Candidate volume is set by `--rec` (100
from `:ytrec`), `--subs` (60 from `:ytsubs`), `--per-topic` (6 per trend topic)
and `--search-areas` (6 profile interest areas searched on YouTube, `0` = off);
ranking batches run in parallel and a batch that times out is retried once,
then skipped, so one slow call no longer kills the run. Picks inside the budget
get audio downloaded first, then transcript/summary in priority order, then an
**assessment** step per summary (`recommend_prompts/assess.md`): vault
context, the TL;DR, the key claims of your local videos on the same topic, and
your recent feedback turn into `boost`/`keep`/`demote`/`skip` with
`reason_tags` and `overlaps` (wikilinks of the videos it re-tells). A skip
resting only on overlaps you `dispute`d earlier is not applied. Everything is
cached per run directory:

```bash
uv run vsum-recommend                                        # new run out/agents/<date>-<hex>/
uv run vsum-recommend --run out/agents/2026-08-20-d529       # resume
uv run vsum-recommend --hours 2 --explore 0.1 --summarize 5  # smaller budget, cap the pipeline at 5
VSUM_PROXY='socks5h://user:pass@host:port' uv run vsum-recommend        # region search via proxy
```

Each pick lives in `out/agents/<run>/<id>-<slug>/` with the usual artifacts
plus `curator.json` (`priority`, `channel`, `reason`, `topic`, `reason_tags`,
`explore`, `links`, `sources`, `evidence`, `upload_date`, `published_at`,
`assessed{verdict, priority, reason, reason_tags, overlaps}`); `picks.json`
carries the same ranker fields plus `summarize`. `GET /api/manifest` lists
every item that has audio (summarized or not) with its effective priority,
verdict, `topic`, `reason_tags`, `links` (the ranker's vault evidence),
`explore`, `assess_tags`, `overlaps`, `published` (upload day, `YYYYMMDD`) and
`published_at` (full ISO-8601 UTC instant — from yt-dlp's `timestamp` or the
RSS `<published>`; when only the day is known it is that day at 00:00 UTC, so
ages can then read up to 24 h too old), minus items you finished or skipped (a later `dispute` brings an
item back; see **Feedback**). Items also age out: news-flavoured picks (topic slug
matching `news|politic|geopolit|war|sport`, or the `significant-news` tag) leave the
manifest 3 days after their run, everything else after 14, and beyond a 4 GiB total
the oldest runs are dropped too — except items you started or disputed, which stay
until finished/skipped (`NEWS_TTL_DAYS` / `TTL_DAYS` / `MAX_MANIFEST_BYTES` in
`webapp.py`). The phone mirrors the manifest and evicts audio of rows that left it,
so this keeps the app inside its 5 GB storage cap. The Android app in `android/`
syncs from it and posts feedback events (see below). The digest (`digest.html`) shows topic and tags
per pick, a "From your asks" section and **proposed rules** (see below). See `android/README.md`,
`guides/listen-queue-plan.html` and `guides/discovery-design.html` for the design.

## Feedback

Humans and devices only ever **append events**; everything derived (the
`out/kb/` vault, manifest positions, retirement) is rebuilt from them. Events
live in `out/feedback/events.jsonl`, one JSON object per line, deduped by `id`
(re-posting is idempotent); the server adds `received`.

Common fields: `id` (client uuid), `ts` (ISO-8601, validated; compared as UTC
instants, equal instants keep file order), `video` (YouTube id), `device`,
`type`. Optional fields may be sent as `null`; numbers must be finite.

All derived state comes from **one fold** (`feedback.effective_state`): per
video, the latest of `finished` / `skip` / `dispute` decides retirement — a
`dispute` un-retires and marks the video `disputed` (the vault note gets
`exposure: disputed`, `disputed: true`); the manifest, stage-1 exposure
(`vsum-recommend`, `vsum-research`), the evaluation and the vault all read it,
so a disputed video stays rankable even if it is in your YouTube history, your
local `out/`, or an older vault note. A later `skip`/`finished` retires it
again.

| type         | fields beyond the common ones                                   | effect |
|--------------|-----------------------------------------------------------------|--------|
| `downloaded` | —                                                               | — |
| `progress`   | `pos_s` (number)                                                | manifest `position_s` |
| `finished`   | —                                                               | retires the item from the manifest |
| `skip`       | —                                                               | retires the item from the manifest |
| `rating`     | `value` (int 1–10)                                              | assess history |
| `note`       | `text`, optional `position_s` (number ≥ 0)                      | manifest `notes`, assess history |
| `audio_note` | `audio_path`, `text` (transcript), `position_s`, `lang`         | written by the server, see below |
| `ask`        | `text`; `video` optional/null (home-screen asks); optional `audio_path`, `lang` when recorded as audio (see below) | assess history, `kb/asks/` |
| `ask_done` / `ask_reopen` | `ask` (id of the ask event); `video` optional/null      | resolves / reopens the ask in `kb/asks/` |
| `dispute`    | `verdict` (e.g. `skip`, `demote`), optional `text`              | **un-retires** the video (latest of finished/skip/dispute wins), logged as a counter-example |
| `tag`        | `tag` ∈ `clickbait` `too-basic` `already-knew` `great-author` `more-like-this` | assess history |

- `POST /api/feedback/events` — JSON array of events → `{"accepted": [ids]}`;
  `422` with a reason if any event is malformed (nothing is stored then).
- `GET /api/feedback/events[?video=<id>]` — the log (optionally one video), so
  the app can show audio-note transcripts back.
- `POST /api/feedback/audio` — **multipart** voice clip: form fields `device`,
  optional `kind` (`note`, the default, or `ask`), `video`, `position_s`
  (seconds, ≥ 0), optional `ts` and `id` (client uuid, makes retries
  idempotent), and file part `audio` (`.m4a`/`.ogg`/`.wav`, or
  `audio/mp4|ogg|wav` content type; ≤ 25 MB, else `413`; other content `415`).
  `kind=note` requires `video` and `position_s` and appends an `audio_note`
  event; `kind=ask` records a spoken ask — `video` may be absent/empty (an ask
  not tied to an item) or set, `position_s` is ignored — and appends an `ask`
  event with `text` (transcript), `audio_path` and `lang`. Any other `kind` is
  `422`. Replies `202 {"id", "status": "accepted", "audio_path"}` at once; the
  clip is stored as `out/feedback/audio/<uuid>.<ext>`, transcribed in the
  background on the same whisper path as the pipeline
  (`--whisper-model/--whisper-device`), and the event with `text` and `lang` is
  appended (on failure or an empty transcript `text` is empty and `error` says
  why, so the clip is never lost). Corrections are a new `note`/`ask`. The
  `id` is reserved durably (`out/feedback/audio/pending/<id>.json`) before the
  202, so a retry while transcription is still running answers
  `{"status": "pending"}` with the same id/path and schedules nothing; after it
  completes a retry answers `"known"`. Audio asks show up in `kb/asks/` with the
  transcript as title and a link to the clip.

Appends are deduped and written under a file lock
(`out/feedback/events.jsonl.lock`, `flock`, so the server threads and
`vsum-research` cannot duplicate an id); a corrupt line (e.g. a truncated
append) is skipped with a warning naming its line number, never turned into
"no events". Every accepted batch schedules a debounced (~10 s)
`video_summarizer.kb.rebuild` of the vault, single-flight: one rebuild at a
time, triggers that arrive while one runs coalesce into exactly one follow-up.
If the `kb` module is absent the hook logs and does nothing.

## Knowledge base

`vsum-kb` derives a small markdown vault under `out/kb/` (Obsidian-style
`[[wikilinks]]`, browsable in the web UI) from the feedback events, the
per-video `meta.json` / `curator.json` / `claims.json` and the curator runs'
`picks.json`. It is rebuilt from scratch every time, so it is never edited by
hand — except `kb/rules.md`, your hard rules, which the rebuild creates once
and then leaves alone (and `kb/research/`, written by `vsum-research`). The
rebuild renders into a sibling `out/kb.tmp-<pid>/` and swaps `videos/`,
`topics/`, `channels/`, `asks/` and `profile.md` in by rename, so a failure
mid-build leaves the live vault untouched:

```
out/kb/
  profile.md            taste overview (Want more / Done with / Formats / Channels / Level / Languages)
  rules.md              hand-written, prepended verbatim to every prompt; never regenerated
  topics/<slug>.md      liked / disliked examples as links, trend, last_consumed
  channels/<slug>.md    trust, good / bad examples
  videos/<id>.md        frontmatter (exposure, rating, topics) + your notes + key claims + references
  asks/<date>-<slug>.md `ask` events, status open until an `ask_done` event names them
```

```bash
uv run vsum-kb rebuild                                 # out/kb/ from out/feedback/events.jsonl + artifacts
uv run vsum-kb show videos/abc123                      # print one note by wikilink target
uv run vsum-kb context --for rank --topics rust-async  # rules.md, profile, topic notes, linked notes (budgeted)
```

Exposure (`queued|started|finished|skipped`) comes from progress/finished/skip
events and is never undone by a low rating; ratings ≥7 land under "Liked",
≤4 under "Disliked". Unknown event types are ignored. `context()` is also a
Python function for the ranker.

## Research and feed sources

Discovery is research, not polling (`guides/discovery-design.html` §5–6).
Two layers feed the curator's ranker, both tagged with their `source` so later
ratings can weigh them:

**Feed sources** (`video_summarizer/sources.py`, cheap, no LLM) — a `Source` is
anything with `fetch(ctx) -> list[Candidate]`; `Candidate` is a dataclass
`{id, title, channel, channel_id, url, published, published_at, duration, source, evidence}`
(`published` is the day `YYYY-MM-DD`, `published_at` the full ISO timestamp when the source has one — RSS does; yt-dlp's probe fills `timestamp`/`release_timestamp` later).

| source tag | what |
|---|---|
| `rss:<channel-slug>` | YouTube RSS `feeds/videos.xml?channel_id=…` (no cookies); channel ids from `kb/channels/*.md` (`channel_id:` frontmatter) when known, else matched by name against `:ytsubs` |
| `trusted:<channel-slug>` | same RSS, only channels whose vault note says `trust: trusted` |
| `backcatalog:<channel-slug>` / `related:<video-id>` | for videos rated ≥ 8: the channel's uploads and a yt-dlp title search (best effort, yt-dlp has no related-videos extractor) |
| `ytrec`, `ytsubs`, `trend:<topic>` | adapters over the existing `:ytrec` / `:ytsubs` / Google-Trends fetchers |
| `research:<agent>` | candidates from research notes (below) |

Everything passes the **stage-1 filter** `sources.prefilter(...)` before any LLM
sees it: drops ids already exposed (finished/skipped/rated/queued, YouTube
history, anything with a local `meta.json`), durations outside the bounds
(unknown durations pass and are probed later), known language mismatches,
and channels/topics hard-blocked in `kb/rules.md`; then dedupes across sources,
keeping every source tag and concatenating evidence. `rules.md` block lines:

```
- never channel: <slug>     # slug as in kb/channels/<slug>.md (slugified channel name)
- never topic: <slug>       # dropped when the slug occurs in the slugified title or in the source tag
```

`# ...` comments (whole-line or trailing) are ignored.

`vsum-recommend` calls these automatically (`candidates_extra.json` in the run
dir; RSS rows must be within `--days`, back-catalog/research rows are kept
regardless of age) and shows `evidence` to the ranker.

**Research agents** (`video_summarizer/research.py`) — questions are formed
from the vault: open asks (`kb/asks/*.md`), topics with `trend: rising` or
consumed in the last 30 days, talk/video/paper references in `claims.json` not
yet researched, and a gap check every 14 days. One brief
(`research_prompts/brief.md`: question, `kb.context` rules/profile/topic notes,
exposure list, output contract) goes to every agent in parallel:

| agent | command |
|---|---|
| `claude` | `claude -p --setting-sources "" --tools Write,WebSearch,WebFetch --allowedTools Write,WebSearch,WebFetch` (brief on stdin) |
| `pi` | `pi --provider kimi-coding --model k3 -p --no-session --no-extensions --no-skills --no-prompt-templates --no-context-files --tools bash,write <brief>` (`KIMI_API_KEY` from the environment, e.g. `.envrc`) |
| `codex` | `codex exec --skip-git-repo-check --ephemeral -s workspace-write -C <workdir> -c tools.web_search=true -o <workdir>/codex-last.txt -` (brief on stdin) |

Environment: `VSUM_RESEARCH_AGENTS` (comma-separated) is the default agent set
for `--agents` and for the server's research job (unset: `claude,pi,codex`;
`docker-compose.yaml` sets it to the runners verified inside the image);
`VSUM_PI_BIN` points the `pi` runner at a machine-specific launcher (default:
`pi` from `PATH`); `KIMI_API_KEY` is what that launcher needs (keep it in
`.envrc`, gitignored — `set -a; source .envrc; set +a`); `VSUM_PROXY`
(`socks5h://…`) is the region-search proxy for `vsum-recommend`. Before a run,
every requested agent's binary is looked up on `PATH`: a missing one is logged
as a `WARNING` with the fix (install / `VSUM_PI_BIN` / Docker mount) and listed
under `runners_missing` in the note's `.json` sidecar, so a run that silently
degraded to fewer agents is visible in `out/jobs/research.log`.

All three must produce the same JSON:

```json
{"candidates": [{"url": "…", "title": "…", "why": "…", "evidence_urls": ["…"], "confidence": 0.8}]}
```

(written to the target file; if an agent only prints it, the runner salvages
the JSON from its last message / stdout). URLs are resolved to video ids
(YouTube URL shape first, the yt-dlp probe for other pages), deduped against
exposure, and written to `out/kb/research/<date>-<slug>.md` (frontmatter:
question, kind, agents, failed, candidates, agreed, `ask`/`reason: ask:<slug>`
for asks; one section per agent plus "Agreed by N agents") with a `.json`
sidecar the curator reads. One agent failing never fails the run. Researching
an ask appends an `ask_done` event (`device: research`), so `vsum-kb rebuild`
marks it done.

```bash
uv run vsum-kb rebuild
uv run vsum-research questions                                   # dry run: what would be asked
uv run vsum-research run --questions 1 --agents claude,pi,codex  # research, write notes
uv run vsum-research run --agents claude --timeout 600
```

## Evaluation

`vsum-eval` replays every stored run against what you did afterwards: ranker
priority (and the assessment verdict) of each pick is joined with your rating,
finished/skip and tag events, then it reports Spearman rank correlation of
priority vs rating (negative is good: priority 1 is best), top-5 precision
(share of the judged top-5 picks rated ≥7 or finished), per-source,
per-research-agent and per-verdict precision, and **proposed rules** — e.g.
`clickbait` tagged three times on one channel becomes a `# why (ids)` comment
line followed by `- never channel: <slug>`. Rules are only proposed (here and
in the digest); you confirm one by pasting both lines into `out/kb/rules.md`.

```bash
uv run vsum-eval                                  # out/eval/<date>.html + a table on stdout
uv run vsum-eval --rerank out/agents/2026-08-20-d529   # re-run the current rank.md on that run's cached candidates
uv run vsum-eval --rerank out/agents/2026-08-20-d529 --agent-cmd 'python3 my_ranker.py'   # any stdin-prompt command
```

`--rerank` writes under `out/eval/rerank/<run>/` and shows how the ordering
would change (Spearman old↔new, biggest moves, dropped/added ids); it never
downloads anything.

## Docker

`Dockerfile` + `docker-compose.yaml` run the web UI in a container behind
[Traefik](https://traefik.io/) as `http://video.lan/`:

```bash
make deploy     # build (old container keeps serving) -> job guard -> up -d in place -> verify -> rollback on failure
make restart    # code-only changes (the repo is bind-mounted): job guard -> docker compose restart -> verify
make status     # container, image git.rev label, host HEAD, one line per job (read-only)
make stop-job KIND=curate   # DELETE /api/jobs/curate: kill the running job's process group
```

Rules (see `AGENTS.md`): never `docker compose down/stop/rm` this service (a
job may be running and `restart: always` is what keeps it up); `deploy` and
`restart` abort while a job is `running` unless `FORCE=1`; a rebuild is only
needed for `Dockerfile` / `pyproject.toml` / `uv.lock` changes. `IMAGE_TAG=prev
docker compose up -d` rolls back to the image tagged before the last deploy.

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
- **Agent CLIs**: the image installs `claude` (official installer), Node 24 and
  `npm i -g @openai/codex @earendil-works/pi-coding-agent` (versions pinned via
  the `CODEX_VERSION` / `PI_VERSION` build args) under `/home/app/.local`. Auth
  is never baked in: `~/.claude` + `~/.claude.json` (claude login) and `~/.codex`
  (codex login; read-write because codex refreshes its tokens and writes logs
  there) are mounted from the host, and `KIMI_API_KEY` is passed through from
  the shell that runs `docker compose up` (`${KIMI_API_KEY:-}` in compose;
  direnv loads it from the gitignored `.envrc`, so run compose from a shell
  where it is exported, or `set -a; source .envrc; set +a` first).
  `VSUM_RESEARCH_AGENTS` in compose names the runners that were verified
  end-to-end inside the container; `pi` is used from `PATH` there (`VSUM_PI_BIN`
  is a host-only convenience).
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
