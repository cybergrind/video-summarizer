import json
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


# ----------------------------------------------------------------- manifest / feedback API
def _make_agent_item(out_root: Path, run: str, name: str, title: str = 'T', audio: bytes = b'mp3') -> Path:
    run_dir = out_root / 'agents' / run / name
    run_dir.mkdir(parents=True)
    (run_dir / 'summary.html').write_text(f'<!DOCTYPE html><html><head><title>{title}</title></head><body>x</body>')
    (run_dir / 'meta.json').write_text(
        json.dumps({'id': name.split('-')[0], 'title': title, 'url': 'https://youtu.be/x'})
    )
    (run_dir / 'audio.mp3').write_bytes(audio)
    segments = [{'start': 0, 'end': 5.5, 'text': 'a'}, {'start': 5.5, 'end': 61.2, 'text': 'b'}]
    (run_dir / 'transcript.json').write_text(json.dumps(segments))
    return run_dir


def test_manifest_empty(client: TestClient):
    resp = client.get('/api/manifest?device=pixel')
    assert resp.status_code == 200
    assert resp.json() == []


def test_manifest_lists_agent_items(out_root: Path):
    _make_agent_item(out_root, '2026-08-20-d529', 'abc123-some-slug', 'Hello', audio=b'12345')
    (out_root / 'agents' / '2026-08-20-d529' / 'abc123-some-slug' / 'curator.json').write_text(
        '{"channel": "DW", "priority": 3, "view_count": 12345, "upload_date": "20260819"}'
    )
    # no audio -> excluded
    (out_root / 'agents' / '2026-08-20-d529' / 'noaudio').mkdir()
    (out_root / 'agents' / '2026-08-20-d529' / 'noaudio' / 'meta.json').write_text('{}')
    client = TestClient(create_app(out_root))

    items = client.get('/api/manifest?device=pixel').json()
    assert len(items) == 1
    item = items[0]
    assert item['id'] == 'abc123'
    assert item['path'] == 'agents/2026-08-20-d529/abc123-some-slug'
    assert item['run'] == '2026-08-20-d529'
    assert item['title'] == 'Hello'
    assert item['channel'] == 'DW'
    assert item['views'] == 12345
    assert item['priority'] == 3
    assert item['ranker_priority'] == 3
    assert item['verdict'] is None
    assert item['assess_reason'] is None
    assert item['reason'] is None
    assert item['summarized'] is True
    assert item['published'] == '20260819'
    assert item['duration'] == pytest.approx(61.2)
    assert item['bytes'] == 5
    assert item['audio_url'] == '/out/agents/2026-08-20-d529/abc123-some-slug/audio.mp3'
    assert item['transcript_url'] == '/out/agents/2026-08-20-d529/abc123-some-slug/transcript.json'
    assert item['summary_url'] == '/out/agents/2026-08-20-d529/abc123-some-slug/summary.html'
    assert item['position_s'] == 0
    assert item['notes'] == []


def test_manifest_includes_audio_only_items(out_root: Path):
    run_dir = _make_agent_item(out_root, 'r1', 'aud-only', 'Audio Only')
    (run_dir / 'summary.html').unlink()
    (run_dir / 'transcript.json').unlink()
    (run_dir / 'curator.json').write_text('{"priority": 2, "duration": 1234, "reason": "fits profile"}')
    stale = _make_agent_item(out_root, 'r1', 'bad-summary', 'Stale')
    (stale / 'summary.html').write_text('Execution error')
    client = TestClient(create_app(out_root))

    items = {i['id']: i for i in client.get('/api/manifest?device=pixel').json()}
    assert set(items) == {'aud', 'bad'}
    item = items['aud']
    assert item['summarized'] is False
    assert item['priority'] == 2
    assert item['reason'] == 'fits profile'
    assert item['duration'] == 1234  # curator fallback when there is no transcript
    assert item['summary_url'].endswith('/summary.html')  # present; the app tolerates 404
    assert items['bad']['summarized'] is False
    assert items['bad']['duration'] == pytest.approx(61.2)


def test_manifest_priority_prefers_assessed(out_root: Path):
    run_dir = _make_agent_item(out_root, 'r1', 'ass-x', 'Assessed')
    (run_dir / 'curator.json').write_text(
        json.dumps(
            {
                'priority': 5,
                'reason': 'ranker says',
                'assessed': {'verdict': 'boost', 'priority': 1, 'reason': 'great content', 'ts': 't'},
            }
        )
    )
    client = TestClient(create_app(out_root))

    item = client.get('/api/manifest?device=pixel').json()[0]
    assert item['priority'] == 1
    assert item['ranker_priority'] == 5
    assert item['verdict'] == 'boost'
    assert item['assess_reason'] == 'great content'
    assert item['reason'] == 'ranker says'


