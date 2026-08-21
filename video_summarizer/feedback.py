"""Feedback log: append-only out/feedback/events.jsonl written by the phone / web GUI.

event = {"id": uuid, "ts": ISO-8601, "video": "<yt id>", "device": "pixel", "type": T, ...}
T in EVENT_TYPES; the server adds "received" on append and dedupes by id.
Per-type fields (guides/discovery-design.html §7):
  progress    pos_s (number)
  rating      value (int 1-10)
  note        text, optional position_s (number >= 0)
  audio_note  audio_path, text (transcript), position_s (number >= 0), lang
  ask         text; "video" is optional (home-screen asks are not tied to an item); an ask recorded as
              audio (POST /api/feedback/audio kind=ask) also carries audio_path + lang (transcript in
              text; empty text + error when transcription failed)
  ask_done    ask (id of the ask event); "video" optional — marks the ask resolved in kb/asks/
  ask_reopen  ask (id of the ask event); "video" optional — reopens it
  dispute     verdict (str), optional text — reverses finished/skip retirement for that video
  tag         tag in TAGS
  ad_mark     pos_s (number >= 0): "this was an ad" pressed on the phone at pos_s; optional start_s/end_s
              (numbers >= 0) give the exact span, else segments.user_segments assumes [pos_s-60, pos_s]
Optional fields may be sent as null (the Android client serializes absent optionals as null).

All derived state (manifest retirement, stage-1 exposure, evaluation, the vault) comes from one
fold, `effective_state`: events ordered by UTC instant (`ts`), ties broken by file order; the
latest of finished|skip|dispute decides retirement, a dispute marks the video `disputed`.
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import math
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path


log = logging.getLogger(__name__)

EVENTS_FILE = Path('feedback') / 'events.jsonl'
LOCK_FILE = Path('feedback') / 'events.jsonl.lock'
AUDIO_DIR = Path('feedback') / 'audio'
AUDIO_PENDING_DIR = AUDIO_DIR / 'pending'  # one receipt per reserved audio_note id (removed once appended)
_SAFE_NAME = re.compile(r'[A-Za-z0-9._-]{1,120}')
EVENT_TYPES = {
    'downloaded',
    'progress',
    'finished',
    'skip',
    'rating',
    'note',
    'audio_note',
    'ask',
    'ask_done',
    'ask_reopen',
    'dispute',
    'tag',
    'ad_mark',
}
TAGS = {'clickbait', 'too-basic', 'already-knew', 'great-author', 'more-like-this'}
REQUIRED = ('id', 'ts', 'device', 'type')
VIDEO_OPTIONAL_TYPES = {'ask', 'ask_done', 'ask_reopen'}
REBUILD_DELAY_S = 10.0


def _is_str(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _is_num(value: object) -> bool:
    """A finite int/float (bools and NaN/inf are not numbers here)."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _bad_optional_position(event: dict) -> bool:
    pos = event.get('position_s')
    return pos is not None and (not _is_num(pos) or pos < 0)


