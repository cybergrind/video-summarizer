"""Navigation model for the web UI: the output root organised by meaning
(videos added by hand, curator runs with their picks) plus a safe file lister
for the intermediate artifacts inside any item directory."""

import json
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from video_summarizer.summarize import looks_like_html


SUMMARY_HTML = 'summary.html'
META_NAME = 'meta.json'
CURATOR_NAME = 'curator.json'
TRANSCRIPT_NAME = 'transcript.json'
DIGEST_HTML = 'digest.html'
AGENTS_DIR = 'agents'
FEEDBACK_DIR = 'feedback'

TEXT_SUFFIXES = {'.txt', '.md', '.log', '.srt', '.vtt', '.csv', '.yaml', '.yml', '.toml'}


def resolve_path(out_root: Path, rel: str) -> Path:
    """out_root/rel, rejecting anything that escapes out_root (.., absolute, symlinks out)."""
    parts = PurePosixPath(rel.strip('/')).parts
    if PurePosixPath(rel).is_absolute() or any(p in ('', '.', '..') for p in parts):
        raise HTTPException(status_code=400, detail='invalid path')
    root = out_root.resolve()
    target = (root / Path(*parts)).resolve() if parts else root
    if target != root and root not in target.parents:
        raise HTTPException(status_code=400, detail='invalid path')
    if not target.exists():
        raise HTTPException(status_code=404, detail='not found')
    return target


def kind_of(path: Path) -> str:
    s = path.suffix.lower()
    if path.is_dir():
        return 'dir'
    if s in ('.html', '.htm'):
        return 'html'
    if s in ('.json', '.jsonl'):
        return 'json'
    if s in ('.mp3', '.m4a', '.wav', '.ogg', '.opus', '.webm'):
        return 'audio'
    if s in TEXT_SUFFIXES:
        return 'text'
    return 'binary'


def list_dir(out_root: Path, rel: str) -> list[dict]:
    """Entries of out_root/rel, directories first, then files, both alphabetical."""
    target = resolve_path(out_root, rel)
    if not target.is_dir():
        raise HTTPException(status_code=400, detail='not a directory')
    root = out_root.resolve()
    entries = []
    for p in target.iterdir():
        st = p.stat()
        entries.append(
            {
                'name': p.name,
                'path': p.relative_to(root).as_posix(),
                'kind': kind_of(p),
                'bytes': None if p.is_dir() else st.st_size,
                'mtime': datetime.fromtimestamp(st.st_mtime).isoformat(timespec='seconds'),
            }
        )
    return sorted(entries, key=lambda e: (e['kind'] != 'dir', e['name'].lower()))


# ----------------------------------------------------------------------------- nav tree


def published_at(*records: dict) -> str | None:
    """Full publication instant (ISO-8601 UTC) for a video: the first `published_at` any record
    carries (curator.json before meta.json), else the first `upload_date` (YYYYMMDD) at 00:00 UTC
    -- a day-only fallback, so the phone's age label can be up to 24 h too old then; None when
    nothing is known."""
    for rec in records:
        value = rec.get('published_at')
        if isinstance(value, str) and value:
            return value
    for rec in records:
        day = str(rec.get('upload_date') or '')
        if len(day) == 8 and day.isdigit():
            try:
                return datetime.strptime(day, '%Y%m%d').replace(tzinfo=UTC).isoformat()
            except ValueError:
                continue
    return None


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError, OSError:
        return {}
    return data if isinstance(data, dict) else {}


def _duration(run_dir: Path) -> float | None:
    try:
        segments = json.loads((run_dir / TRANSCRIPT_NAME).read_text())
        return float(segments[-1]['end'])
    except json.JSONDecodeError, OSError, KeyError, IndexError, TypeError, ValueError:
        return None


def run_started(run: Path) -> float:
    """When a run was launched (= when its items entered the queue): directory birth time if the FS
    has it, else its oldest entry. Shared by the nav (`started`) and the manifest (`added_at`)."""
    st = run.stat()
    birth = getattr(st, 'st_birthtime', None)
    if birth:
        return birth
    return min((p.stat().st_mtime for p in run.iterdir()), default=st.st_mtime)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec='seconds')


