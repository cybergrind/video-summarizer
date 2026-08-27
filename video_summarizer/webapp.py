"""FastAPI web UI: queue URLs to transcribe and browse/delete summaries."""

import json
import logging
import math
import re
import shutil
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from video_summarizer.feedback import (
    AUDIO_DIR,
    append_events,
    debounced,
    effective_state,
    latest_positions,
    load_events,
    notes_by_video,
    parse_ts,
    rebuild_kb,
    release_audio_note,
    reserve_audio_note,
    retired_ids,
    validate_event,
)
from video_summarizer.jobs import JOB_KINDS, Jobs, schedule, start_reaper
from video_summarizer.nav import build_nav, list_dir, published_at, run_started
from video_summarizer.pipeline import process
from video_summarizer.segments import duration_of, load_segments, normalize, user_segments
from video_summarizer.summarize import looks_like_html
from video_summarizer.transcribe import transcribe


log = logging.getLogger(__name__)

SUMMARY_HTML = 'summary.html'
META_NAME = 'meta.json'
AUDIO_NAME = 'audio.mp3'
TRANSCRIPT_NAME = 'transcript.json'
CURATOR_NAME = 'curator.json'
AGENTS_DIR = 'agents'
_TITLE_RE = re.compile(r'<title>(.*?)</title>', re.IGNORECASE | re.DOTALL)
_TITLE_PREFIX = re.compile(r'^\s*Video Summary\s*[—:-]\s*', re.IGNORECASE)

# Audio notes (POST /api/feedback/audio): accepted uploads and their on-disk extension.
AUDIO_NOTE_MAX_BYTES = 25 * 1024 * 1024
AUDIO_NOTE_TYPES = {
    'audio/mp4': 'm4a',
    'audio/m4a': 'm4a',
    'audio/x-m4a': 'm4a',
    'audio/aac': 'm4a',
    'audio/ogg': 'ogg',
    'audio/opus': 'ogg',
    'audio/wav': 'wav',
    'audio/x-wav': 'wav',
    'audio/wave': 'wav',
}
AUDIO_NOTE_EXTS = {'m4a', 'ogg', 'wav'}
AUDIO_KINDS = {'note': 'audio_note', 'ask': 'ask'}  # form field `kind` -> appended event type

# Hallucination guard for audio notes: whisper invents these on silence / very short clips.
MIN_SPEECH_S = 1.0
NO_SPEECH_PROB = 0.6
FILLER_RE = re.compile(
    r'^(thank you|thanks|thank you for watching|thanks for watching|you|bye|so|the end|'
    r'субтитры.*|продолжение следует|спасибо за просмотр|спасибо)[\s.!…]*$',
    re.IGNORECASE,
)
ASK_DELAY_S = 30.0  # debounce between an accepted ask and the research job it triggers
ASK_DUP_WINDOW = timedelta(hours=24)  # a repeated ask text inside this window is closed as a duplicate

# Transcriber for audio notes: audio path -> (text, language code).
Transcriber = Callable[[Path], tuple[str, str]]


class AddRequest(BaseModel):
    url: str


class JobRequest(BaseModel):
    hours: float | None = None  # curate: listening budget
    questions: int | None = None  # research: how many questions


def _title(run_dir: Path) -> str:
    """Human-readable title: prefer the yt-dlp title in meta.json, fall back to
    the generated summary's <title>, then the directory name."""
    meta = run_dir / META_NAME
    if meta.is_file():
        try:
            title = json.loads(meta.read_text()).get('title')
        except json.JSONDecodeError, OSError:
            title = None
        if title:
            return title

    summary = run_dir / SUMMARY_HTML
    if summary.is_file():
        match = _TITLE_RE.search(summary.read_text())
        title = _TITLE_PREFIX.sub('', match.group(1).strip()) if match else ''
        if title:
            return title

    return run_dir.name


