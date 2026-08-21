"""Segments stage: mark skippable parts of a video (sponsor reads, self-promo,
"like and subscribe", intros/outros) as segments.json next to audio.mp3.

Two sources: SponsorBlock (crowd-sourced, cheap, fetched right after the
download) and, only when SponsorBlock knows no sponsor/selfpromo for the video,
one `claude -p` call over the timestamped transcript (after transcription).
The pipeline calls `extract_segments_safe`, so a failure never fails the run;
`vsum-segments backfill` fills in existing run dirs.
"""

import argparse
import hashlib
import json
import logging
import os
import shlex
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from video_summarizer._run import run
from video_summarizer.feedback import load_events
from video_summarizer.summarize import DEFAULT_AGENT_CMD


log = logging.getLogger(__name__)

SEGMENTS_JSON = 'segments.json'
META_JSON = 'meta.json'
AUDIO_NAME = 'audio.mp3'
TRANSCRIPT_JSON = 'transcript.json'
CURATOR_JSON = 'curator.json'
PROMPT_PATH = Path(__file__).parent / 'segments_prompt.md'

SPONSORBLOCK_API = 'https://sponsor.ajay.app/api/skipSegments'
SPONSORBLOCK_TIMEOUT = 5.0
CATEGORIES = ('sponsor', 'selfpromo', 'interaction', 'intro', 'outro', 'preview', 'filler')
SOURCES = ('sponsorblock', 'llm', 'user')
USER_MARK_BACK_S = 60.0  # an `ad_mark` without start_s covers this much before the mark
USER_LABEL = 'marked on phone'
DURATION_SLACK_S = 5.0  # transcript end may overrun the real duration by this much (whisper padding)
AD_CATEGORIES = frozenset({'sponsor', 'selfpromo'})
LLM_CATEGORIES = frozenset({'sponsor', 'selfpromo', 'interaction'})
MIN_SEGMENT_S = 3.0
MAX_LLM_SEGMENTS = 20
MAX_TRANSCRIPT_CHARS = 60_000
DEFAULT_TIMEOUT = 300

# Status values kept in segments.json so a later call knows what was already tried.
NOT_RUN, DONE, SKIPPED, ERROR = 'not-run', 'done', 'skipped', 'error'


# ----------------------------------------------------------------------------- helpers


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError, OSError:
        return None


def video_id_of(run_dir: Path) -> str | None:
    """The id from meta.json; None when the dir was never downloaded (no meta)."""
    meta = _read_json(run_dir / META_JSON)
    vid = meta.get('id') if isinstance(meta, dict) else None
    return vid if isinstance(vid, str) and vid else None


def duration_of(run_dir: Path) -> float | None:
    """Seconds from transcript.json (last segment end), else curator.json. A transcript that overruns
    the curator's duration by more than DURATION_SLACK_S (whisper padding past the real end) is
    clamped to it."""
    curator = _read_json(run_dir / CURATOR_JSON)
    dur = curator.get('duration') if isinstance(curator, dict) else None
    known = float(dur) if isinstance(dur, int | float) and dur > 0 else None
    segs = _read_json(run_dir / TRANSCRIPT_JSON)
    if isinstance(segs, list) and segs:
        try:
            end = float(segs[-1]['end'])
        except KeyError, TypeError, ValueError:
            pass
        else:
            return known if known is not None and end > known + DURATION_SLACK_S else end
    return known


