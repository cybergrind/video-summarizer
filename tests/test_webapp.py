from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from video_summarizer.webapp import _resolve_run_dir, create_app


def _make_summary(out_root: Path, video_id: str, title: str) -> Path:
    run_dir = out_root / video_id
    run_dir.mkdir(parents=True)
    summary = run_dir / 'summary.html'
    summary.write_text(f'<!DOCTYPE html><html><head><title>{title}</title></head><body>x</body></html>')
    return run_dir


@pytest.fixture
def out_root(tmp_path: Path) -> Path:
    return tmp_path / 'out'


@pytest.fixture
def client(out_root: Path) -> TestClient:
    out_root.mkdir(parents=True)
    return TestClient(create_app(out_root))


def test_list_videos_empty(client: TestClient):
    resp = client.get('/api/videos')
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_videos_returns_summarized(out_root: Path):
    _make_summary(out_root, 'abc123', 'My Great Talk')
    client = TestClient(create_app(out_root))

    resp = client.get('/api/videos')
    assert resp.status_code == 200
    videos = resp.json()
    assert len(videos) == 1
    assert videos[0]['id'] == 'abc123'
    assert videos[0]['title'] == 'My Great Talk'
    assert videos[0]['date']  # some human/ISO date string


def test_title_prefers_meta_json(out_root: Path):
    run_dir = _make_summary(out_root, 'vid', 'Title From Generated HTML')
    (run_dir / 'meta.json').write_text('{"title": "Real YouTube Title"}')
    client = TestClient(create_app(out_root))

    videos = client.get('/api/videos').json()
    assert videos[0]['title'] == 'Real YouTube Title'


def test_list_skips_unsummarized_dirs(out_root: Path):
    # a run dir that only has audio, no summary yet, must not appear
    (out_root / 'pending').mkdir(parents=True)
    (out_root / 'pending' / 'audio.mp3').write_bytes(b'x')
    client = TestClient(create_app(out_root))

    assert client.get('/api/videos').json() == []


def test_list_marks_failed_videos(out_root: Path):
    # added (meta.json written) but summarization failed and nothing is running
    run_dir = out_root / 'failed'
    run_dir.mkdir(parents=True)
    (run_dir / 'meta.json').write_text('{"title": "Failed One", "url": "https://youtu.be/f"}')
    client = TestClient(create_app(out_root))

    videos = client.get('/api/videos').json()
    assert len(videos) == 1
    assert videos[0]['status'] == 'failed'
    assert videos[0]['title'] == 'Failed One'


def test_list_marks_processing_videos(out_root: Path):
    from video_summarizer.webapp import list_videos

    run_dir = out_root / 'busy'
    run_dir.mkdir(parents=True)
    (run_dir / 'meta.json').write_text('{"title": "Busy", "url": "https://youtu.be/busy"}')

    videos = list_videos(out_root, processing={'https://youtu.be/busy'})
    assert videos[0]['status'] == 'processing'


def test_invalid_summary_listed_as_pending(out_root: Path):
    # a stale "Execution error" summary is not valid HTML -> pending (retryable)
    run_dir = out_root / 'broken'
    run_dir.mkdir(parents=True)
    (run_dir / 'summary.html').write_text('Execution error')
    (run_dir / 'meta.json').write_text('{"title": "Broken One", "url": "https://youtu.be/b"}')
    client = TestClient(create_app(out_root))

    videos = client.get('/api/videos').json()
    assert len(videos) == 1
    assert videos[0]['status'] == 'failed'


def test_retry_invokes_runner_with_recorded_url(out_root: Path):
    run_dir = out_root / 'failed'
    run_dir.mkdir(parents=True)
    (run_dir / 'meta.json').write_text('{"title": "Failed One", "url": "https://youtu.be/f"}')
    calls: list[str] = []
    client = TestClient(create_app(out_root, runner=calls.append))

    resp = client.post('/api/videos/failed/retry')

    assert resp.status_code == 202
    assert calls == ['https://youtu.be/f']


def test_retry_unknown_video_404(out_root: Path):
    out_root.mkdir(parents=True)
    client = TestClient(create_app(out_root))

    assert client.post('/api/videos/nope/retry').status_code == 404


def test_add_video_invokes_runner(out_root: Path):
    calls: list[str] = []
    client = TestClient(create_app(out_root, runner=calls.append))

    resp = client.post('/api/videos', json={'url': 'https://youtu.be/xyz'})

    assert resp.status_code == 202
    assert calls == ['https://youtu.be/xyz']


def test_add_video_requires_url(client: TestClient):
    assert client.post('/api/videos', json={}).status_code == 422


def test_delete_video_removes_dir(out_root: Path):
    _make_summary(out_root, 'gone', 'Bye')
    client = TestClient(create_app(out_root))

    resp = client.delete('/api/videos/gone')

    assert resp.status_code == 200
    assert not (out_root / 'gone').exists()


def test_resolve_run_dir_rejects_traversal(out_root: Path):
    out_root.mkdir(parents=True)
    with pytest.raises(HTTPException) as exc:
        _resolve_run_dir(out_root, '../secret')
    assert exc.value.status_code == 400


def test_resolve_run_dir_accepts_plain_id(out_root: Path):
    out_root.mkdir(parents=True)
    assert _resolve_run_dir(out_root, 'abc123') == (out_root / 'abc123').resolve()


def test_index_page_served(client: TestClient):
    resp = client.get('/')
    assert resp.status_code == 200
    assert 'text/html' in resp.headers['content-type']
