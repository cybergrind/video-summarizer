import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from video_summarizer.webapp import _resolve_run_dir, create_app, list_manifest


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
    assert item['rating'] is None


def test_manifest_carries_effective_rating(out_root: Path):
    _make_agent_item(out_root, '2026-08-20-d529', 'abc123-some-slug', 'Hello', audio=b'12345')
    client = TestClient(create_app(out_root))
    events = [
        {'id': 'r1', 'ts': '2026-08-20T10:00:00Z', 'video': 'abc123', 'device': 'pixel', 'type': 'rating', 'value': 4},
        {'id': 'r2', 'ts': '2026-08-20T11:00:00Z', 'video': 'abc123', 'device': 'tablet', 'type': 'rating', 'value': 9},
    ]
    assert client.post('/api/feedback/events', json=events).status_code == 200
    # the latest rating from any device: a reinstalled or second phone can still sort by it
    assert client.get('/api/manifest').json()[0]['rating'] == 9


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
        {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'fin', 'device': 'pixel', 'type': 'finished'},
        {'id': 'e2', 'ts': '2026-08-20T10:00:00Z', 'video': 'skp', 'device': 'pixel', 'type': 'skip'},
    ]
    assert client.post('/api/feedback/events', json=events).status_code == 200

    ids = [i['id'] for i in client.get('/api/manifest?device=pixel').json()]
    assert ids == ['keep']


NOW = datetime(2026, 8, 27, 12, 0, tzinfo=UTC)


def test_manifest_retires_stale_items_news_first(out_root: Path):
    from video_summarizer.feedback import append_events

    def item(run: str, name: str, curator: dict) -> None:
        run_dir = _make_agent_item(out_root, run, name)
        (run_dir / 'curator.json').write_text(json.dumps(curator))

    item('2026-08-26-aaaa', 'freshnews-x', {'topic': 'us-politics-news'})  # 1 day old news: kept
    item('2026-08-23-bbbb', 'oldnews-x', {'topic': 'ukraine-war'})  # 4 days: past the 3-day news TTL
    item('2026-08-23-bbbb', 'tagged-x', {'topic': 'linux', 'reason_tags': ['significant-news']})  # tag counts as news
    item('2026-08-23-bbbb', 'evergreen-x', {'topic': 'rust-async'})  # 4 days, not news: kept
    item('2026-08-10-cccc', 'ancient-x', {'topic': 'rust-async'})  # 17 days: past the 14-day default TTL
    item('2026-08-10-cccc', 'started-x', {'topic': 'ukraine-war'})  # old news, but started: pinned
    progress = {'id': 'p1', 'ts': '2026-08-25T10:00:00Z', 'video': 'started', 'device': 'pixel', 'type': 'progress'}
    append_events(out_root, [{**progress, 'pos_s': 30}])

    ids = {i['id'] for i in list_manifest(out_root, now=NOW)}
    assert ids == {'freshnews', 'evergreen', 'started'}


def test_manifest_undated_runs_never_expire(out_root: Path):
    _make_agent_item(out_root, 'r1', 'abc-x')
    assert [i['id'] for i in list_manifest(out_root, now=NOW)] == ['abc']


def test_manifest_byte_budget_drops_oldest_runs(out_root: Path, monkeypatch: pytest.MonkeyPatch):
    from video_summarizer import webapp
    from video_summarizer.feedback import append_events

    _make_agent_item(out_root, '2026-08-27-aaaa', 'new-x', audio=b'123456')
    _make_agent_item(out_root, '2026-08-26-bbbb', 'mid-x', audio=b'123456')
    _make_agent_item(out_root, '2026-08-25-cccc', 'old-x', audio=b'123456')
    _make_agent_item(out_root, '2026-08-25-cccc', 'pin-x', audio=b'123456')
    append_events(
        out_root,
        [{'id': 'p1', 'ts': '2026-08-26T10:00:00Z', 'video': 'pin', 'device': 'pixel', 'type': 'progress', 'pos_s': 5}],
    )
    monkeypatch.setattr(webapp, 'MAX_MANIFEST_BYTES', 13)

    # newest runs fill the budget (6 + 6 bytes); 'old' does not fit, 'pin' is started so it stays anyway
    ids = {i['id'] for i in list_manifest(out_root, now=NOW)}
    assert ids == {'new', 'mid', 'pin'}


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
    ev = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'v', 'device': 'pixel', 'type': 'downloaded'}

    first = client.post('/api/feedback/events', json=[ev])
    second = client.post('/api/feedback/events', json=[ev])

    assert first.json() == {'accepted': ['e1']}
    assert second.json() == {'accepted': ['e1']}
    lines = (out_root / 'feedback' / 'events.jsonl').read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])['received']


def test_events_invalid_type_422(client: TestClient):
    ev = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'v', 'device': 'pixel', 'type': 'bogus'}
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
    assert run['items'][1]['duration'] == pytest.approx(61.2)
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
    in tests/ui/age.test.mjs) from each nav item's `published_at` (ISO), falling back to `published` (YYYYMMDD)."""
    page = client.get('/').text
    assert '// @age-start' in page
    assert '// @age-end' in page
    assert 'age(it.published_at, it.published)' in page


# --- discovery-design §7: audio notes, events listing, rebuild hook ---


def _audio_client(out_root: Path, transcriber=None, on_events=None) -> TestClient:
    out_root.mkdir(parents=True, exist_ok=True)
    return TestClient(create_app(out_root, transcriber=transcriber, on_events=on_events))


