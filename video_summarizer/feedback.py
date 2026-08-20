"""Feedback log: append-only out/feedback/events.jsonl written by the phone / web GUI.

event = {"id": uuid, "ts": ISO-8601, "video": "<yt id>", "device": "pixel", "type": T, ...}
T in EVENT_TYPES; the server adds "received" on append and dedupes by id.
"""

import json
from datetime import UTC, datetime
from pathlib import Path


EVENTS_FILE = Path('feedback') / 'events.jsonl'
EVENT_TYPES = {'downloaded', 'progress', 'finished', 'skip', 'rating', 'note', 'audio_note'}
REQUIRED = ('id', 'ts', 'video', 'device', 'type')


def validate_event(event: object) -> str | None:
    """Return an error message for a malformed event, None if it is fine."""
    if not isinstance(event, dict):
        return 'event must be an object'
    for key in REQUIRED:
        if not isinstance(event.get(key), str) or not event[key]:
            return f'missing or invalid {key!r}'
    kind = event['type']
    if kind not in EVENT_TYPES:
        return f'unknown type {kind!r}'
    if kind == 'progress' and not isinstance(event.get('pos_s'), int | float):
        return 'progress needs numeric pos_s'
    if kind == 'rating' and (not isinstance(event.get('value'), int) or not 1 <= event['value'] <= 10):
        return 'rating needs integer value 1-10'
    if kind == 'note' and not isinstance(event.get('text'), str):
        return 'note needs text'
    return None


def load_events(out_root: Path) -> list[dict]:
    path = out_root / EVENTS_FILE
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def append_events(out_root: Path, events: list[dict]) -> list[str]:
    """Append new events (skipping ids already on disk or repeated in the batch).
    Returns every id in the batch: known ids count as accepted (idempotent)."""
    path = out_root / EVENTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    seen = {e['id'] for e in load_events(out_root)}
    received = datetime.now(UTC).isoformat(timespec='seconds')
    accepted = []
    with path.open('a') as fh:
        for event in events:
            accepted.append(event['id'])
            if event['id'] in seen:
                continue
            seen.add(event['id'])
            fh.write(json.dumps({**event, 'received': received}, ensure_ascii=False) + '\n')
    return accepted


def latest_positions(events: list[dict]) -> dict[str, float]:
    """video id -> pos_s of the progress event with the latest ts."""
    best: dict[str, tuple[str, float]] = {}
    for e in events:
        if e['type'] == 'progress' and (e['video'] not in best or e['ts'] >= best[e['video']][0]):
            best[e['video']] = (e['ts'], e['pos_s'])
    return {video: pos for video, (_, pos) in best.items()}


def retired_ids(events: list[dict]) -> set[str]:
    """Videos with a finished or skip event (excluded from the manifest)."""
    return {e['video'] for e in events if e['type'] in ('finished', 'skip')}


def notes_by_video(events: list[dict]) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = {}
    for e in events:
        if e['type'] == 'note':
            notes.setdefault(e['video'], []).append(e['text'])
    return notes


def history_lines(events: list[dict], titles: dict[str, str], n: int = 40) -> list[str]:
    """Recent finished/skipped/rated/noted videos, newest first, one human line each
    (for the post-summary assessment prompt). Progress/downloaded events are ignored."""
    by_video: dict[str, dict] = {}
    for e in sorted(events, key=lambda e: e['ts'], reverse=True):
        if e['type'] not in ('finished', 'skip', 'rating', 'note'):
            continue
        row = by_video.setdefault(e['video'], {'status': None, 'rating': None, 'notes': []})
        if e['type'] in ('finished', 'skip') and row['status'] is None:
            row['status'] = e['type']
        elif e['type'] == 'rating' and row['rating'] is None:
            row['rating'] = e['value']
        elif e['type'] == 'note':
            row['notes'].append(e['text'])
    lines = []
    for video, row in list(by_video.items())[:n]:
        parts = [row['status'] or 'in progress']
        if row['rating'] is not None:
            parts.append(f'rating {row["rating"]}/10')
        parts += [f'note: {t!r}' for t in row['notes'][:3]]
        lines.append(f'- {titles.get(video, video)}: {", ".join(parts)}')
    return lines