def test_manifest_excludes_finished_and_skipped(out_root: Path):
    _make_agent_item(out_root, 'r1', 'fin-x')
    _make_agent_item(out_root, 'r1', 'skp-y')
    _make_agent_item(out_root, 'r1', 'keep-z')
    client = TestClient(create_app(out_root))
    events = [
        {'id': 'e1', 'ts': 't', 'video': 'fin', 'device': 'pixel', 'type': 'finished'},
        {'id': 'e2', 'ts': 't', 'video': 'skp', 'device': 'pixel', 'type': 'skip'},
    ]
    assert client.post('/api/feedback/events', json=events).status_code == 200

    ids = [i['id'] for i in client.get('/api/manifest?device=pixel').json()]
    assert ids == ['keep']


def test_manifest_position_from_latest_progress(out_root: Path):
    _make_agent_item(out_root, 'r1', 'abc-x')
    client = TestClient(create_app(out_root))

    def ev(i: str, hour: int, **rest: object) -> dict:
        return {'id': i, 'ts': f'2026-08-20T{hour}:00:00Z', 'video': 'abc', 'device': 'pixel', **rest}

    events = [
        ev('e1', 10, type='progress', pos_s=10),
        ev('e2', 12, type='progress', pos_s=42.5),
        ev('e3', 11, type='progress', pos_s=20),
        ev('e4', 13, type='note', text='good'),
    ]
    client.post('/api/feedback/events', json=events)

    item = client.get('/api/manifest?device=pixel').json()[0]
    assert item['position_s'] == pytest.approx(42.5)
    assert item['notes'] == ['good']


def test_events_dedupe_and_persist(out_root: Path):
    client = TestClient(create_app(out_root))
    ev = {'id': 'e1', 'ts': 't', 'video': 'v', 'device': 'pixel', 'type': 'downloaded'}

    first = client.post('/api/feedback/events', json=[ev])
    second = client.post('/api/feedback/events', json=[ev])

    assert first.json() == {'accepted': ['e1']}
    assert second.json() == {'accepted': ['e1']}
    lines = (out_root / 'feedback' / 'events.jsonl').read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])['received']


def test_events_invalid_type_422(client: TestClient):
    ev = {'id': 'e1', 'ts': 't', 'video': 'v', 'device': 'pixel', 'type': 'bogus'}
    assert client.post('/api/feedback/events', json=[ev]).status_code == 422
    assert client.post('/api/feedback/events', json={'not': 'a list'}).status_code == 422


def test_out_supports_range(out_root: Path):
    _make_agent_item(out_root, 'r1', 'abc-x', audio=b'0123456789')
    client = TestClient(create_app(out_root))

    resp = client.get('/out/agents/r1/abc-x/audio.mp3', headers={'Range': 'bytes=4-'})
    assert resp.status_code == 206
    assert resp.content == b'456789'


def test_ls_lists_dirs_first_and_files(out_root: Path):
    run_dir = _make_summary(out_root, 'vid1', 'T')
    (run_dir / 'meta.json').write_text('{"title": "x"}')
    (out_root / 'agents' / 'run1').mkdir(parents=True)
    client = TestClient(create_app(out_root))

    root = client.get('/api/ls').json()
    assert [e['name'] for e in root] == ['agents', 'vid1']
    assert root[0]['kind'] == 'dir'
    assert root[0]['bytes'] is None

    entries = client.get('/api/ls', params={'path': 'vid1'}).json()
    assert [(e['name'], e['kind'], e['path']) for e in entries] == [
        ('meta.json', 'json', 'vid1/meta.json'),
        ('summary.html', 'html', 'vid1/summary.html'),
    ]


def test_ls_rejects_escape_and_missing(client: TestClient, out_root: Path):
    (out_root.parent / 'secret').mkdir()
    assert client.get('/api/ls', params={'path': '../secret'}).status_code == 400
    assert client.get('/api/ls', params={'path': '/etc'}).status_code == 400
    assert client.get('/api/ls', params={'path': 'nope'}).status_code == 404