def parse_ts(raw: object) -> datetime | None:
    """ISO-8601 `ts` as an aware UTC datetime (naive input counts as UTC); None if malformed."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC)


def validate_event(event: object) -> str | None:
    """Return an error message for a malformed event, None if it is fine."""
    if not isinstance(event, dict):
        return 'event must be an object'
    for key in REQUIRED:
        if not _is_str(event.get(key)):
            return f'missing or invalid {key!r}'
    if parse_ts(event['ts']) is None:
        return "'ts' must be an ISO-8601 timestamp"
    kind = event['type']
    if kind not in EVENT_TYPES:
        return f'unknown type {kind!r}'
    video = event.get('video')
    if not _is_str(video) and not (kind in VIDEO_OPTIONAL_TYPES and video is None):
        return "missing or invalid 'video'"
    if kind == 'progress' and not _is_num(event.get('pos_s')):
        return 'progress needs numeric pos_s'
    if kind == 'rating' and (not isinstance(event.get('value'), int) or not 1 <= event['value'] <= 10):
        return 'rating needs integer value 1-10'
    if kind == 'note':
        if not isinstance(event.get('text'), str):
            return 'note needs text'
        if _bad_optional_position(event):
            return 'note position_s must be a number >= 0'
    if kind == 'audio_note':
        if not _is_str(event.get('audio_path')) or not isinstance(event.get('text'), str):
            return 'audio_note needs audio_path and text'
        if not _is_num(event.get('position_s')) or event['position_s'] < 0:
            return 'audio_note needs numeric position_s >= 0'
        if not isinstance(event.get('lang'), str):
            return 'audio_note needs lang'
    if kind == 'ask':
        if not isinstance(event.get('text'), str) or not (event['text'] or _is_str(event.get('audio_path'))):
            return 'ask needs text'
        for key in ('audio_path', 'lang'):
            if event.get(key) is not None and not isinstance(event[key], str):
                return f'ask {key} must be a string'
    if kind in ('ask_done', 'ask_reopen') and not _is_str(event.get('ask')):
        return f'{kind} needs ask (id of the ask event)'
    if kind == 'dispute':
        if not _is_str(event.get('verdict')):
            return 'dispute needs verdict'
        if event.get('text') is not None and not isinstance(event['text'], str):
            return 'dispute text must be a string'
    if kind == 'tag' and event.get('tag') not in TAGS:
        return f'tag must be one of {", ".join(sorted(TAGS))}'
    if kind == 'ad_mark':
        if not _is_num(event.get('pos_s')) or event['pos_s'] < 0:
            return 'ad_mark needs numeric pos_s >= 0'
        for key in ('start_s', 'end_s'):
            if event.get(key) is not None and (not _is_num(event[key]) or event[key] < 0):
                return 'ad_mark start_s/end_s must be numbers >= 0'
    return None


def load_events(out_root: Path) -> list[dict]:
    """Every well-formed event line, in file order. A corrupt line (e.g. a truncated append) is
    skipped with a warning naming its line number; the log never degrades to "no events"."""
    path = out_root / EVENTS_FILE
    if not path.is_file():
        return []
    events: list[dict] = []
    for n, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            log.warning('%s line %d: skipping corrupt event (%s)', path, n, exc.msg)
            continue
        if isinstance(event, dict):
            events.append(event)
        else:
            log.warning('%s line %d: skipping non-object event', path, n)
    return events


@contextlib.contextmanager
def _locked(out_root: Path) -> Iterator[None]:
    """Exclusive advisory lock on feedback/events.jsonl.lock (serializes dedupe+append across
    threads and processes)."""
    lock = out_root / LOCK_FILE
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def append_events(out_root: Path, events: list[dict]) -> list[str]:
    """Append new events (skipping ids already on disk or repeated in the batch) under the file
    lock. Returns every id in the batch: known ids count as accepted (idempotent)."""
    path = out_root / EVENTS_FILE
    received = datetime.now(UTC).isoformat(timespec='seconds')
    accepted = []
    with _locked(out_root):
        seen = {e['id'] for e in load_events(out_root)}
        with path.open('a+') as fh:
            fh.seek(0, 2)
            if fh.tell() and not _ends_with_newline(path):
                fh.write('\n')  # a truncated last line must not swallow the next event
            for event in events:
                accepted.append(event['id'])
                if event['id'] in seen:
                    continue
                seen.add(event['id'])
                fh.write(json.dumps({**event, 'received': received}, ensure_ascii=False) + '\n')
            fh.flush()
    return accepted


def _ends_with_newline(path: Path) -> bool:
    with path.open('rb') as fh:
        fh.seek(-1, 2)
        return fh.read(1) == b'\n'


def _receipt_path(out_root: Path, event_id: str) -> Path:
    name = event_id if _SAFE_NAME.fullmatch(event_id) else hashlib.sha256(event_id.encode()).hexdigest()
    return out_root / AUDIO_PENDING_DIR / f'{name}.json'


def reserve_audio_note(out_root: Path, event: dict) -> tuple[dict, bool]:
    """Durably reserve an audio_note id before its (slow) transcription. Returns (record, created):
    the event itself when the id is new; otherwise the earlier receipt or, once transcribed, the
    appended event — so a retried upload returns the same id/path and schedules nothing."""
    with _locked(out_root):
        for known in load_events(out_root):
            if known.get('id') == event['id']:
                return known, False
        receipt = _receipt_path(out_root, event['id'])
        if receipt.is_file():
            return json.loads(receipt.read_text()), False
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(event, ensure_ascii=False))
        return event, True


def release_audio_note(out_root: Path, event_id: str) -> None:
    """Drop the pending receipt (call after the audio_note event has been appended)."""
    with _locked(out_root):
        _receipt_path(out_root, event_id).unlink(missing_ok=True)


# --- the fold ----------------------------------------------------------------------------------

RETIRING = ('finished', 'skip', 'dispute')


@dataclass
class State:
    """Effective per-video state after folding its events (see module docstring).
    exposure: queued < started < finished|skipped; `disputed` when the latest of
    finished|skip|dispute is a dispute (the video is back in the queue)."""

    exposure: str = 'queued'
    status: str | None = None  # latest finished|skip, kept even when a later dispute un-retired it
    retired: bool = False
    disputed: bool = False
    rating: int | None = None
    rated_at: str | None = None
    position_s: float | None = None
    tags: list[str] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    disputes: list[dict] = field(default_factory=list)
    last_ts: str = ''


def ordered_events(events: list[dict]) -> list[dict]:
    """Well-formed events (dict with str type/ts) by UTC instant, file order breaking ties;
    unparsable timestamps sort first (they can never win a latest-wins fold)."""
    floor = datetime.min.replace(tzinfo=UTC)
    rows = [
        e for e in events if isinstance(e, dict) and isinstance(e.get('type'), str) and isinstance(e.get('ts'), str)
    ]
    return sorted(rows, key=lambda e: parse_ts(e['ts']) or floor)  # sorted() is stable: ties keep file order


def effective_state(events: list[dict]) -> dict[str, State]:
    """video id -> State. The single fold every consumer (manifest, stage 1, eval, vault) uses."""
    out: dict[str, State] = {}
    for e in ordered_events(events):
        vid = e.get('video')
        if not isinstance(vid, str) or not vid:
            continue
        st = out.setdefault(vid, State())
        kind = e['type']
        if kind == 'progress':
            if _is_num(e.get('pos_s')):
                st.position_s = e['pos_s']
            if st.exposure == 'queued':
                st.exposure = 'started'
        elif kind == 'finished':
            st.exposure, st.status, st.retired, st.disputed = 'finished', 'finished', True, False
        elif kind == 'skip':
            st.exposure, st.status, st.retired, st.disputed = 'skipped', 'skip', True, False
        elif kind == 'dispute':
            st.exposure, st.retired, st.disputed = 'disputed', False, True
            st.disputes.append({'verdict': e.get('verdict'), 'text': e.get('text')})
        elif kind == 'rating':
            if isinstance(e.get('value'), int):
                st.rating, st.rated_at = e['value'], e['ts']
        elif kind in ('note', 'audio_note'):
            if isinstance(e.get('text'), str) and e['text'].strip():
                pos = e.get('position_s')
                st.notes.append(
                    {'text': e['text'], 'position_s': pos if _is_num(pos) else None, 'kind': kind, 'ts': e['ts']}
                )
        elif kind == 'tag':
            if isinstance(e.get('tag'), str) and e['tag'] not in st.tags:
                st.tags.append(e['tag'])
        else:
            continue
        st.last_ts = max(st.last_ts, e['ts'])
    return out


def latest_positions(events: list[dict]) -> dict[str, float]:
    """video id -> pos_s of the latest progress event."""
    return {v: st.position_s for v, st in effective_state(events).items() if st.position_s is not None}


def retired_ids(events: list[dict]) -> set[str]:
    """Videos whose latest finished/skip/dispute event is finished or skip (excluded from the
    manifest). A dispute after a finish/skip puts the video back."""
    return {v for v, st in effective_state(events).items() if st.retired}


def disputed_ids(events: list[dict]) -> set[str]:
    """Videos whose latest finished/skip/dispute event is a dispute: never exposure-excluded."""
    return {v for v, st in effective_state(events).items() if st.disputed}


def notes_by_video(events: list[dict]) -> dict[str, list[str]]:
    """Typed and transcribed (audio_note) note texts per video, in log order."""
    return {v: [n['text'] for n in st.notes] for v, st in effective_state(events).items() if st.notes}


def history_lines(events: list[dict], titles: dict[str, str], n: int = 40) -> list[str]:
    """Recent finished/skipped/rated/noted/tagged/disputed videos, newest first, one
    human line each, then untied asks (for the post-summary assessment prompt).
    Progress/downloaded events are ignored."""
    state = effective_state(events)
    order: list[str] = []  # videos by their most recent relevant event, newest first
    asks: dict[str, list[str]] = {}
    general_asks: list[str] = []
    for e in reversed(ordered_events(events)):
        if e['type'] not in ('finished', 'skip', 'rating', 'note', 'audio_note', 'ask', 'dispute', 'tag'):
            continue
        if e['type'] == 'ask' and not e.get('video'):
            general_asks.append(e['text'])
            continue
        if e['video'] not in order:
            order.append(e['video'])
        if e['type'] == 'ask':
            asks.setdefault(e['video'], []).append(e['text'])
    lines = []
    for video in order[:n]:
        st = state[video]
        parts = [st.status or 'in progress']
        if st.rating is not None:
            parts.append(f'rating {st.rating}/10')
        if st.tags:
            parts.append(f'tags: {", ".join(st.tags)}')
        parts += [f'disputed {d["verdict"]}: {d["text"] or ""!r}' for d in reversed(st.disputes[-2:])]
        parts += [f'note: {n["text"]!r}' for n in reversed(st.notes[-3:])]
        parts += [f'ask: {t!r}' for t in asks.get(video, [])[:2]]
        lines.append(f'- {titles.get(video, video)}: {", ".join(parts)}')
    lines += [f'- ask: {t!r}' for t in general_asks[:n]]
    return lines


def rebuild_kb(out_root: Path) -> None:
    """Regenerate the derived vault (out/kb/). The kb module may not exist yet;
    then this is a logged no-op, and failures never propagate to the server."""
    try:
        from video_summarizer import kb
    except ImportError:
        log.info('video_summarizer.kb not available; skipping vault rebuild')
        return
    try:
        kb.rebuild(out_root)
    except Exception:
        log.exception('kb rebuild failed')


def debounced(fn: Callable[[], object], delay: float = REBUILD_DELAY_S) -> Callable[[], None]:
    """Return a trigger that runs `fn` on a daemon thread `delay` seconds after the last call;
    calls within the window coalesce into one run. Single-flight: at most one `fn` runs at a
    time, and triggers that fire while it runs coalesce into exactly one follow-up run."""
    lock = threading.Lock()
    timer: threading.Timer | None = None
    running = False
    rerun = False

    def work() -> None:
        nonlocal running, rerun
        while True:
            try:
                fn()
            except Exception:
                log.exception('debounced callback failed')
            with lock:
                if rerun:
                    rerun = False
                    continue
                running = False
                return

    def start() -> None:
        nonlocal running, rerun, timer
        with lock:
            timer = None
            if running:
                rerun = True
                return
            running = True
        work()

    def trigger() -> None:
        nonlocal timer
        with lock:
            if timer is not None:
                timer.cancel()
            timer = threading.Timer(delay, start)
            timer.daemon = True
            timer.start()

    return trigger