def test_audio_upload_stores_file_and_appends_transcribed_note(out_root: Path):
    seen: list[Path] = []

    def transcriber(path: Path) -> tuple[str, str]:
        seen.append(path)
        return 'the io_uring part is outdated', 'en'

    client = _audio_client(out_root, transcriber)
    resp = client.post(
        '/api/feedback/audio',
        data={'video': 'abc', 'device': 'pixel', 'position_s': '760.5', 'ts': '2026-08-20T10:00:00Z'},
        files={'audio': ('note.m4a', b'\x00\x00\x00\x1cftypM4A ', 'audio/mp4')},
    )

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body['id']
    assert body['audio_path'].startswith('feedback/audio/')
    assert body['audio_path'].endswith('.m4a')
    stored = out_root / body['audio_path']
    assert stored.read_bytes() == b'\x00\x00\x00\x1cftypM4A '
    assert seen == [stored]
    events = client.get('/api/feedback/events', params={'video': 'abc'}).json()
    assert len(events) == 1
    ev = events[0]
    assert ev['id'] == body['id']
    assert ev['type'] == 'audio_note'
    assert ev['text'] == 'the io_uring part is outdated'
    assert ev['lang'] == 'en'
    assert ev['position_s'] == pytest.approx(760.5)
    assert ev['audio_path'] == body['audio_path']
    assert ev['ts'] == '2026-08-20T10:00:00Z'
    assert ev['device'] == 'pixel'


def test_audio_upload_uses_client_id_and_is_idempotent(out_root: Path):
    client = _audio_client(out_root, lambda p: ('x', 'ru'))
    for _ in range(2):
        resp = client.post(
            '/api/feedback/audio',
            data={'video': 'abc', 'device': 'pixel', 'position_s': '1', 'id': 'client-uuid'},
            files={'audio': ('n.ogg', b'OggS', 'audio/ogg')},
        )
        assert resp.status_code == 202
        assert resp.json()['id'] == 'client-uuid'
    assert len(client.get('/api/feedback/events').json()) == 1


def test_audio_upload_rejects_other_content_and_oversize(out_root: Path):
    client = _audio_client(out_root, lambda p: ('x', 'en'))
    data = {'video': 'abc', 'device': 'pixel', 'position_s': '1'}
    bad = client.post('/api/feedback/audio', data=data, files={'audio': ('x.txt', b'hello', 'text/plain')})
    assert bad.status_code == 415
    big = client.post(
        '/api/feedback/audio', data=data, files={'audio': ('x.wav', b'0' * (25 * 1024 * 1024 + 1), 'audio/wav')}
    )
    assert big.status_code == 413
    assert not (out_root / 'feedback' / 'audio').exists()  # nothing stored for rejected uploads
    assert client.get('/api/feedback/events').json() == []


def test_audio_upload_transcriber_failure_still_records_event(out_root: Path):
    def boom(path: Path) -> tuple[str, str]:
        raise RuntimeError('whisper exploded')

    client = _audio_client(out_root, boom)
    resp = client.post(
        '/api/feedback/audio',
        data={'video': 'abc', 'device': 'pixel', 'position_s': '1'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert resp.status_code == 202
    (ev,) = client.get('/api/feedback/events').json()
    assert ev['type'] == 'audio_note'
    assert ev['text'] == ''
    assert 'whisper exploded' in ev['error']


def test_audio_ask_without_video_appends_ask_event(out_root: Path):
    client = _audio_client(out_root, lambda p: ('anything new on io_uring?', 'en'))
    resp = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel', 'ts': '2026-08-20T10:00:00Z', 'id': 'ask-1'},
        files={'audio': ('ask.m4a', b'\x00\x00\x00\x1cftypM4A ', 'audio/mp4')},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json() == {'id': 'ask-1', 'status': 'accepted', 'audio_path': resp.json()['audio_path']}
    (ev,) = client.get('/api/feedback/events').json()
    assert ev['type'] == 'ask'
    assert ev['id'] == 'ask-1'
    assert ev['video'] is None
    assert ev['text'] == 'anything new on io_uring?'
    assert ev['lang'] == 'en'
    assert ev['audio_path'] == resp.json()['audio_path']
    assert ev['device'] == 'pixel'
    assert ev['ts'] == '2026-08-20T10:00:00Z'
    assert 'position_s' not in ev
    assert 'error' not in ev
    assert (out_root / ev['audio_path']).read_bytes() == b'\x00\x00\x00\x1cftypM4A '


def test_audio_ask_with_video_is_tied_to_it(out_root: Path):
    client = _audio_client(out_root, lambda p: ('more like this one', 'ru'))
    resp = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'video': 'abc', 'device': 'pixel'},
        files={'audio': ('ask.ogg', b'OggS', 'audio/ogg')},
    )
    assert resp.status_code == 202
    (ev,) = client.get('/api/feedback/events', params={'video': 'abc'}).json()
    assert ev['type'] == 'ask'
    assert ev['video'] == 'abc'
    assert ev['text'] == 'more like this one'
    # an empty `video` means "not tied to an item", like a missing one
    resp = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'video': '', 'device': 'pixel', 'id': 'ask-2'},
        files={'audio': ('ask.ogg', b'OggS', 'audio/ogg')},
    )
    assert resp.status_code == 202
    assert [e['video'] for e in client.get('/api/feedback/events').json()] == ['abc', None]


