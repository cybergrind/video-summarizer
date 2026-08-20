"""FastAPI web UI: queue URLs to transcribe and browse/delete summaries."""

import json
import logging
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from video_summarizer.feedback import (
    append_events,
    latest_positions,
    load_events,
    notes_by_video,
    retired_ids,
    validate_event,
)
from video_summarizer.nav import build_nav, list_dir
from video_summarizer.pipeline import process
from video_summarizer.summarize import looks_like_html


log = logging.getLogger(__name__)

SUMMARY_HTML = 'summary.html'
META_NAME = 'meta.json'
AUDIO_NAME = 'audio.mp3'
TRANSCRIPT_NAME = 'transcript.json'
CURATOR_NAME = 'curator.json'
AGENTS_DIR = 'agents'
_TITLE_RE = re.compile(r'<title>(.*?)</title>', re.IGNORECASE | re.DOTALL)
_TITLE_PREFIX = re.compile(r'^\s*Video Summary\s*[—:-]\s*', re.IGNORECASE)


class AddRequest(BaseModel):
    url: str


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


def _duration(run_dir: Path) -> float | None:
    """Seconds from the last transcript segment (cheap; no ffprobe)."""
    try:
        segments = json.loads((run_dir / TRANSCRIPT_NAME).read_text())
        return float(segments[-1]['end'])
    except json.JSONDecodeError, OSError, KeyError, IndexError, TypeError, ValueError:
        return None


def _manifest_item(out_root: Path, run_dir: Path) -> dict | None:
    """One playable agent item (meta.json + audio.mp3), or None. The summary is
    optional: `summarized` is False until a valid summary.html exists (a stale
    invalid one counts as not summarized). `priority` is the effective priority
    (assessed if present, else the ranker's); `ranker_priority` is the original."""
    summary, meta, audio = run_dir / SUMMARY_HTML, run_dir / META_NAME, run_dir / AUDIO_NAME
    if not (meta.is_file() and audio.is_file()):
        return None
    summarized = summary.is_file() and looks_like_html(summary.read_text(errors='ignore'))
    info = _read_json(meta)
    curator = _read_json(run_dir / CURATOR_NAME)
    assessed = curator.get('assessed') if isinstance(curator.get('assessed'), dict) else {}
    ranker_priority = curator.get('priority')
    path = run_dir.relative_to(out_root).as_posix()
    return {
        'id': info.get('id') or run_dir.name.split('-')[0],
        'path': path,
        'run': run_dir.parent.name,
        'topic': curator.get('topic'),
        'priority': assessed.get('priority', ranker_priority) if assessed else ranker_priority,
        'ranker_priority': ranker_priority,
        'verdict': assessed.get('verdict'),
        'assess_reason': assessed.get('reason'),
        'reason': curator.get('reason'),
        'summarized': summarized,
        'title': _title(run_dir),
        'channel': curator.get('channel') or info.get('channel'),
        'views': curator.get('view_count'),
        'published': curator.get('upload_date') or info.get('upload_date'),
        'duration': _duration(run_dir) or curator.get('duration'),
        'bytes': audio.stat().st_size,
        'audio_url': f'/out/{path}/{AUDIO_NAME}',
        'transcript_url': f'/out/{path}/{TRANSCRIPT_NAME}',
        'summary_url': f'/out/{path}/{SUMMARY_HTML}',
        'position_s': 0,
        'notes': [],
    }


def list_manifest(out_root: Path) -> list[dict]:
    """Items under out/agents/*/*/ with meta + audio (summary optional, see
    `summarized`), minus finished/skipped ones, joined with the latest progress
    position and note texts. Newest run first; within a run, directory order."""
    agents = out_root / AGENTS_DIR
    if not agents.is_dir():
        return []
    events = load_events(out_root)
    retired, positions, notes = retired_ids(events), latest_positions(events), notes_by_video(events)
    items = []
    for run in sorted((d for d in agents.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True):
        for run_dir in sorted(d for d in run.iterdir() if d.is_dir()):
            item = _manifest_item(out_root, run_dir)
            if item is None or item['id'] in retired:
                continue
            item['position_s'] = positions.get(item['id'], 0)
            item['notes'] = notes.get(item['id'], [])
            items.append(item)
    return items


def _resolve_run_dir(out_root: Path, video_id: str) -> Path:
    """Resolve out_root/<video_id>, rejecting anything that escapes out_root."""
    run_dir = (out_root / video_id).resolve()
    if run_dir.parent != out_root.resolve():
        raise HTTPException(status_code=400, detail='invalid video id')
    return run_dir


def _process_logging(url: str, out_root: Path, **opts: object) -> None:
    """Default background runner: run the pipeline and log success/failure so a
    failed job leaves a clear message in the server log instead of disappearing."""
    try:
        process(url, out_root, **opts)  # type: ignore[arg-type]
    except Exception:
        log.exception('Failed to process %s', url)


def create_app(out_root: Path, runner: Callable[[str], object] | None = None) -> FastAPI:
    out_root.mkdir(parents=True, exist_ok=True)
    base_runner = runner if runner is not None else (lambda url: _process_logging(url, out_root))
    processing: set[str] = set()  # URLs currently being worked on (for live status)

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
        run_dir = _resolve_run_dir(out_root, video_id)
        meta = run_dir / META_NAME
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
        run_dir = _resolve_run_dir(out_root, video_id)
        if run_dir.is_dir():
            shutil.rmtree(run_dir)
        return {'status': 'deleted', 'id': video_id}

    @app.get('/api/manifest')
    def get_manifest(device: str = '') -> list[dict]:
        return list_manifest(out_root)

    @app.post('/api/feedback/events')
    def post_events(events: list[dict]) -> dict:
        for event in events:
            if (error := validate_event(event)) is not None:
                raise HTTPException(status_code=422, detail=error)
        return {'accepted': append_events(out_root, events)}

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
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', datefmt='%H:%M:%S'
    )

    def runner(url: str) -> None:
        _process_logging(url, args.out, whisper_model=args.whisper_model, whisper_device=args.whisper_device)

    uvicorn.run(create_app(args.out, runner=runner), host=args.host, port=args.port)


UI_HTML = Path(__file__).with_name('ui') / 'index.html'