def _meta_url(run_dir: Path) -> str | None:
    meta = run_dir / META_NAME
    if meta.is_file():
        try:
            return json.loads(meta.read_text()).get('url')
        except json.JSONDecodeError, OSError:
            return None
    return None


def list_videos(out_root: Path, processing: set[str] | None = None) -> list[dict]:
    """Added videos, newest first. status is 'done' once a valid summary exists,
    'processing' while its URL is being worked on, else 'failed' (retryable)."""
    processing = processing or set()
    videos = []
    for run_dir in out_root.iterdir():
        if not run_dir.is_dir():
            continue
        summary = run_dir / SUMMARY_HTML
        meta = run_dir / META_NAME
        # A summary that isn't valid HTML (e.g. a stale "Execution error") counts
        # as not-done, so it shows as failed/processing and offers a retry button.
        done = summary.is_file() and looks_like_html(summary.read_text(errors='ignore'))
        if not done and not meta.is_file():
            continue  # never added through us (e.g. a stray dir)
        if done:
            status = 'done'
        elif _meta_url(run_dir) in processing:
            status = 'processing'
        else:
            status = 'failed'
        mtime = (summary if summary.is_file() else meta).stat().st_mtime
        videos.append(
            {
                'id': run_dir.name,
                'title': _title(run_dir),
                'date': datetime.fromtimestamp(mtime).isoformat(timespec='seconds'),
                'mtime': mtime,
                'status': status,
            }
        )
    return sorted(videos, key=lambda v: v['mtime'], reverse=True)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError, OSError:
        return {}
    return data if isinstance(data, dict) else {}