def _item(out_root: Path, run_dir: Path, processing: set[str], title_of) -> dict | None:
    """One video directory as a nav node, or None if it was never a video (no meta, no summary)."""
    summary, meta_path = run_dir / SUMMARY_HTML, run_dir / META_NAME
    done = summary.is_file() and looks_like_html(summary.read_text(errors='ignore'))
    if not done and not meta_path.is_file():
        return None
    meta, curator = _read_json(meta_path), _read_json(run_dir / CURATOR_NAME)
    assessed = curator.get('assessed') if isinstance(curator.get('assessed'), dict) else {}
    if done:
        status = 'done'
    elif meta.get('url') in processing:
        status = 'processing'
    elif (run_dir / 'audio.mp3').is_file() or (run_dir / TRANSCRIPT_NAME).is_file():
        status = 'pending'  # partial artifacts, nothing running right now
    else:
        status = 'failed'
    mtime = (summary if summary.is_file() else meta_path).stat().st_mtime
    return {
        'id': run_dir.name,
        'path': run_dir.relative_to(out_root).as_posix(),
        'title': title_of(run_dir),
        'status': status,
        'date': _iso(mtime),
        'mtime': mtime,
        'url': meta.get('url'),
        'channel': curator.get('channel') or meta.get('channel'),
        'topic': curator.get('topic'),
        'priority': curator.get('priority'),
        'reason': curator.get('reason'),
        'reason_tags': [t for t in curator.get('reason_tags') or [] if isinstance(t, str)],
        'links': [t for t in curator.get('links') or [] if isinstance(t, str)],
        'explore': bool(curator.get('explore')),
        'verdict': assessed.get('verdict'),
        'assessed_priority': assessed.get('priority'),
        'assess_reason': assessed.get('reason'),
        'views': curator.get('view_count'),
        'published': curator.get('upload_date') or meta.get('upload_date'),
        'published_at': published_at(curator, meta),
        'duration': _duration(run_dir) or curator.get('duration'),
        'files': sorted(p.name for p in run_dir.iterdir() if p.is_file()),
    }


def build_nav(out_root: Path, processing: set[str], title_of) -> dict:
    """{'mine': [items newest first], 'runs': [{name, path, date, digest, items}] newest first}."""
    mine = []
    for d in out_root.iterdir():
        if (
            d.is_dir()
            and d.name not in (AGENTS_DIR, FEEDBACK_DIR)
            and (item := _item(out_root, d, processing, title_of))
        ):
            mine.append(item)
    mine.sort(key=lambda v: v['mtime'], reverse=True)

    runs = []
    agents = out_root / AGENTS_DIR
    if agents.is_dir():
        for run in sorted((d for d in agents.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True):
            items = [
                it
                for d in sorted(run.iterdir())
                if d.is_dir() and (it := _item(out_root, d, processing, title_of)) is not None
            ]
            items.sort(key=lambda v: (v['priority'] is None, v['priority'] or 0, v['title']))
            digest = run / DIGEST_HTML
            files = sorted(p.name for p in run.iterdir() if p.is_file())
            runs.append(
                {
                    'name': run.name,
                    'path': run.relative_to(out_root).as_posix(),
                    'date': _iso(run.stat().st_mtime),
                    'started': _iso(run_started(run)),
                    'digest': (run / DIGEST_HTML).relative_to(out_root).as_posix() if digest.is_file() else None,
                    'files': files,
                    'items': items,
                }
            )
    # newest day first, and within a day newest launch first (dir names carry only the date)
    runs.sort(key=lambda r: (r['name'][:10], r['started']), reverse=True)
    return {'mine': mine, 'runs': runs, 'kb': _kb(out_root)}


def _front_matter(path: Path) -> dict[str, str]:
    """Top-level `key: value` pairs of a note's YAML front matter (no nesting needed here)."""
    out: dict[str, str] = {}
    try:
        with path.open(encoding='utf-8') as fh:
            if fh.readline().rstrip('\n') != '---':
                return out
            for line in fh:
                if line.rstrip('\n') == '---':
                    break
                key, sep, value = line.partition(':')
                if sep and key.strip():
                    out[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    return out


def _kb(out_root: Path) -> dict:
    """Knowledge-base entry points for the sidebar: research notes (newest first) and the vault dirs."""
    kb = out_root / 'kb'
    research = []
    for note in (kb / 'research').glob('*.md') if (kb / 'research').is_dir() else []:
        fm = _front_matter(note)
        research.append(
            {
                'name': note.name,
                'path': note.relative_to(out_root).as_posix(),
                'title': fm.get('question') or note.stem,
                'kind': fm.get('kind'),
                'date': fm.get('date') or _iso(note.stat().st_mtime)[:10],
                'candidates': int(fm['candidates']) if fm.get('candidates', '').isdigit() else None,
                'agreed': int(fm['agreed']) if fm.get('agreed', '').isdigit() else None,
                'agents': fm.get('agents', '').strip('[]'),
                'mtime': note.stat().st_mtime,
            }
        )
    research.sort(key=lambda n: n['mtime'], reverse=True)
    dirs = [d for d in ('asks', 'topics', 'channels', 'videos') if (kb / d).is_dir()]
    files = [f for f in ('profile.md', 'rules.md') if (kb / f).is_file()]
    return {'present': kb.is_dir(), 'research': research, 'dirs': dirs, 'files': files}