def _num(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def normalize(segments: list[dict], duration: float | None) -> list[dict]:
    """Sorted, clamped to [0, duration], >= MIN_SEGMENT_S, overlaps merged (the
    earlier segment keeps its category; confidence is the max)."""
    clean = []
    for seg in segments:
        start, end, conf = _num(seg.get('start_s')), _num(seg.get('end_s')), _num(seg.get('confidence'))
        if start is None or end is None or seg.get('category') not in CATEGORIES:
            continue
        start = max(0.0, start)
        if duration is not None:
            end = min(end, duration)
        if end - start < MIN_SEGMENT_S:
            continue
        label = seg.get('label')
        clean.append(
            {
                'start_s': round(start, 3),
                'end_s': round(end, 3),
                'category': seg['category'],
                'source': seg.get('source') if seg.get('source') in SOURCES else 'llm',
                'confidence': round(min(1.0, max(0.0, conf if conf is not None else 0.5)), 3),
                'label': label.strip() if isinstance(label, str) and label.strip() else None,
            }
        )
    clean.sort(key=lambda s: (s['start_s'], s['end_s']))
    merged: list[dict] = []
    for seg in clean:
        if merged and seg['start_s'] < merged[-1]['end_s']:
            prev = merged[-1]
            prev['end_s'] = max(prev['end_s'], seg['end_s'])
            prev['confidence'] = max(prev['confidence'], seg['confidence'])
            prev['label'] = prev['label'] or seg['label']
        else:
            merged.append(seg)
    return merged


# ----------------------------------------------------------------------------- user marks


def user_segments(out_root: Path, video_id: str, events: list[dict] | None = None) -> list[dict]:
    """Segments from the listener's `ad_mark` events for one video (source `user`, category
    sponsor, confidence 1): [start_s, end_s] when given, else the USER_MARK_BACK_S before the mark.
    Normalized (clamped at 0, overlaps merged); the caller merges them with segments.json."""
    rows = []
    for e in events if events is not None else load_events(out_root):
        if e.get('type') != 'ad_mark' or e.get('video') != video_id or _num(e.get('pos_s')) is None:
            continue
        pos = float(e['pos_s'])
        start, end = _num(e.get('start_s')), _num(e.get('end_s'))
        rows.append(
            {
                'start_s': start if start is not None else pos - USER_MARK_BACK_S,
                'end_s': end if end is not None else pos,
                'category': 'sponsor',
                'source': 'user',
                'confidence': 1.0,
                'label': USER_LABEL,
            }
        )
    return normalize(rows, None)


# ----------------------------------------------------------------------------- SponsorBlock


def _http_get(url: str, timeout: float = SPONSORBLOCK_TIMEOUT) -> object:
    """GET json with plain urllib, bypassing any proxy env (VSUM_PROXY, *_proxy).
    Returns None on 404 (SponsorBlock's "no data"); raises on anything else."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={'User-Agent': 'video-summarizer/0.1 (segments)'})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def fetch_sponsorblock(video_id: str, http_get=_http_get) -> list[dict] | None:
    """Segments for one video via the privacy-preserving hash-prefix endpoint
    (the server gets 4 hex chars of sha256(id), we pick our video from the
    list). None when the service has no data (404); raises on errors/timeouts."""
    prefix = hashlib.sha256(video_id.encode()).hexdigest()[:4]
    query = urllib.parse.urlencode({'categories': json.dumps(list(CATEGORIES))})
    data = http_get(f'{SPONSORBLOCK_API}/{prefix}?{query}')
    if data is None:
        return None
    rows = data
    entries = [e for e in rows if isinstance(e, dict) and e.get('videoID') == video_id]
    if not entries:
        return None
    out = []
    for entry in entries:
        for seg in entry.get('segments') or []:
            if not isinstance(seg, dict) or not isinstance(seg.get('segment'), list) or len(seg['segment']) != 2:
                continue
            votes = _num(seg.get('votes')) or 0.0
            out.append(
                {
                    'start_s': seg['segment'][0],
                    'end_s': seg['segment'][1],
                    'category': seg.get('category'),
                    'source': 'sponsorblock',
                    'confidence': 1.0 if seg.get('locked') else min(1.0, 0.6 + 0.1 * max(0.0, votes)),
                    'label': seg.get('description') or None,
                    '_video_duration': _num(seg.get('videoDuration')),
                }
            )
    return out


# ----------------------------------------------------------------------------- LLM fallback


def format_transcript(segments: list[dict], limit: int = MAX_TRANSCRIPT_CHARS) -> str:
    """`[start-end] text` lines; an over-long transcript keeps its head and tail
    (whole lines, timestamps intact) and marks the cut."""
    lines = [f'[{float(s["start"]):.1f}-{float(s["end"]):.1f}] {s.get("text", "").strip()}' for s in segments]
    text = '\n'.join(lines)
    if len(text) <= limit:
        return text
    half = limit // 2
    head = text[:half].rsplit('\n', 1)[0]
    tail = text[-half:].split('\n', 1)[-1]
    return f'{head}\n[... transcript trimmed ...]\n{tail}'


def normalize_llm(raw: object, duration: float | None) -> list[dict] | None:
    """The agent's JSON -> validated llm segments (None when the shape is wrong)."""
    if not isinstance(raw, dict) or not isinstance(raw.get('segments'), list):
        return None
    segs = []
    for item in raw['segments']:
        if not isinstance(item, dict) or item.get('category') not in LLM_CATEGORIES:
            continue
        start, end = _num(item.get('start_s')), _num(item.get('end_s'))
        if start is None or end is None or start < 0 or (duration is not None and start >= duration):
            continue
        segs.append({**item, 'source': 'llm'})
    return normalize(segs[:MAX_LLM_SEGMENTS], duration)


def llm_segments(
    run_dir: Path, duration: float | None, agent_cmd: str = DEFAULT_AGENT_CMD, timeout: float = DEFAULT_TIMEOUT
) -> list[dict]:
    """One `claude -p` call over transcript.json; raises on any failure."""
    transcript = _read_json(run_dir / TRANSCRIPT_JSON)
    if not isinstance(transcript, list) or not transcript:
        raise RuntimeError(f'no usable {TRANSCRIPT_JSON} in {run_dir}')
    scratch = run_dir / f'{SEGMENTS_JSON}.llm.tmp'
    scratch.unlink(missing_ok=True)
    prompt = ''.join(
        [
            PROMPT_PATH.read_text(),
            f'\nTarget file: {scratch.resolve()}\n',
            f'\n## Transcript\n\n{format_transcript(transcript)}\n',
        ]
    )
    try:
        result = run(shlex.split(agent_cmd), stdin=prompt, timeout=timeout)
        if not scratch.is_file():
            out, err = result.stdout[:300], result.stderr[:300]
            raise RuntimeError(f'segments agent did not write {scratch}: {out!r} {err!r}')
        try:
            raw = json.loads(scratch.read_text())
        except json.JSONDecodeError as exc:
            raise RuntimeError(f'segments agent output is not valid JSON: {exc}') from exc
    finally:
        scratch.unlink(missing_ok=True)
    segs = normalize_llm(raw, duration)
    if segs is None:
        raise RuntimeError('segments agent returned no "segments" list')
    return segs


# ----------------------------------------------------------------------------- orchestration


def _needs_llm(data: dict) -> bool:
    """LLM is worth a call only when SponsorBlock gave no sponsor/selfpromo and it was not tried yet."""
    has_ads = any(s['source'] == 'sponsorblock' and s['category'] in AD_CATEGORIES for s in data['segments'])
    return data.get('llm') == NOT_RUN and not has_ads


def _write(run_dir: Path, data: dict) -> Path:
    target = run_dir / SEGMENTS_JSON
    tmp = run_dir / f'{SEGMENTS_JSON}.tmp'
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, target)
    return target


