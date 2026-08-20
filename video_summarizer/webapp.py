"""FastAPI web UI: queue URLs to transcribe and browse/delete summaries."""

import json
import logging
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from video_summarizer.pipeline import process
from video_summarizer.summarize import looks_like_html


log = logging.getLogger(__name__)

SUMMARY_HTML = 'summary.html'
META_NAME = 'meta.json'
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

    @app.get('/', response_class=HTMLResponse)
    def index() -> str:
        return INDEX_HTML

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


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>video-summarizer</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 720px; margin: 2rem auto; padding: 0 1rem; }
  header { display: flex; align-items: center; gap: .75rem; }
  h1 { font-size: 1.4rem; margin: 0; flex: 1; }
  button { cursor: pointer; }
  #add { font-size: 1.4rem; width: 2.2rem; height: 2.2rem; border-radius: 50%; border: 1px solid #ccc; }
  ul { list-style: none; padding: 0; }
  li { display: flex; align-items: center; gap: .75rem; padding: .6rem 0; border-bottom: 1px solid #eee; }
  li a { flex: 1; text-decoration: none; color: inherit; }
  li .name { flex: 1; }
  li .date { color: #888; font-size: .85rem; }
  li:not(.done) .name { color: #888; }
  .badge { font-size: .7rem; text-transform: uppercase; letter-spacing: .04em;
           border-radius: .5rem; padding: .05rem .4rem; margin-left: .4rem; }
  .badge.processing { color: #06c; background: #e7f0ff; }
  .badge.failed { color: #c0392b; background: #fdecea; }
  .icon { border: none; background: none; cursor: pointer; font-size: 1.1rem; line-height: 1; }
  .retry { color: #06c; }
  .del { color: #c00; }
  .empty { color: #888; }
</style>
</head>
<body>
<header>
  <h1>Summaries</h1>
  <button id="add" title="Add a video URL">+</button>
</header>
<ul id="list"><li class="empty">Loading…</li></ul>
<script>
function esc(s) { const d = document.createElement('div'); d.textContent = s; return d.innerHTML; }
async function load() {
  const videos = await (await fetch('/api/videos', { cache: 'no-store' })).json();
  const list = document.getElementById('list');
  if (!videos.length) { list.innerHTML = '<li class="empty">No summaries yet.</li>'; return; }
  list.innerHTML = '';
  for (const v of videos) {
    const li = document.createElement('li');
    const id = encodeURIComponent(v.id);
    const when = new Date(v.date).toLocaleString();
    li.className = v.status;
    if (v.status === 'done') {
      li.innerHTML = `<a class="name" href="/out/${id}/summary.html">${esc(v.title)}</a>`;
    } else if (v.status === 'processing') {
      li.innerHTML = `<span class="name">${esc(v.title)}<span class="badge processing">processing…</span></span>`;
    } else {
      li.innerHTML = `<span class="name">${esc(v.title)}<span class="badge failed">failed</span></span>`
        + `<button class="icon retry" title="Retry summarization">⟳</button>`;
      li.querySelector('.retry').onclick = async (e) => {
        e.target.disabled = true;
        await fetch(`/api/videos/${id}/retry`, { method: 'POST' });
        load();
      };
    }
    li.insertAdjacentHTML('beforeend',
      `<span class="date">${when}</span><button class="icon del" title="Delete">✕</button>`);
    li.querySelector('.del').onclick = async () => {
      if (!confirm(`Delete "${v.title}"?`)) return;
      await fetch('/api/videos/' + id, { method: 'DELETE' });
      load();
    };
    list.appendChild(li);
  }
}
document.getElementById('add').onclick = async () => {
  const url = prompt('Video URL to transcribe:');
  if (!url) return;
  await fetch('/api/videos', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }),
  });
  load();
};
load();
// Processing happens in the background; poll so finished summaries appear on their own.
setInterval(load, 5000);
</script>
</body>
</html>
"""
