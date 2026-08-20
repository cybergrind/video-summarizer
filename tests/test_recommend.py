import json
from pathlib import Path

from video_summarizer import recommend
from video_summarizer.feedback import history_lines


def _pick(vid: str, priority: int, **extra: object) -> dict:
    return {
        'id': vid,
        'url': f'https://youtu.be/{vid}',
        'title': f'Title {vid}',
        'channel': 'Ch',
        'priority': priority,
        'reason': 'ranker reason',
        'summarize': True,
        **extra,
    }


def _item(run_dir: Path, vid: str, *, summary: bool = True) -> Path:
    d = run_dir / f'{vid}-slug'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'meta.json').write_text(json.dumps({'id': vid, 'title': f'Title {vid}', 'url': f'https://youtu.be/{vid}'}))
    (d / 'audio.mp3').write_bytes(b'x')
    if summary:
        (d / 'summary.html').write_text(
            '<!doctype html><html><details><summary>TLDR</summary><p>Deep dive on <b>topic</b>.</p></details></html>'
        )
    return d


def test_summarize_picks_downloads_all_then_summarizes_by_priority(tmp_path: Path, monkeypatch):
    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    calls: list[tuple[str, str]] = []

    def fake_download(url, root, **_):
        calls.append(('download', url))
        return _item(run_dir, url.rsplit('/', 1)[1], summary=False) / 'audio.mp3'

    def fake_process(url, root, **_):
        calls.append(('process', url))
        return _item(run_dir, url.rsplit('/', 1)[1]) / 'summary.html'

    monkeypatch.setattr(recommend, 'download_audio', fake_download)
    monkeypatch.setattr(recommend, 'process', fake_process)
    monkeypatch.setattr(recommend, 'assess_pick', lambda *a, **k: calls.append(('assess', a[1]['id'])))

    picks = [_pick('b', 2), _pick('a', 1), _pick('c', 3, summarize=False), _pick('d', None)]
    recommend.summarize_picks(run_dir, picks, 5, out_root=out_root, profile='p')

    assert calls == [
        ('download', 'https://youtu.be/b'),
        ('download', 'https://youtu.be/a'),
        ('download', 'https://youtu.be/d'),
        ('process', 'https://youtu.be/a'),
        ('assess', 'a'),
        ('process', 'https://youtu.be/b'),
        ('assess', 'b'),
        ('process', 'https://youtu.be/d'),
        ('assess', 'd'),
    ]
    # curator.json exists for audio-only items right after the download phase (d has no priority)
    curator = json.loads((run_dir / 'b-slug' / 'curator.json').read_text())
    assert curator['priority'] == 2
    assert curator['reason'] == 'ranker reason'
    assert curator['run'] == 'r1'


def test_summarize_picks_survives_download_failure(tmp_path: Path, monkeypatch):
    run_dir = tmp_path / 'out' / 'agents' / 'r1'
    run_dir.mkdir(parents=True)

    def boom(*_a, **_k):
        raise RuntimeError('no network')

    processed = []
    monkeypatch.setattr(recommend, 'download_audio', boom)
    monkeypatch.setattr(recommend, 'process', lambda url, root, **_: processed.append(url))
    monkeypatch.setattr(recommend, 'assess_pick', lambda *a, **k: None)

    recommend.summarize_picks(run_dir, [_pick('a', 1)], 1)
    assert processed == ['https://youtu.be/a']


def test_write_curator_keeps_assessed(tmp_path: Path):
    run_dir = tmp_path / 'r1'
    d = _item(run_dir, 'a', summary=False)
    (d / 'curator.json').write_text(json.dumps({'priority': 9, 'assessed': {'verdict': 'keep', 'priority': 9}}))

    recommend.write_curator(run_dir, _pick('a', 1))

    data = json.loads((d / 'curator.json').read_text())
    assert data['priority'] == 1
    assert data['assessed'] == {'verdict': 'keep', 'priority': 9}


def test_assess_pick_persists_and_caches(tmp_path: Path, monkeypatch):
    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    d = _item(run_dir, 'a')
    (out_root / 'feedback').mkdir()
    (out_root / 'feedback' / 'events.jsonl').write_text(
        json.dumps({'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'old', 'device': 'p', 'type': 'finished'}) + '\n'
    )
    prompts: list[str] = []

    def fake_claude(prompt, target, timeout=600):
        prompts.append(prompt)
        target.write_text('{"verdict": "demote", "priority": 7, "reason": "clickbait"}')
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)

    first = recommend.assess_pick(run_dir, _pick('a', 2), 'PROFILE', out_root)
    assert first['verdict'] == 'demote'
    assert first['priority'] == 7
    assert first['reason'] == 'clickbait'
    assert first['ts']
    curator = json.loads((d / 'curator.json').read_text())
    assert curator['assessed'] == first
    assert len(prompts) == 1
    assert 'PROFILE' in prompts[0]
    assert 'Deep dive on topic' in prompts[0]
    assert 'ranker reason' in prompts[0]
    assert '- old: finished' in prompts[0]

    second = recommend.assess_pick(run_dir, _pick('a', 2), 'PROFILE', out_root)
    assert second == first
    assert len(prompts) == 1  # cached, claude not called again


def test_assess_pick_failure_does_not_raise(tmp_path: Path, monkeypatch):
    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    d = _item(run_dir, 'a')
    (d / 'curator.json').write_text('{"priority": 2}')

    def bad(prompt, target, timeout=600):
        target.write_text('{"verdict": "maybe"}')
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', bad)
    assert recommend.assess_pick(run_dir, _pick('a', 2), '', out_root) is None
    assert 'assessed' not in json.loads((d / 'curator.json').read_text())

    def boom(prompt, target, timeout=600):
        raise RuntimeError('claude down')

    monkeypatch.setattr(recommend, '_claude_file', boom)
    assert recommend.assess_pick(run_dir, _pick('a', 2), '', out_root) is None
    # no summary yet -> nothing to assess
    _item(run_dir, 'b', summary=False)
    assert recommend.assess_pick(run_dir, _pick('b', 3), '', out_root) is None


def test_history_lines_groups_by_video_newest_first():
    def ev(i, ts, video, **rest):
        return {'id': i, 'ts': ts, 'video': video, 'device': 'p', **rest}

    events = [
        ev('1', '2026-08-20T10:00:00Z', 'v1', type='finished'),
        ev('2', '2026-08-20T11:00:00Z', 'v1', type='rating', value=8),
        ev('3', '2026-08-20T12:00:00Z', 'v2', type='skip'),
        ev('4', '2026-08-20T09:00:00Z', 'v3', type='progress', pos_s=3),
        ev('5', '2026-08-20T13:00:00Z', 'v1', type='note', text='more like this'),
    ]
    assert history_lines(events, {'v1': 'First'}) == [
        "- First: finished, rating 8/10, note: 'more like this'",
        '- v2: skip',
    ]