def test_audio_default_kind_is_note_and_invalid_kind_422(out_root: Path):
    client = _audio_client(out_root, lambda p: ('x', 'en'))
    ok = client.post(
        '/api/feedback/audio',
        data={'video': 'abc', 'device': 'pixel', 'position_s': '1'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert ok.status_code == 202
    (ev,) = client.get('/api/feedback/events').json()
    assert ev['type'] == 'audio_note'
    assert ev['position_s'] == 1
    bad = client.post(
        '/api/feedback/audio',
        data={'kind': 'question', 'device': 'pixel'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert bad.status_code == 422
    # kind=note still needs video + position_s
    missing = client.post(
        '/api/feedback/audio',
        data={'kind': 'note', 'device': 'pixel'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert missing.status_code == 422
    assert len(list((out_root / 'feedback' / 'audio').glob('*.wav'))) == 1


def test_audio_ask_empty_transcript_keeps_event_with_error(out_root: Path):
    client = _audio_client(out_root, lambda p: ('', ''))
    resp = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert resp.status_code == 202
    (ev,) = client.get('/api/feedback/events').json()
    assert ev['type'] == 'ask'
    assert ev['text'] == ''
    assert ev['error'] == 'empty transcript'
    assert ev['audio_path'] == resp.json()['audio_path']


def test_audio_ask_retry_is_idempotent(out_root: Path):
    calls: list[Path] = []

    def transcriber(p: Path) -> tuple[str, str]:
        calls.append(p)
        return 'same ask', 'en'

    client = _audio_client(out_root, transcriber)
    first = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel', 'id': 'ask-9'},
        files={'audio': ('n.ogg', b'OggS', 'audio/ogg')},
    )
    retry = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel', 'id': 'ask-9'},
        files={'audio': ('n.ogg', b'OggS', 'audio/ogg')},
    )
    assert first.json() == {'id': 'ask-9', 'status': 'accepted', 'audio_path': first.json()['audio_path']}
    assert retry.json() == {'id': 'ask-9', 'status': 'known', 'audio_path': first.json()['audio_path']}
    assert len(calls) == 1
    assert [e['type'] for e in client.get('/api/feedback/events').json()] == ['ask']
    assert not list((out_root / 'feedback' / 'audio' / 'pending').glob('*.json'))


def test_events_endpoint_filters_by_video(out_root: Path):
    client = _audio_client(out_root)
    batch = [
        {'id': 'e1', 'ts': '2026-08-20T10:00:01Z', 'video': 'a', 'device': 'pixel', 'type': 'tag', 'tag': 'clickbait'},
        {
            'id': 'e2',
            'ts': '2026-08-20T10:00:02Z',
            'video': 'b',
            'device': 'pixel',
            'type': 'dispute',
            'verdict': 'skip',
        },
        {'id': 'e3', 'ts': '2026-08-20T10:00:03Z', 'device': 'pixel', 'type': 'ask', 'text': 'more rust'},
    ]
    assert client.post('/api/feedback/events', json=batch).status_code == 200
    assert [e['id'] for e in client.get('/api/feedback/events').json()] == ['e1', 'e2', 'e3']
    assert [e['id'] for e in client.get('/api/feedback/events', params={'video': 'a'}).json()] == ['e1']
    assert client.get('/api/feedback/events', params={'video': 'zzz'}).json() == []


def test_events_trigger_rebuild_hook_once_per_batch(out_root: Path):
    calls: list[int] = []
    client = _audio_client(out_root, lambda p: ('x', 'en'), on_events=lambda: calls.append(1))
    batch = [
        {
            'id': f'e{i}',
            'ts': '2026-08-20T10:00:00Z',
            'video': 'a',
            'device': 'pixel',
            'type': 'tag',
            'tag': 'too-basic',
        }
        for i in range(3)
    ]
    client.post('/api/feedback/events', json=batch)
    assert calls == [1]
    client.post(
        '/api/feedback/audio',
        data={'video': 'abc', 'device': 'pixel', 'position_s': '1'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert calls == [1, 1]


def test_dispute_restores_item_to_manifest(out_root: Path):
    _make_agent_item(out_root, 'r1', 'abc-x')
    client = _audio_client(out_root)
    skip = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'abc', 'device': 'pixel', 'type': 'skip'}
    client.post('/api/feedback/events', json=[skip])
    assert client.get('/api/manifest').json() == []
    dispute = {**skip, 'id': 'e2', 'ts': '2026-08-20T11:00:00Z', 'type': 'dispute', 'verdict': 'skip'}
    client.post('/api/feedback/events', json=[dispute])
    assert [i['id'] for i in client.get('/api/manifest').json()] == ['abc']


def test_old_android_payloads_still_accepted(out_root: Path):
    """The shipped app sends every optional field as null; nothing new may be required."""
    client = _audio_client(out_root)
    old = [
        {
            'id': 'o1',
            'ts': '2026-08-20T10:00:00Z',
            'video': 'v',
            'device': 'pixel',
            'type': 'progress',
            'pos_s': 3.0,
            'value': None,
            'text': None,
        },
        {
            'id': 'o2',
            'ts': '2026-08-20T10:00:00Z',
            'video': 'v',
            'device': 'pixel',
            'type': 'note',
            'pos_s': None,
            'value': None,
            'text': 'hi',
        },
        {
            'id': 'o3',
            'ts': '2026-08-20T10:00:00Z',
            'video': 'v',
            'device': 'pixel',
            'type': 'rating',
            'pos_s': None,
            'value': 8,
            'text': None,
        },
    ]
    assert client.post('/api/feedback/events', json=old).status_code == 200


def test_manifest_and_nav_expose_reason_tags_topic_explore(out_root: Path):
    from video_summarizer.nav import build_nav

    run_dir = out_root / 'agents' / '2026-08-20-aaaa' / 'vid1-slug'
    run_dir.mkdir(parents=True)
    (run_dir / 'meta.json').write_text('{"id": "vid1", "title": "T", "url": "u"}')
    (run_dir / 'audio.mp3').write_bytes(b'x')
    (run_dir / 'curator.json').write_text(
        json.dumps(
            {
                'priority': 2,
                'topic': 'rust-async',
                'reason_tags': ['matches-profile', 'explore'],
                'explore': True,
                'links': ['videos/zz'],
                'assessed': {
                    'verdict': 'keep',
                    'priority': 2,
                    'reason_tags': ['second-hand'],
                    'overlaps': ['videos/zz'],
                },
            }
        )
    )
    item = list_manifest(out_root, now=NOW)[0]
    assert item['topic'] == 'rust-async'
    assert item['reason_tags'] == ['matches-profile', 'explore']
    assert item['explore'] is True
    assert item['assess_tags'] == ['second-hand']
    assert item['overlaps'] == ['videos/zz']
    assert item['links'] == ['videos/zz']
    nav_item = build_nav(out_root, set(), lambda d: 'T')['runs'][0]['items'][0]
    assert nav_item['reason_tags'] == ['matches-profile', 'explore']
    assert nav_item['links'] == ['videos/zz']
    assert nav_item['explore'] is True
    assert nav_item['topic'] == 'rust-async'
    # defaults stay additive/backward compatible
    (run_dir / 'curator.json').write_text('{"priority": 2}')
    item = list_manifest(out_root, now=NOW)[0]
    assert item['reason_tags'] == []
    assert item['links'] == []
    assert build_nav(out_root, set(), lambda d: 'T')['runs'][0]['items'][0]['links'] == []
    assert item['explore'] is False
    assert item['assess_tags'] == []
    assert item['overlaps'] == []


def test_audio_retry_while_transcribing_returns_same_id_and_transcribes_once(out_root: Path):
    import threading

    gate = threading.Event()
    calls: list[Path] = []

    def slow(path: Path) -> tuple[str, str]:
        calls.append(path)
        gate.wait(5)
        return 'done', 'en'

    client = _audio_client(out_root, slow)
    post = lambda: client.post(  # noqa: E731
        '/api/feedback/audio',
        data={'video': 'abc', 'device': 'pixel', 'position_s': '1', 'id': 'client-uuid'},
        files={'audio': ('n.ogg', b'OggS', 'audio/ogg')},
    )
    results: list = []
    first = threading.Thread(target=lambda: results.append(post()))
    first.start()
    while not calls:  # the first upload is now inside the transcriber
        threading.Event().wait(0.01)
    retry = post()
    assert retry.status_code == 202
    assert retry.json()['id'] == 'client-uuid'
    assert retry.json()['status'] == 'pending'
    gate.set()
    first.join(5)
    assert results[0].json()['audio_path'] == retry.json()['audio_path']
    assert len(calls) == 1
    assert len(list((out_root / 'feedback' / 'audio').glob('*.ogg'))) == 1
    events = client.get('/api/feedback/events').json()
    assert [e['id'] for e in events] == ['client-uuid']
    assert events[0]['text'] == 'done'
    assert not list((out_root / 'feedback' / 'audio' / 'pending').glob('*.json'))  # receipt released
    # a retry after completion is still 'known'
    assert post().json()['status'] == 'known'


def test_delete_and_retry_never_touch_reserved_dirs(out_root: Path):
    client = _audio_client(out_root)
    ev = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'v', 'device': 'pixel', 'type': 'downloaded'}
    assert client.post('/api/feedback/events', json=[ev]).status_code == 200
    (out_root / 'kb').mkdir()
    (out_root / 'kb' / 'rules.md').write_text('- never channel: x\n')
    (out_root / 'agents' / 'r1').mkdir(parents=True)
    (out_root / 'eval').mkdir()
    (out_root / 'plain').mkdir()  # a directory that was never a video (no meta.json / summary.html)
    for name in ('feedback', 'kb', 'agents', 'eval', 'plain'):
        assert client.delete(f'/api/videos/{name}').status_code == 404, name
        assert client.post(f'/api/videos/{name}/retry').status_code == 404, name
    assert (out_root / 'feedback' / 'events.jsonl').is_file()
    assert len(client.get('/api/feedback/events').json()) == 1
    assert (out_root / 'kb' / 'rules.md').is_file()
    assert (out_root / 'agents' / 'r1').is_dir()
    assert (out_root / 'plain').is_dir()


def test_audio_upload_rejects_non_finite_position(out_root: Path):
    client = _audio_client(out_root, lambda p: ('x', 'en'))
    for bad in ('nan', 'inf', '-inf'):
        resp = client.post(
            '/api/feedback/audio',
            data={'video': 'abc', 'device': 'pixel', 'position_s': bad},
            files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
        )
        assert resp.status_code == 422, bad
    assert not (out_root / 'feedback' / 'audio').exists()


def test_manifest_survives_truncated_events_line(out_root: Path):
    _make_agent_item(out_root, 'r1', 'abc-x')
    client = _audio_client(out_root)
    ev = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'abc', 'device': 'pixel', 'type': 'progress', 'pos_s': 7}
    client.post('/api/feedback/events', json=[ev])
    with (out_root / 'feedback' / 'events.jsonl').open('a') as fh:
        fh.write('{"id": "e2", "ts": "2026-08-2')  # killed mid-append
    items = client.get('/api/manifest').json()
    assert [i['id'] for i in items] == ['abc']
    assert items[0]['position_s'] == 7
    assert [e['id'] for e in client.get('/api/feedback/events').json()] == ['e1']


# --- jobs + ask-triggered processing -----------------------------------------------------------


def _wait_for(pred, timeout: float = 3.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError('timed out')
        time.sleep(0.01)


def _jobs_client(out_root: Path, calls: list, transcriber=None, ask_delay: float = 0.01):
    from video_summarizer.jobs import Jobs

    out_root.mkdir(parents=True, exist_ok=True)
    jobs = Jobs(out_root, runner=lambda kind, opts, log: calls.append((kind, opts)))
    app = create_app(out_root, transcriber=transcriber, on_events=lambda: None, jobs=jobs, ask_delay=ask_delay)
    return TestClient(app), jobs


def test_jobs_endpoints_start_report_and_queue(out_root: Path):
    calls: list = []
    client, jobs = _jobs_client(out_root, calls)
    idle = client.get('/api/jobs').json()
    assert set(idle) == {'curate', 'research', 'reconcile'}
    assert idle['curate']['state'] == 'idle'
    resp = client.post('/api/jobs/curate', json={'hours': 2})
    assert resp.status_code == 202, resp.text
    assert resp.json()['kind'] == 'curate'
    assert resp.json()['state'] in ('waiting', 'running', 'done')
    jobs.wait(3)
    assert calls == [('curate', {'hours': 2})]
    resp = client.post('/api/jobs/research')
    assert resp.status_code == 202
    jobs.wait(3)
    assert calls[-1] == ('research', {})
    status = client.get('/api/jobs').json()
    assert status['curate']['state'] == 'done'
    assert status['research']['state'] == 'done'
    assert 'counts' in status['curate']
    assert status['curate']['stale'] is False
    assert status['curate']['max_age_s'] == 90 * 60
    assert client.post('/api/jobs/nope').status_code == 404
    assert client.post('/api/jobs/curate', json={'hours': 'x'}).status_code == 422


def test_default_jobs_rebuild_vault_after_each_run(out_root: Path):
    from video_summarizer.jobs import Jobs

    out_root.mkdir(parents=True, exist_ok=True)
    rebuilt: list[int] = []
    jobs = Jobs(out_root, runner=lambda kind, opts, log: None)
    create_app(out_root, on_events=lambda: rebuilt.append(1), jobs=jobs)
    jobs.submit('research')
    jobs.wait(3)
    assert rebuilt == [1]


def test_ask_event_schedules_research_then_curate(out_root: Path):
    calls: list = []
    client, jobs = _jobs_client(out_root, calls)
    ev = {'id': 'a1', 'ts': '2026-08-21T10:00:00Z', 'video': None, 'device': 'p', 'type': 'ask', 'text': 'new stuff'}
    assert client.post('/api/feedback/events', json=[ev]).status_code == 200
    _wait_for(lambda: len(calls) >= 4 and calls[-1] == ('curate', {}))
    jobs.wait(3)
    # fast lane first (one rank batch around the ask text), then the full curate, one-question research,
    # reconcile, curate again with the research notes in the vault
    assert calls[0] == ('curate', {'fast': True, 'ask': 'new stuff'})
    kinds = [c[0] for c in calls]
    assert 'research' in kinds
    assert kinds.index('research') < kinds.index('reconcile')
    assert ('curate', {}) in calls[1:]
    assert calls[-1] == ('curate', {})
    assert dict(calls)['research'] == {'questions': 1}
    # non-ask events do not trigger anything
    calls.clear()
    prog = {'id': 'p1', 'ts': '2026-08-21T10:00:01Z', 'video': 'v', 'device': 'p', 'type': 'progress', 'pos_s': 1}
    client.post('/api/feedback/events', json=[prog])
    import time

    time.sleep(0.1)
    jobs.wait(3)
    assert calls == []


def test_audio_ask_schedules_research_once_transcribed(out_root: Path):
    calls: list = []
    client, jobs = _jobs_client(out_root, calls, transcriber=lambda p: ('find talks about io_uring', 'en'))
    resp = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel'},
        files={'audio': ('ask.m4a', b'\x00\x00\x00\x1cftypM4A ', 'audio/mp4')},
    )
    assert resp.status_code == 202
    _wait_for(lambda: len(calls) >= 4 and calls[-1] == ('curate', {}))
    jobs.wait(3)
    assert calls[0] == ('curate', {'fast': True, 'ask': 'find talks about io_uring'})
    assert [c[0] for c in calls].count('curate') >= 2
    assert [c[0] for c in calls][-2:] == ['reconcile', 'curate']


def test_research_job_resolves_ask_with_ask_done(out_root: Path, monkeypatch):
    """The research job runs vsum-research in-process here (fake agents): the ask gets an
    ask_done event and the note's sidecar carries reason ask:<slug> for the curator."""
    from video_summarizer import jobs as jobs_mod, research

    monkeypatch.chdir(out_root.parent)  # never touch the repo's real out/ even if --out were ignored
    vault = out_root / 'kb'
    (vault / 'asks').mkdir(parents=True)
    (vault / 'asks' / '2026-08-21-find-new.md').write_text(
        '---\nid: ask-1\ndate: 2026-08-21\nstatus: open\n---\n# find new\n'
    )
    (vault / 'profile.md').write_text('# Profile\n')
    (vault / 'rules.md').write_text('')

    def fake_runner(brief: str, target: Path) -> None:
        target.write_text(
            json.dumps(
                {'candidates': [{'url': 'https://youtu.be/abcdefghijk', 'title': 'T', 'why': 'w', 'confidence': 0.9}]}
            )
        )

    monkeypatch.setattr(research, 'default_runners', lambda timeout: {'claude': fake_runner})
    monkeypatch.setattr(research, '_yt_probe', lambda url: None)
    monkeypatch.setenv('VSUM_JOB_LOCK_HELD', 'research')  # in-process: the Jobs thread holds the lock

    def runner(kind: str, opts: dict, log: Path) -> None:
        assert kind == 'research'
        assert research.main(['--out', str(out_root), 'run', '--agents', 'claude']) == 0

    jobs = jobs_mod.Jobs(out_root, runner=runner)
    jobs.submit('research')
    jobs.wait(5)
    assert jobs.status()['research']['state'] == 'done', jobs.status()
    events = TestClient(create_app(out_root, on_events=lambda: None, jobs=jobs)).get('/api/feedback/events').json()
    done = [e for e in events if e['type'] == 'ask_done']
    assert len(done) == 1
    assert done[0]['ask'] == 'ask-1'
    (sidecar,) = (vault / 'research').glob('*.json')
    assert json.loads(sidecar.read_text())['reason'] == 'ask:2026-08-21-find-new'


def test_manifest_reason_is_ask_tag_for_ask_driven_pick(out_root: Path):
    run_dir = _make_agent_item(out_root, '2026-08-21-ab', 'x1')
    (run_dir / 'curator.json').write_text(
        json.dumps({'reason': 'ranker says', 'reason_tag': 'ask:2026-08-21-find-new', 'priority': 1})
    )
    other = _make_agent_item(out_root, '2026-08-21-ab', 'x2')
    (other / 'curator.json').write_text(json.dumps({'reason': 'plain', 'priority': 2}))
    items = {i['id']: i for i in list_manifest(out_root, now=NOW)}
    assert items['x1']['reason'] == 'ask:2026-08-21-find-new'
    assert items['x1']['ranker_reason'] == 'ranker says'
    assert items['x1']['reason_tag'] == 'ask:2026-08-21-find-new'
    assert items['x2']['reason'] == 'plain'
    assert items['x2']['reason_tag'] is None


def test_write_curator_keeps_reason_tag(tmp_path: Path):
    from video_summarizer import recommend

    run_dir = tmp_path / 'run'
    (run_dir / 'v1').mkdir(parents=True)
    (run_dir / 'v1' / 'meta.json').write_text('{"id": "v1"}')
    recommend.write_curator(run_dir, {'id': 'v1', 'priority': 1, 'reason': 'r', 'reason_tag': 'ask:slug'})
    assert json.loads((run_dir / 'v1' / 'curator.json').read_text())['reason_tag'] == 'ask:slug'


# --- hallucination guard -----------------------------------------------------------------------


@pytest.mark.parametrize(
    'text', ['Thank you.', 'you', 'THANKS FOR WATCHING!', ' Субтитры сделал DimaTorzok ', 'Продолжение следует...']
)
def test_audio_filler_transcripts_are_no_speech(out_root: Path, text: str):
    client = _audio_client(out_root, lambda p: (text, 'en'))
    resp = client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    assert resp.status_code == 202
    (ev,) = client.get('/api/feedback/events').json()
    assert ev['text'] == ''
    assert ev['error'] == 'no speech'


def test_audio_no_speech_does_not_schedule_research(out_root: Path):
    calls: list = []
    client, jobs = _jobs_client(out_root, calls, transcriber=lambda p: ('Thank you.', 'en'))
    client.post(
        '/api/feedback/audio',
        data={'kind': 'ask', 'device': 'pixel'},
        files={'audio': ('n.wav', b'RIFF', 'audio/wav')},
    )
    import time

    time.sleep(0.1)
    jobs.wait(3)
    assert calls == []


def test_speech_text_guards_short_and_no_speech_segments():
    from video_summarizer.webapp import speech_text

    assert speech_text([]) == ''
    assert speech_text([{'start': 0, 'end': 0.6, 'text': 'hi', 'no_speech_prob': 0.1}]) == ''  # < 1 s
    assert speech_text([{'start': 0, 'end': 2.0, 'text': ' hello ', 'no_speech_prob': 0.9}]) == ''
    segs = [
        {'start': 0, 'end': 2.0, 'text': ' hello', 'no_speech_prob': 0.9},
        {'start': 2, 'end': 4.0, 'text': 'world ', 'no_speech_prob': 0.1},
    ]
    assert speech_text(segs) == 'hello world'
    assert speech_text([{'start': 0, 'end': 3.0, 'text': 'plain'}]) == 'plain'


def test_whisper_transcriber_applies_guard(tmp_path: Path, monkeypatch):
    from video_summarizer import webapp

    def fake_transcribe(audio: Path, work: Path, **kw) -> Path:
        (work / 'transcript.json').write_text(json.dumps([{'start': 0, 'end': 0.5, 'text': 'Thank you.'}]))
        (work / f'{audio.stem}.json').write_text(
            json.dumps(
                {'language': 'en', 'segments': [{'start': 0, 'end': 0.5, 'text': ' Thank you.', 'no_speech_prob': 0.2}]}
            )
        )
        return work / 'transcript.txt'

    monkeypatch.setattr(webapp, 'transcribe', fake_transcribe)
    audio = tmp_path / 'clip.m4a'
    audio.write_bytes(b'x')
    assert webapp.whisper_transcriber()(audio) == ('', 'en')


def test_runs_expose_started_time(tmp_path, monkeypatch):
    from video_summarizer import nav

    run = tmp_path / 'agents' / '2026-08-21-fin2'
    run.mkdir(parents=True)
    tree = nav.build_nav(tmp_path, set(), lambda _id: None)
    assert tree['runs'][0]['started'].startswith('20')


def test_runs_within_a_day_sorted_by_start_time(tmp_path):
    import os

    from video_summarizer import nav

    agents = tmp_path / 'agents'
    for name, offset in (('2026-08-21-a', 0), ('2026-08-21-b', 200), ('2026-08-21-c', 100), ('2026-08-20-z', 0)):
        run = agents / name
        run.mkdir(parents=True)
        (run / 'x.txt').write_text('')
        os.utime(run / 'x.txt', (1_000_000 + offset, 1_000_000 + offset))
        os.utime(run, (1_000_000 + offset, 1_000_000 + offset))
    tree = nav.build_nav(tmp_path, set(), lambda _id: None)
    assert [r['name'] for r in tree['runs']] == ['2026-08-21-b', '2026-08-21-c', '2026-08-21-a', '2026-08-20-z']


def test_manifest_and_nav_carry_published_at_with_midnight_fallback(out_root: Path):
    full = _make_agent_item(out_root, 'r1', 'full-x', 'Full')
    (full / 'curator.json').write_text('{"upload_date": "20260819", "published_at": "2026-08-19T17:45:00+00:00"}')
    meta_only = _make_agent_item(out_root, 'r1', 'metats-y', 'Meta')
    (meta_only / 'meta.json').write_text(
        json.dumps(
            {
                'id': 'metats',
                'title': 'Meta',
                'url': 'u',
                'upload_date': '20260818',
                'published_at': '2026-08-18T06:00:00+00:00',
            }
        )
    )
    day_only = _make_agent_item(out_root, 'r1', 'day-z', 'Day')
    (day_only / 'curator.json').write_text('{"upload_date": "20260817"}')
    nothing = _make_agent_item(out_root, 'r1', 'none-w', 'None')
    client = TestClient(create_app(out_root))

    items = {i['id']: i for i in client.get('/api/manifest?device=pixel').json()}
    assert (items['full']['published'], items['full']['published_at']) == ('20260819', '2026-08-19T17:45:00+00:00')
    assert items['metats']['published_at'] == '2026-08-18T06:00:00+00:00'
    assert (items['day']['published'], items['day']['published_at']) == ('20260817', '2026-08-17T00:00:00+00:00')
    assert (items['none']['published'], items['none']['published_at']) == (None, None)
    nav = {i['id']: i for i in client.get('/api/nav').json()['runs'][0]['items']}
    assert nav['full-x']['published_at'] == '2026-08-19T17:45:00+00:00'
    assert nav['day-z']['published_at'] == '2026-08-17T00:00:00+00:00'
    assert nav['none-w']['published_at'] is None
    assert nothing.is_dir()


def test_index_shell_feeds_age_with_published_at_first(client: TestClient):
    page = client.get('/').text
    assert 'age(it.published_at, it.published)' in page


def test_nav_lists_research_notes_newest_first(tmp_path):
    from video_summarizer import nav

    research = tmp_path / 'kb' / 'research'
    research.mkdir(parents=True)
    (tmp_path / 'kb' / 'topics').mkdir()
    (tmp_path / 'kb' / 'profile.md').write_text('# me')
    old = research / '2026-08-19-old.md'
    old.write_text(
        '---\ndate: 2026-08-19\nkind: ask\nquestion: old one\ncandidates: 3\nagreed: 1\n'
        'agents: [claude, codex]\n---\nbody'
    )
    new = research / '2026-08-20-new.md'
    new.write_text('---\ndate: 2026-08-20\nkind: topic\nquestion: "new one"\ncandidates: 5\nagreed: 0\n---\nbody')
    import os

    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))
    kb = nav.build_nav(tmp_path, set(), lambda _id: None)['kb']
    assert kb['present']
    assert (kb['dirs'], kb['files']) == (['topics'], ['profile.md'])
    assert [n['title'] for n in kb['research']] == ['new one', 'old one']
    assert kb['research'][1] | {'mtime': 0} == {
        'name': '2026-08-19-old.md',
        'path': 'kb/research/2026-08-19-old.md',
        'title': 'old one',
        'kind': 'ask',
        'date': '2026-08-19',
        'candidates': 3,
        'agreed': 1,
        'agents': 'claude, codex',
        'mtime': 0,
    }


# --- user-marked ads / ask idempotency / fast lane --------------------------------------------
def test_manifest_merges_user_ad_marks_and_clamps_duration(out_root: Path):
    run_dir = _make_agent_item(out_root, '2026-08-20-d529', 'n32mhb2aUsE-slug')
    (run_dir / 'transcript.json').write_text(json.dumps([{'start': 0, 'end': 753.1, 'text': 'x'}]))
    (run_dir / 'curator.json').write_text(json.dumps({'duration': 727}))
    (run_dir / 'segments.json').write_text(
        json.dumps(
            {
                'segments': [
                    {'start_s': 707.106, 'end_s': 727.0, 'category': 'outro', 'source': 'sponsorblock', 'confidence': 1}
                ]
            }
        )
    )
    client = TestClient(create_app(out_root, on_events=lambda: None))
    mark = {
        'id': 'm1',
        'ts': '2026-08-21T10:00:00Z',
        'video': 'n32mhb2aUsE',
        'device': 'pixel',
        'type': 'ad_mark',
        'pos_s': 559,
    }
    assert client.post('/api/feedback/events', json=[mark]).status_code == 200
    bad = {**mark, 'id': 'm2', 'pos_s': 'x'}
    assert client.post('/api/feedback/events', json=[bad]).status_code == 422
    [item] = client.get('/api/manifest').json()
    assert item['duration'] == 727
    assert [(s['start_s'], s['end_s'], s['source'], s['category']) for s in item['segments']] == [
        (499.0, 559.0, 'user', 'sponsor'),
        (707.106, 727.0, 'sponsorblock', 'outro'),
    ]


def test_duplicate_ask_within_24h_is_closed_not_researched(out_root: Path):
    calls: list = []
    client, jobs = _jobs_client(out_root, calls)
    first = {
        'id': 'a1',
        'ts': '2026-08-21T10:00:00Z',
        'video': None,
        'device': 'p',
        'type': 'ask',
        'text': 'Rust io_uring',
    }
    assert client.post('/api/feedback/events', json=[first]).status_code == 200
    _wait_for(lambda: len(calls) >= 4)
    jobs.wait(3)
    n = len(calls)
    dup = {**first, 'id': 'a2', 'ts': '2026-08-21T11:00:00Z', 'text': '  rust   IO_URING '}
    assert client.post('/api/feedback/events', json=[dup]).status_code == 200
    import time

    time.sleep(0.1)
    jobs.wait(3)
    assert len(calls) == n  # no second fast lane / research
    from video_summarizer.feedback import load_events

    done = [e for e in load_events(out_root) if e['type'] == 'ask_done']
    assert [(e['ask'], e['note']) for e in done] == [('a2', 'duplicate-of:a1')]
    # the same text a day later is a fresh ask again
    later = {**first, 'id': 'a3', 'ts': '2026-08-22T11:00:01Z'}
    assert client.post('/api/feedback/events', json=[later]).status_code == 200
    _wait_for(lambda: len(calls) > n)
    jobs.wait(3)
    assert calls[n] == ('curate', {'fast': True, 'ask': 'Rust io_uring'})


def test_manifest_added_at_is_run_start_shared_by_run_and_equal_to_nav_started(out_root: Path):
    import os
    import time
    from datetime import UTC, datetime

    old = _make_agent_item(out_root, '2026-08-20-aaaa', 'o1')
    _make_agent_item(out_root, '2026-08-21-bbbb', 'n1')
    _make_agent_item(out_root, '2026-08-21-bbbb', 'n2')
    # the old run's dir and entries were created yesterday; a later rewrite of one file must not move it
    t_old = time.time() - 86400
    for p in [old.parent, old, *old.iterdir()]:
        os.utime(p, (t_old, t_old))
    client = TestClient(create_app(out_root))
    items = {i['id']: i for i in client.get('/api/manifest').json()}
    assert all('added_at' in i for i in items.values())
    assert items['n1']['added_at'] == items['n2']['added_at']  # one run, one queue time
    if getattr(os.stat(old.parent), 'st_birthtime', None) is None:  # utime cannot back-date a birthtime
        assert items['o1']['added_at'] < items['n1']['added_at']
    assert items['o1']['added_at'].endswith('Z')  # ISO-8601 UTC
    # agrees with the nav's run "started" (local ISO, no offset)
    by_name = {r['name']: r for r in client.get('/api/nav').json()['runs']}
    for run, vid in (('2026-08-20-aaaa', 'o1'), ('2026-08-21-bbbb', 'n1')):
        nav_ts = datetime.fromisoformat(by_name[run]['started']).timestamp()
        api_ts = datetime.strptime(items[vid]['added_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC).timestamp()
        assert api_ts == nav_ts
    # stable: a second app instance (restart) derives the same value from the files
    again = {i['id']: i for i in TestClient(create_app(out_root)).get('/api/manifest').json()}
    assert again['o1']['added_at'] == items['o1']['added_at']


def test_manifest_never_serves_curator_verdict_skip_items(out_root: Path):
    """An assess-step rejection (curator verdict=skip) is never served, unless the user disputed it."""
    _make_agent_item(out_root, 'r1', 'rej-x')
    _make_agent_item(out_root, 'r1', 'dis-y')
    _make_agent_item(out_root, 'r1', 'keep-z')
    for name in ('rej-x', 'dis-y'):
        (out_root / 'agents' / 'r1' / name / 'curator.json').write_text(
            json.dumps({'priority': 2, 'assessed': {'verdict': 'skip', 'priority': 9, 'reason': 'old news'}})
        )
    client = TestClient(create_app(out_root))
    assert [i['id'] for i in client.get('/api/manifest').json()] == ['keep']
    dispute = {
        'id': 'e1',
        'ts': '2026-08-20T10:00:00Z',
        'video': 'dis',
        'device': 'pixel',
        'type': 'dispute',
        'verdict': 'skip',
    }
    assert client.post('/api/feedback/events', json=[dispute]).status_code == 200
    assert [i['id'] for i in client.get('/api/manifest').json()] == ['dis', 'keep']


def test_manifest_drops_item_once_skip_event_is_pushed_and_state_is_retired(out_root: Path):
    from video_summarizer.feedback import effective_state

    _make_agent_item(out_root, 'r1', 'abc-x')
    client = TestClient(create_app(out_root))
    assert [i['id'] for i in client.get('/api/manifest').json()] == ['abc']
    skip = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'abc', 'device': 'pixel', 'type': 'skip'}
    assert client.post('/api/feedback/events', json=[skip]).status_code == 200
    assert client.get('/api/manifest').json() == []
    st = effective_state(client.get('/api/feedback/events').json())['abc']
    assert st.retired
    assert st.status == 'skip'
    assert st.exposure == 'skipped'


def test_delete_job_cancels_running_and_404s_otherwise(out_root: Path, monkeypatch):
    import threading

    from video_summarizer import jobs as jobs_mod
    from video_summarizer.jobs import Jobs

    monkeypatch.setattr(jobs_mod, 'command', lambda kind, opts, out_root: ['sleep', '60'])
    jobs = Jobs(out_root, runner=jobs_mod.subprocess_runner(out_root))
    app = create_app(out_root, on_events=lambda: None, jobs=jobs)
    client = TestClient(app)
    assert client.delete('/api/jobs/curate').status_code == 404
    assert client.delete('/api/jobs/nope').status_code == 404
    assert client.post('/api/jobs/curate').status_code == 202
    for _ in range(300):
        if client.get('/api/jobs').json()['curate']['state'] == 'running':
            break
        threading.Event().wait(0.01)
    resp = client.delete('/api/jobs/curate')
    assert resp.status_code == 200, resp.text
    assert resp.json()['kind'] == 'curate'
    jobs.wait(3)
    status = client.get('/api/jobs').json()['curate']
    assert (status['state'], status['error']) == ('failed', 'cancelled')
    assert client.delete('/api/jobs/curate').status_code == 404