def extract_segments(
    run_dir: Path,
    llm: bool = True,
    force: bool = False,
    agent_cmd: str = DEFAULT_AGENT_CMD,
    timeout: float = DEFAULT_TIMEOUT,
    http_get=_http_get,
) -> Path:
    """Write/refresh run_dir/segments.json. The SponsorBlock half runs once (or
    again after an error / with force); the LLM half only when `llm` is set,
    transcript.json exists and SponsorBlock had no sponsor/selfpromo. Errors of
    either source are recorded in the file (and retried next call); raises only
    when the dir has no meta.json id."""
    target = run_dir / SEGMENTS_JSON
    video_id = video_id_of(run_dir)
    if video_id is None:
        raise RuntimeError(f'no {META_JSON} with an id in {run_dir}')
    existing = None if force else _read_json(target)
    data = (
        existing
        if isinstance(existing, dict) and isinstance(existing.get('segments'), list)
        else {'segments': [], 'source_notes': '', 'sponsorblock': NOT_RUN, 'llm': NOT_RUN}
    )
    duration = duration_of(run_dir)
    notes: list[str] = []
    changed = False

    if data['sponsorblock'] in (NOT_RUN, ERROR):
        changed = True
        try:
            sb = fetch_sponsorblock(video_id, http_get=http_get)
        except (OSError, ValueError) as exc:
            sb = None
            data['sponsorblock'] = ERROR
            notes.append(f'sponsorblock: error ({type(exc).__name__}: {str(exc)[:100]})')
            log.warning('SponsorBlock lookup failed for %s: %s', video_id, exc)
        else:
            data['sponsorblock'] = DONE
            if sb is None:
                notes.append('sponsorblock: no data')
            else:
                durations = [s.pop('_video_duration', None) for s in sb]
                duration = duration or next((d for d in durations if d), None)
                data['segments'] = normalize(sb, duration)
                notes.append(f'sponsorblock: {len(data["segments"])} segment(s)')

    if llm and _needs_llm(data):
        if (run_dir / TRANSCRIPT_JSON).is_file():
            changed = True
            try:
                found = llm_segments(run_dir, duration, agent_cmd=agent_cmd, timeout=timeout)
            except Exception as exc:
                data['llm'] = ERROR
                notes.append(f'llm: error ({str(exc)[:100]})')
                log.warning('LLM segments failed for %s: %s', run_dir.name, exc)
            else:
                data['llm'] = DONE
                data['segments'] = normalize([*data['segments'], *found], duration)
                notes.append(f'llm: {len(found)} segment(s)')
        else:
            notes.append('llm: waiting for transcript')
    elif llm and data['llm'] == NOT_RUN:
        data['llm'] = SKIPPED
        notes.append('llm: skipped (sponsorblock has ads)')
        changed = True

    if not changed:
        log.info('Segments cached: %s', target)
        return target
    data['source_notes'] = '; '.join(notes)
    _write(run_dir, data)
    log.info('Wrote %d segment(s) → %s (%s)', len(data['segments']), target, data['source_notes'])
    return target