def _str_list(raw: object) -> list[str]:
    return [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []


def _manifest_item(out_root: Path, run_dir: Path, events: list[dict] | None = None) -> dict | None:
    """One playable agent item (meta.json + audio.mp3), or None. The summary is
    optional: `summarized` is False until a valid summary.html exists (a stale
    invalid one counts as not summarized). `priority` is the effective priority
    (assessed if present, else the ranker's); `ranker_priority` is the original.
    `segments` = segments.json plus the listener's own `ad_mark` spans (source `user`).
    `added_at` = when the item entered the queue: the curator run's start (ISO-8601 UTC,
    derived from the run dir, so it is stable across restarts and shared by the run's items)."""
    summary, meta, audio = run_dir / SUMMARY_HTML, run_dir / META_NAME, run_dir / AUDIO_NAME
    if not (meta.is_file() and audio.is_file()):
        return None
    summarized = summary.is_file() and looks_like_html(summary.read_text(errors='ignore'))
    info = _read_json(meta)
    curator = _read_json(run_dir / CURATOR_NAME)
    assessed = curator.get('assessed') if isinstance(curator.get('assessed'), dict) else {}
    ranker_priority = curator.get('priority')
    reason_tag = curator.get('reason_tag')
    path = run_dir.relative_to(out_root).as_posix()
    video_id = info.get('id') or run_dir.name.split('-')[0]
    duration = duration_of(run_dir)
    return {
        'id': video_id,
        'path': path,
        'run': run_dir.parent.name,
        'topic': curator.get('topic'),
        'priority': assessed.get('priority', ranker_priority) if assessed else ranker_priority,
        'ranker_priority': ranker_priority,
        'verdict': assessed.get('verdict'),
        'assess_reason': assessed.get('reason'),
        # An ask-driven pick (research on an `ask`) carries reason ask:<slug>; the ranker's text moves aside.
        'reason': reason_tag if str(reason_tag).startswith('ask:') else curator.get('reason'),
        'ranker_reason': curator.get('reason'),
        'reason_tag': reason_tag,
        'reason_tags': _str_list(curator.get('reason_tags')),
        'links': _str_list(curator.get('links')),
        'explore': bool(curator.get('explore')),
        'assess_tags': _str_list(assessed.get('reason_tags')),
        'overlaps': _str_list(assessed.get('overlaps')),
        'summarized': summarized,
        'title': _title(run_dir),
        'channel': curator.get('channel') or info.get('channel'),
        'views': curator.get('view_count'),
        'published': curator.get('upload_date') or info.get('upload_date'),
        'published_at': published_at(curator, info),
        'added_at': datetime.fromtimestamp(run_started(run_dir.parent), UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'duration': duration,
        'bytes': audio.stat().st_size,
        'audio_url': f'/out/{path}/{AUDIO_NAME}',
        'transcript_url': f'/out/{path}/{TRANSCRIPT_NAME}',
        'summary_url': f'/out/{path}/{SUMMARY_HTML}',
        'segments': normalize([*load_segments(run_dir), *user_segments(out_root, video_id, events)], duration),
        'position_s': 0,
        'notes': [],
    }


# Shelf life of manifest items: the phone mirrors the manifest, so retiring an item here
# frees its audio on the phone on the next sync (the app evicts rows that left the manifest).
# News-flavoured items go stale fastest; anything the listener started or disputed is kept.
# On top of the TTLs a byte budget drops the oldest runs, so the mirrored audio always fits
# the app's 5 GB default storage cap with headroom for transcripts and summaries.
NEWS_TTL_DAYS = 3
TTL_DAYS = 14
MAX_MANIFEST_BYTES = 4 * 1024**3
NEWS_TOPIC_RE = re.compile(r'news|politic|geopolit|war|sport')
NEWS_TAG = 'significant-news'
RUN_DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}')


def _is_news(item: dict) -> bool:
    """News-flavoured: a newsy topic slug, or the ranker/assessor tagged it significant-news."""
    topic = item['topic'] or ''
    return bool(NEWS_TOPIC_RE.search(topic)) or NEWS_TAG in (*item['reason_tags'], *item['assess_tags'])


def _expired(item: dict, run_name: str, now: datetime) -> bool:
    """Past its shelf life, by the run date in the run dir name (undated runs never expire)."""
    match = RUN_DATE_RE.match(run_name)
    if match is None:
        return False
    run_day = datetime.strptime(match.group(), '%Y-%m-%d').replace(tzinfo=UTC)
    return now - run_day > timedelta(days=NEWS_TTL_DAYS if _is_news(item) else TTL_DAYS)


def list_manifest(out_root: Path, now: datetime | None = None) -> list[dict]:
    """Items under out/agents/*/*/ with meta + audio (summary optional, see
    `summarized`), minus finished/skipped ones, curator rejections (assess verdict
    `skip`, unless the user disputed it), and retired ones (past their TTL or beyond
    MAX_MANIFEST_BYTES, unless started or disputed), joined with the latest progress
    position and note texts. Newest run first; within a run, directory order."""
    agents = out_root / AGENTS_DIR
    if not agents.is_dir():
        return []
    now = now or datetime.now(UTC)
    events = load_events(out_root)
    retired, positions, notes = retired_ids(events), latest_positions(events), notes_by_video(events)
    states = effective_state(events)
    items = []
    kept_bytes = 0
    for run in sorted((d for d in agents.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True):
        for run_dir in sorted(d for d in run.iterdir() if d.is_dir()):
            item = _manifest_item(out_root, run_dir, events)
            if item is None or item['id'] in retired:
                continue
            # an assess-step rejection is never served; a dispute (latest finished|skip|dispute) puts it back
            if item['verdict'] == 'skip' and not (item['id'] in states and states[item['id']].disputed):
                continue
            # age out stale items so the phone evicts their audio; started/disputed ones stay until acted on
            pinned = positions.get(item['id'], 0) > 0 or (item['id'] in states and states[item['id']].disputed)
            if not pinned and (_expired(item, run.name, now) or kept_bytes + item['bytes'] > MAX_MANIFEST_BYTES):
                continue
            kept_bytes += item['bytes']
            item['position_s'] = positions.get(item['id'], 0)
            item['notes'] = notes.get(item['id'], [])
            # the effective rating (any device), so a reinstalled / second phone can sort by it too
            item['rating'] = states[item['id']].rating if item['id'] in states else None
            items.append(item)
    return items


RESERVED_DIRS = {AGENTS_DIR, 'feedback', 'kb', 'eval'}  # never a video: events, vault, runs, reports


def _resolve_run_dir(out_root: Path, video_id: str) -> Path:
    """Resolve out_root/<video_id>, rejecting anything that escapes out_root."""
    run_dir = (out_root / video_id).resolve()
    if run_dir.parent != out_root.resolve():
        raise HTTPException(status_code=400, detail='invalid video id')
    return run_dir


def _video_dir(out_root: Path, video_id: str) -> Path:
    """A directory delete/retry may act on: under out_root, not reserved (feedback/, kb/, agents/,
    eval/), and actually a video (meta.json or summary.html present); 404 otherwise."""
    run_dir = _resolve_run_dir(out_root, video_id)
    if run_dir.name in RESERVED_DIRS or not ((run_dir / META_NAME).is_file() or (run_dir / SUMMARY_HTML).is_file()):
        raise HTTPException(status_code=404, detail='unknown video')
    return run_dir


def _process_logging(url: str, out_root: Path, **opts: object) -> None:
    """Default background runner: run the pipeline and log success/failure so a
    failed job leaves a clear message in the server log instead of disappearing."""
    try:
        process(url, out_root, **opts)  # type: ignore[arg-type]
    except Exception:
        log.exception('Failed to process %s', url)


def is_filler(text: str) -> bool:
    """True for known whisper filler ("Thank you.", "you", "Субтитры …"): treated as no speech."""
    return bool(FILLER_RE.fullmatch(text.strip()))


def speech_text(segments: list[dict]) -> str:
    """Join segment texts, or '' when whisper most likely heard nothing: no segments, less than
    MIN_SPEECH_S of audio, or every segment's no_speech_prob above NO_SPEECH_PROB."""
    if not segments:
        return ''
    try:
        if float(segments[-1].get('end') or 0) < MIN_SPEECH_S:
            return ''
    except TypeError, ValueError:
        pass
    probs = [float(s['no_speech_prob']) for s in segments if isinstance(s.get('no_speech_prob'), int | float)]
    if probs and len(probs) == len(segments) and min(probs) > NO_SPEECH_PROB:
        return ''
    return ' '.join(str(s.get('text') or '').strip() for s in segments if str(s.get('text') or '').strip())


def whisper_transcriber(model: str = 'large-v3-turbo', device: str = 'cuda') -> Transcriber:
    """Audio-note transcriber on the pipeline's whisper path. Whisper's raw output
    lands in a sibling directory named after the file (it carries the language)."""

    def run(audio: Path) -> tuple[str, str]:
        work = audio.with_suffix('')
        work.mkdir(parents=True, exist_ok=True)
        transcribe(audio, work, model=model, device=device)
        raw = _read_json(work / f'{audio.stem}.json')
        segments = raw.get('segments') if isinstance(raw.get('segments'), list) else []
        if not segments:
            segments = json.loads((work / 'transcript.json').read_text())
        text = speech_text(segments)
        return ('' if is_filler(text) else text), str(raw.get('language') or '')

    return run


def ask_key(text: str) -> str:
    """Normalized ask text for duplicate detection: casefolded, whitespace collapsed."""
    return ' '.join(text.split()).casefold()


def duplicate_of(ask: dict, events: list[dict], window: timedelta = ASK_DUP_WINDOW) -> str | None:
    """Id of an earlier ask with the same normalized text (and the same `video` binding, if any)
    within `window` of this one, else None."""
    key = ask_key(ask.get('text') or '')
    ts = parse_ts(ask.get('ts'))
    if not key or ts is None:
        return None
    for e in events:
        if e.get('type') != 'ask' or e.get('id') == ask.get('id') or ask_key(e.get('text') or '') != key:
            continue
        if (e.get('video') or None) != (ask.get('video') or None):
            continue
        other = parse_ts(e.get('ts'))
        if other is not None and other <= ts and ts - other <= window:
            return str(e['id'])
    return None


def _audio_note_ext(upload: UploadFile) -> str | None:
    ext = Path(upload.filename or '').suffix.lstrip('.').lower()
    if ext in AUDIO_NOTE_EXTS:
        return ext
    return AUDIO_NOTE_TYPES.get((upload.content_type or '').split(';')[0].strip().lower())


def create_app(
    out_root: Path,
    runner: Callable[[str], object] | None = None,
    transcriber: Transcriber | None = None,
    on_events: Callable[[], object] | None = None,
    jobs: Jobs | None = None,
    ask_delay: float = ASK_DELAY_S,
) -> FastAPI:
    """`runner` processes a queued URL, `transcriber` turns an audio note into
    (text, lang) (default: whisper), `on_events` fires after every accepted event
    batch (default: debounced out/kb rebuild, see feedback.rebuild_kb). `jobs` runs
    the curate/research jobs (default: CLI subprocesses, see jobs.py); an accepted
    ask schedules research + curate after `ask_delay` seconds."""
    out_root.mkdir(parents=True, exist_ok=True)
    base_runner = runner if runner is not None else (lambda url: _process_logging(url, out_root))
    transcribe_note = transcriber if transcriber is not None else whisper_transcriber()
    events_changed = on_events if on_events is not None else debounced(lambda: rebuild_kb(out_root))
    jobs = jobs if jobs is not None else Jobs(out_root)
    if jobs.on_done is None:
        jobs.on_done = lambda kind, ok: events_changed()  # research appends ask_done: refresh the vault

    # An ask must not wait for research: a fast curate (one rank batch around the ask text, no
    # summaries) lands new videos within minutes, then the full curate, research the ask in
    # parallel, reconcile the vault (close the ask, link the note), then curate once more with the
    # research notes in the vault. A second curate while one runs is queued, not lost.
    pending_asks: list[str] = []  # ask texts accepted since the last on_ask (coalesced into one fast lane)
    pending_lock = threading.Lock()

    def on_ask() -> None:
        with pending_lock:
            texts, pending_asks[:] = list(pending_asks), []
        jobs.submit('curate', {'fast': True, 'ask': '; '.join(texts)})
        jobs.submit('curate', {})
        jobs.submit('research', {'questions': 1}, then=[('reconcile', {}), ('curate', {})])

    ask_received = debounced(on_ask, delay=ask_delay)
    processing: set[str] = set()  # URLs currently being worked on (for live status)

    def after_events(events: list[dict]) -> None:
        """Vault refresh; a new ask starts the fast lane + research unless the same text was asked
        in the last ASK_DUP_WINDOW (then it is closed at once as `duplicate-of:<id>`)."""
        events_changed()
        asks = [e for e in events if e.get('type') == 'ask' and e.get('text')]
        if not asks:
            return
        known = load_events(out_root)
        fresh = []
        for ask in asks:
            dup = duplicate_of(ask, known)
            if dup is None:
                fresh.append(ask)
                continue
            log.info('ask %s duplicates %s; closing it', ask['id'], dup)
            append_events(
                out_root,
                [
                    {
                        'id': str(uuid.uuid4()),
                        'ts': datetime.now(UTC).isoformat(timespec='seconds'),
                        'video': None,
                        'device': 'server',
                        'type': 'ask_done',
                        'ask': ask['id'],
                        'note': f'duplicate-of:{dup}',
                    }
                ],
            )
            events_changed()
        if fresh:
            with pending_lock:
                pending_asks.extend(str(a['text']).strip() for a in fresh)
            ask_received()

    def transcribe_audio_note(event: dict, audio: Path) -> None:
        """Background: transcribe, then append the audio_note / ask event. A failed or
        empty transcription still records the event (empty text + error) so the clip is
        never lost and the app can show what happened."""
        try:
            text, lang = transcribe_note(audio)
            event = {**event, 'text': text, 'lang': lang}
            if is_filler(text):
                log.warning(
                    '%s transcription of %s is whisper filler %r; recording no speech', event['type'], audio, text
                )
                event.update(text='', error='no speech')
            elif not text:
                log.warning('%s transcription of %s is empty', event['type'], audio)
                event['error'] = 'empty transcript'
        except Exception as exc:
            log.exception('%s transcription failed for %s', event['type'], audio)
            event = {**event, 'text': '', 'lang': '', 'error': str(exc)}
        append_events(out_root, [event])
        release_audio_note(out_root, event['id'])
        after_events([event])

    def run(url: str) -> None:
        processing.add(url)
        try:
            base_runner(url)
        finally:
            processing.discard(url)

    app = FastAPI(title='video-summarizer')

    @app.get('/api/videos')
    def get_videos() -> list[dict]:
        return list_videos(out_root, processing)

    @app.post('/api/videos', status_code=202)
    def add_video(req: AddRequest, background: BackgroundTasks) -> dict:
        background.add_task(run, req.url)
        return {'status': 'accepted', 'url': req.url}

    @app.post('/api/videos/{video_id}/retry', status_code=202)
    def retry_video(video_id: str, background: BackgroundTasks) -> dict:
        meta = _video_dir(out_root, video_id) / META_NAME
        if not meta.is_file():
            raise HTTPException(status_code=404, detail='unknown video')
        try:
            url = json.loads(meta.read_text())['url']
        except (json.JSONDecodeError, KeyError, OSError) as exc:
            raise HTTPException(status_code=422, detail='no URL recorded for this video') from exc
        # force=False: download/transcript are cached, so this resumes at the failed step.
        background.add_task(run, url)
        return {'status': 'accepted', 'id': video_id}

    @app.delete('/api/videos/{video_id}')
    def delete_video(video_id: str) -> dict:
        shutil.rmtree(_video_dir(out_root, video_id))
        return {'status': 'deleted', 'id': video_id}

    @app.get('/api/manifest')
    def get_manifest(device: str = '') -> list[dict]:
        return list_manifest(out_root)

    @app.post('/api/feedback/events')
    def post_events(events: list[dict]) -> dict:
        for event in events:
            if (error := validate_event(event)) is not None:
                raise HTTPException(status_code=422, detail=error)
        accepted = append_events(out_root, events)
        if events:
            after_events(events)
        return {'accepted': accepted}

    @app.get('/api/jobs')
    def get_jobs() -> dict:
        return jobs.status()

    @app.post('/api/jobs/{kind}', status_code=202)
    def post_job(kind: str, req: JobRequest | None = None) -> dict:
        if kind not in JOB_KINDS:
            raise HTTPException(status_code=404, detail=f'unknown job kind; one of {", ".join(JOB_KINDS)}')
        opts = {k: v for k, v in (req.model_dump() if req else {}).items() if v is not None}
        return jobs.submit(kind, opts)

    @app.delete('/api/jobs/{kind}')
    def delete_job(kind: str) -> dict:
        if kind not in JOB_KINDS:
            raise HTTPException(status_code=404, detail=f'unknown job kind; one of {", ".join(JOB_KINDS)}')
        try:
            return jobs.cancel(kind)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get('/api/feedback/events')
    def get_events(video: str | None = None) -> list[dict]:
        events = load_events(out_root)
        return events if video is None else [e for e in events if e.get('video') == video]

    @app.post('/api/feedback/audio', status_code=202)
    async def post_audio_note(
        background: BackgroundTasks,
        audio: Annotated[UploadFile, File()],
        device: Annotated[str, Form()],
        video: Annotated[str | None, Form()] = None,
        position_s: Annotated[float | None, Form()] = None,
        kind: Annotated[str, Form()] = 'note',
        ts: Annotated[str | None, Form()] = None,
        id: Annotated[str | None, Form()] = None,
    ) -> dict:
        if kind not in AUDIO_KINDS:
            raise HTTPException(status_code=422, detail=f'kind must be one of {", ".join(sorted(AUDIO_KINDS))}')
        if not device:
            raise HTTPException(status_code=422, detail='device is required')
        if kind == 'note' and (not video or position_s is None or not math.isfinite(position_s) or position_s < 0):
            raise HTTPException(status_code=422, detail='video, device and a finite position_s >= 0 are required')
        ext = _audio_note_ext(audio)
        if ext is None:
            raise HTTPException(status_code=415, detail='audio must be m4a, ogg or wav')
        event_id = id or str(uuid.uuid4())
        data = await audio.read(AUDIO_NOTE_MAX_BYTES + 1)
        if len(data) > AUDIO_NOTE_MAX_BYTES:
            raise HTTPException(status_code=413, detail=f'audio larger than {AUDIO_NOTE_MAX_BYTES} bytes')
        rel = AUDIO_DIR / f'{uuid.uuid4()}.{ext}'
        event = {
            'id': event_id,
            'ts': ts or datetime.now(UTC).isoformat(timespec='seconds'),
            'video': video or None,
            'device': device,
            'type': AUDIO_KINDS[kind],
            'audio_path': rel.as_posix(),
        }
        if kind == 'note':
            event['position_s'] = position_s
        # Reserve the id durably before anything slow: a retry (same client id) while the first
        # upload is still transcribing gets the same id/path back and schedules nothing.
        record, created = reserve_audio_note(out_root, event)
        if not created:
            status = 'known' if 'text' in record else 'pending'
            return {'id': event_id, 'status': status, 'audio_path': record.get('audio_path')}
        path = out_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        background.add_task(transcribe_audio_note, event, path)
        return {'id': event_id, 'status': 'accepted', 'audio_path': rel.as_posix()}

    @app.get('/api/nav')
    def get_nav() -> dict:
        return build_nav(out_root, processing, _title)

    @app.get('/api/ls')
    def get_ls(path: str = '') -> list[dict]:
        return list_dir(out_root, path)

    @app.get('/browse/{path:path}')
    def browse(path: str = '') -> RedirectResponse:
        return RedirectResponse(f'/#/{path}')

    @app.get('/', response_class=HTMLResponse)
    def index() -> str:
        return UI_HTML.read_text()

    # Serve the generated artifacts so the list can link to each summary.html.
    app.mount('/out', StaticFiles(directory=out_root), name='out')
    return app


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(prog='vsum-web', description='Web UI for video-summarizer.')
    parser.add_argument('--host', default='0.0.0.0', help='interface to bind (default: 0.0.0.0, all)')
    parser.add_argument('--port', type=int, default=8101, help='port (default: 8101)')
    parser.add_argument('--out', type=Path, default=Path('out'), help='output root (default: ./out)')
    parser.add_argument('--whisper-model', default='large-v3-turbo', help='whisper model (default: large-v3-turbo)')
    parser.add_argument('--whisper-device', default='cuda', help='auto|cpu|cuda (default: cuda)')
    parser.add_argument('--curate-at', default=None, help='run the curate job daily at HH:MM local (default: off)')
    parser.add_argument('--curate-every', type=float, default=None, help='run the curate job every N hours (off)')
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', datefmt='%H:%M:%S'
    )

    def runner(url: str) -> None:
        _process_logging(url, args.out, whisper_model=args.whisper_model, whisper_device=args.whisper_device)

    jobs = Jobs(args.out)
    schedule(jobs, args.curate_at, args.curate_every)
    start_reaper()  # as the container's pid 1 we inherit the job CLIs' unwaited git/sh children
    app = create_app(
        args.out, runner=runner, transcriber=whisper_transcriber(args.whisper_model, args.whisper_device), jobs=jobs
    )
    uvicorn.run(app, host=args.host, port=args.port)


UI_HTML = Path(__file__).with_name('ui') / 'index.html'