def test_nav_groups_mine_and_runs(out_root: Path):
    run_dir = _make_summary(out_root, 'vid1', 'Mine Video')
    (run_dir / 'meta.json').write_text('{"title": "Mine Video", "url": "https://youtu.be/v"}')
    (out_root / 'failed').mkdir()
    (out_root / 'failed' / 'meta.json').write_text('{"title": "Broken", "url": "u"}')
    (out_root / 'feedback').mkdir()
    a = _make_agent_item(out_root, '2026-08-20-d529', 'aaa-first', 'Pick A')
    (a / 'curator.json').write_text(
        '{"priority": 2, "channel": "Ch A", "reason": "why", "assessed": {"verdict": "demote", "priority": 4}}'
    )
    b = _make_agent_item(out_root, '2026-08-20-d529', 'bbb-second', 'Pick B')
    (b / 'curator.json').write_text('{"priority": 1, "channel": "Ch B"}')
    pending = out_root / 'agents' / '2026-08-20-d529' / 'ccc-pending'
    pending.mkdir()
    (pending / 'meta.json').write_text('{"title": "Pending"}')
    (pending / 'audio.mp3').write_bytes(b'x')
    (out_root / 'agents' / '2026-08-20-d529' / 'digest.html').write_text('<html></html>')
    (out_root / 'agents' / '2026-08-19-0000').mkdir()
    client = TestClient(create_app(out_root))

    nav = client.get('/api/nav').json()
    assert sorted((v['id'], v['status']) for v in nav['mine']) == [('failed', 'failed'), ('vid1', 'done')]
    assert 'agents' not in [v['id'] for v in nav['mine']]
    assert [r['name'] for r in nav['runs']] == ['2026-08-20-d529', '2026-08-19-0000']
    run = nav['runs'][0]
    assert run['digest'] == 'agents/2026-08-20-d529/digest.html'
    # priority ascending, unknown priority last
    assert [(i['title'], i['status'], i['priority']) for i in run['items']] == [
        ('Pick B', 'done', 1),
        ('Pick A', 'done', 2),
        ('Pending', 'pending', None),
    ]
    assert run['items'][1]['channel'] == 'Ch A'
    assert run['items'][1]['reason'] == 'why'
    assert run['items'][1]['verdict'] == 'demote'
    assert run['items'][1]['assessed_priority'] == 4
    assert run['items'][0]['verdict'] is None
    assert run['items'][1]['duration'] == 61.2
    assert 'summary.html' in run['items'][0]['files']
    assert nav['runs'][1]['items'] == []


def test_browse_redirects_to_app_route(client: TestClient):
    resp = client.get('/browse/agents/run', follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers['location'] == '/#/agents/run'


def test_index_is_the_app_shell(client: TestClient):
    page = client.get('/').text
    assert '/api/nav' in page
    assert '<aside>' in page


def test_manifest_and_nav_fall_back_to_meta_upload_date_and_channel(out_root: Path):
    run_dir = _make_agent_item(out_root, 'r1', 'meta-x', 'From Meta')
    (run_dir / 'meta.json').write_text(
        json.dumps({'id': 'meta', 'title': 'From Meta', 'url': 'u', 'upload_date': '20260818', 'channel': 'MetaCh'})
    )
    other = _make_agent_item(out_root, 'r1', 'cur-y', 'From Curator')
    (other / 'meta.json').write_text(
        json.dumps({'id': 'cur', 'title': 'From Curator', 'url': 'u', 'upload_date': '20260101', 'channel': 'MetaCh'})
    )
    (other / 'curator.json').write_text('{"upload_date": "20260819", "channel": "CuratorCh"}')
    client = TestClient(create_app(out_root))

    items = {i['id']: i for i in client.get('/api/manifest?device=pixel').json()}
    assert (items['meta']['published'], items['meta']['channel']) == ('20260818', 'MetaCh')
    assert (items['cur']['published'], items['cur']['channel']) == ('20260819', 'CuratorCh')
    nav = {i['id']: i for i in client.get('/api/nav').json()['runs'][0]['items']}
    assert (nav['meta-x']['published'], nav['meta-x']['channel']) == ('20260818', 'MetaCh')
    assert (nav['cur-y']['published'], nav['cur-y']['channel']) == ('20260819', 'CuratorCh')


def test_index_shell_ships_age_formatter_fed_by_published(client: TestClient):
    """The sidebar/meta-strip age is computed client-side by `age()` (unit-tested
    in tests/ui/age.test.mjs) from each nav item's `published` (YYYYMMDD)."""
    page = client.get('/').text
    assert '// @age-start' in page
    assert '// @age-end' in page
    assert 'age(it.published, null)' in page