def extract_segments_safe(run_dir: Path, **kwargs: object) -> Path | None:
    """extract_segments that logs instead of raising — a side product must never fail the run."""
    try:
        return extract_segments(run_dir, **kwargs)  # type: ignore[arg-type]
    except Exception:
        log.exception('segments extraction failed for %s (continuing)', run_dir)
        return None


def load_segments(run_dir: Path) -> list[dict]:
    """The segments list of run_dir/segments.json, [] when absent or malformed."""
    data = _read_json(run_dir / SEGMENTS_JSON)
    segs = data.get('segments') if isinstance(data, dict) else None
    return [s for s in segs if isinstance(s, dict)] if isinstance(segs, list) else []


def backfill(
    out_root: Path, limit: int | None = None, force: bool = False, llm: bool = True, **kwargs: object
) -> list[Path]:
    """segments.json for every run dir under out_root (any depth) that has
    audio.mp3 + meta.json, newest audio first. Skips dirs that already have
    segments.json unless force. Returns what was written."""
    dirs = [
        a.parent
        for a in out_root.rglob(AUDIO_NAME)
        if 'feedback' not in a.relative_to(out_root).parts and (a.parent / META_JSON).is_file()
    ]
    if not force:
        dirs = [d for d in dirs if not (d / SEGMENTS_JSON).is_file()]
    dirs.sort(key=lambda d: (d / AUDIO_NAME).stat().st_mtime, reverse=True)
    if limit is not None:
        dirs = dirs[:limit]
    log.info('Backfilling segments for %d run dir(s)', len(dirs))
    done = []
    for d in dirs:
        path = extract_segments_safe(d, llm=llm, force=force, **kwargs)
        if path:
            done.append(path)
    return done


def _fmt(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='vsum-segments', description='Mark skippable segments (segments.json) per video')
    sub = ap.add_subparsers(dest='cmd', required=True)
    bf = sub.add_parser('backfill', help='write segments.json for run dirs with audio.mp3 + meta.json')
    bf.add_argument('--out', type=Path, default=Path('out'), help='output root to scan (default: out)')
    bf.add_argument('--limit', type=int, default=None, help='process at most N run dirs (newest first)')
    bf.add_argument('--force', action='store_true', help='regenerate even where segments.json exists')
    bf.add_argument('--no-llm', action='store_true', help='SponsorBlock only, never call the agent')
    bf.add_argument('--agent-cmd', default=DEFAULT_AGENT_CMD, help='command used for the LLM fallback')
    bf.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='per-run agent timeout in seconds')
    show = sub.add_parser('show', help='print segments.json of a run dir')
    show.add_argument('run_dir', type=Path)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')

    if args.cmd == 'show':
        path = args.run_dir / SEGMENTS_JSON
        if not path.is_file():
            print(f'no {SEGMENTS_JSON} in {args.run_dir}', file=sys.stderr)
            return 1
        data = json.loads(path.read_text())
        print(f'source_notes: {data.get("source_notes") or "-"}')
        for s in data.get('segments', []):
            label = f' {s["label"]}' if s.get('label') else ''
            print(
                f'- {_fmt(s["start_s"])}-{_fmt(s["end_s"])} {s["category"]} '
                f'({s["source"]}, {s["confidence"]:.2f}){label}'
            )
        return 0

    done = backfill(
        args.out,
        limit=args.limit,
        force=args.force,
        llm=not args.no_llm,
        agent_cmd=args.agent_cmd,
        timeout=args.timeout,
    )
    print(f'wrote {len(done)} segments file(s)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
