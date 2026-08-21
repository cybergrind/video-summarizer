import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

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

    def fake_claude(prompt, target, timeout=600, **_):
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

    def bad(prompt, target, timeout=600, **_):
        target.write_text('{"verdict": "maybe"}')
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', bad)
    assert recommend.assess_pick(run_dir, _pick('a', 2), '', out_root) is None
    assert 'assessed' not in json.loads((d / 'curator.json').read_text())

    def boom(prompt, target, timeout=600, **_):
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


def test_extra_candidates_merges_feeds_and_research(tmp_path: Path, monkeypatch):
    from datetime import UTC, datetime

    from video_summarizer.sources import Candidate

    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    kb = out_root / 'kb'
    (kb / 'research').mkdir(parents=True)
    (kb / 'videos').mkdir()
    (kb / 'rules.md').write_text('- never channel: spam\n')
    (kb / 'research' / '2026-08-19-ask.json').write_text(
        json.dumps(
            {
                'date': '2026-08-19',
                'reason': 'ask:2026-08-19-x',
                'candidates': [
                    {
                        'id': 'res1',
                        'title': 'Research pick',
                        'why': 'HN loved it',
                        'evidence_urls': ['https://hn/1'],
                        'agents': ['claude', 'pi'],
                    },
                    {'id': 'seenX', 'title': 'already', 'why': '', 'evidence_urls': [], 'agents': ['pi']},
                ],
            }
        )
    )
    (kb / 'research' / '2026-01-01-old.json').write_text(
        json.dumps({'date': '2026-01-01', 'candidates': [{'id': 'old', 'agents': []}]})
    )
    today = datetime(2026, 8, 20, tzinfo=UTC)
    feeds = [
        Candidate('rss1', 'Fresh rss', channel='Good', source='rss:good', published='2026-08-19'),
        Candidate('rss1', 'Fresh rss', source='trusted:good'),
        Candidate('stale', 'Old rss', source='rss:good', published='2026-07-01'),
        Candidate('bc1', 'Back catalog, any age', source='backcatalog:good', evidence='same channel as [[videos/l]]'),
        Candidate('spam1', 'Blocked', channel='Spam', source='rss:spam', published='2026-08-19'),
        Candidate('seenX', 'Excluded', source='rss:good', published='2026-08-19'),
        Candidate('short', 'Short', source='rss:good', published='2026-08-19'),
    ]
    used: list[list[object]] = []

    def fake_collect(srcs, ctx):
        used.append(srcs)
        return feeds

    monkeypatch.setattr(recommend.sources, 'collect', fake_collect)
    probed = []

    def fake_probe(ids):
        probed.extend(ids)
        return {
            'rss1': {'upload_date': '20260819', 'duration': 900, 'view_count': 10, 'channel': 'Good'},
            'short': {'upload_date': '20260819', 'duration': 30},
            'res1': {'upload_date': '20240101', 'duration': 3600, 'channel': 'Conf'},
        }

    monkeypatch.setattr(recommend, 'probe', fake_probe)

    profile = '## Interest areas\n- Rust (weight 5): x\n- Go (weight 2): y\n'
    rows = recommend.extra_candidates(run_dir, out_root, {'seenX'}, 7, today, profile, search_areas=1)
    by_id = {r['id']: r for r in rows}
    assert set(by_id) == {'rss1', 'bc1', 'res1'}
    search = [s for s in used[0] if isinstance(s, recommend.sources.ProfileSearch)]
    assert [s.areas for s in search] == [['Rust']]  # the profile's heaviest areas drive a this-week search
    assert set(probed) == {'rss1', 'bc1', 'spam1', 'seenX', 'short', 'res1'} - {'spam1', 'seenX'}
    assert by_id['rss1']['sources'] == ['rss:good', 'trusted:good']
    assert by_id['rss1']['upload_date'] == '20260819'
    assert by_id['res1']['sources'] == ['research:claude', 'research:pi']
    assert by_id['res1']['reason_tag'] == 'ask:2026-08-19-x'
    assert by_id['res1']['evidence'] == 'HN loved it (https://hn/1) [[research/2026-08-19-ask]]'
    assert by_id['res1']['channel'] == 'Conf'
    assert rows[0]['id'] in ('rss1', 'res1')  # most sources first
    assert 'evidence=HN loved it' in recommend._fmt_row(by_id['res1'])
    assert 'evidence=' not in recommend._fmt_row({**by_id['rss1'], 'evidence': None})
    # cached on disk: a second call does not touch the network
    monkeypatch.setattr(recommend, 'probe', lambda ids: (_ for _ in ()).throw(AssertionError('probe called')))
    assert recommend.extra_candidates(run_dir, out_root, set(), 7, today) == rows


# --- W3-rank: topics, tags, batching, stage 1, picker, assess ---------------------------------


def test_topic_slug_normalizes_and_reuses_known():
    known = ['rust-async', 'ai-skepticism']
    assert recommend.topic_slug('[[topics/Rust Async]]', known) == 'rust-async'
    assert recommend.topic_slug('topics/rust-async', known) == 'rust-async'
    assert recommend.topic_slug('AI  Skepticism!', known) == 'ai-skepticism'
    assert recommend.topic_slug('Path of Exile builds', known) == 'path-of-exile-builds'
    assert recommend.topic_slug('a b c d e f g h', known) == 'a-b-c-d-e'  # at most 5 words
    assert recommend.topic_slug('', known) is None
    assert recommend.topic_slug(None, known) is None
    assert recommend.topic_slug(' -- ', known) is None


def test_normalize_pick_validates_tags_links_and_topic():
    raw = {
        'id': 'v1',
        'priority': '3',
        'reason': 'fits',
        'topic': 'Rust async',
        'reason_tags': ['matches-profile', 'bogus', 'explore', 'matches-profile'],
        'links': ['[[videos/abc]]', 'topics/rust-async', 42],
    }
    pick = recommend.normalize_pick(raw, ['rust-async'])
    assert pick == {
        'id': 'v1',
        'priority': 3,
        'reason': 'fits',
        'topic': 'rust-async',
        'reason_tags': ['matches-profile', 'explore'],
        'links': ['videos/abc', 'topics/rust-async'],
        'explore': True,
    }
    assert recommend.normalize_pick({'priority': 1}, []) is None
    assert recommend.normalize_pick({'id': 'x', 'priority': 'n/a'}, []) is None
    minimal = recommend.normalize_pick({'id': 'x', 'priority': 2}, [])
    assert minimal == {
        'id': 'x',
        'priority': 2,
        'reason': '',
        'topic': None,
        'reason_tags': [],
        'links': [],
        'explore': False,
    }


def _cand(vid: str, **extra: object) -> dict:
    return {
        'id': vid,
        'title': f'Title {vid}',
        'channel': 'Ch',
        'duration': 900,
        'upload_date': '20260819',
        'view_count': 100,
        'url': f'https://youtu.be/{vid}',
        'sources': ['ytrec'],
        **extra,
    }


def test_rank_batches_and_merges_by_priority(tmp_path: Path, monkeypatch):
    run_dir = tmp_path / 'out' / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    cands = [_cand(f'v{i:02d}') for i in range(7)]
    prompts: list[str] = []

    def fake_claude(prompt, target, timeout=600, agent_cmd=None):
        prompts.append(prompt)
        ids = [line.split('id=')[1].split(' ')[0] for line in prompt.splitlines() if line.startswith('- id=')]
        rows = [
            {'id': vid, 'priority': i + 1, 'reason': f'r{vid}', 'topic': 'T', 'reason_tags': ['matches-profile']}
            for i, vid in enumerate(reversed(ids))
        ]
        rows.append({'id': 'ghost', 'priority': 99, 'reason': 'invented'})
        target.write_text(json.dumps(rows))
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)
    picks = recommend.rank(run_dir, 'CTX', cands, 'BY', batch_size=3)

    assert len(prompts) == 3  # 7 candidates -> strided batches [v00,v03,v06] [v01,v04] [v02,v05]
    assert 'CTX' in prompts[0]
    assert all(p['id'] != 'ghost' for p in picks)
    assert [p['priority'] for p in picks] == list(range(1, 8))
    # merged by per-batch priority, batch order breaks ties
    assert [p['id'] for p in picks] == ['v06', 'v04', 'v05', 'v03', 'v01', 'v02', 'v00']
    assert picks[0]['title'] == 'Title v06'
    assert picks[0]['topic'] == 't'
    assert (run_dir / 'picks.json').is_file()
    assert sorted(p.name for p in run_dir.glob('rank_*.json')) == ['rank_0.json', 'rank_1.json', 'rank_2.json']
    # cached: a second call does not rank again
    monkeypatch.setattr(recommend, '_claude_file', lambda *a, **k: (_ for _ in ()).throw(AssertionError('called')))
    assert recommend.rank(run_dir, 'CTX', cands, 'BY', batch_size=3) == picks


def test_rank_prompt_carries_source_evidence_and_known_topics(tmp_path: Path, monkeypatch):
    run_dir = tmp_path / 'out' / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    seen: list[str] = []

    def fake_claude(prompt, target, timeout=600, agent_cmd=None):
        seen.append(prompt)
        target.write_text('[{"id": "a", "priority": 1, "reason": "x", "topic": "rust-async"}]')
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)
    cands = [_cand('a', sources=['research:claude', 'rss:good'], evidence='HN loved it [[research/2026-08-19-x]]')]
    recommend.rank(run_dir, 'CTX', cands, 'BY', known_topics=['rust-async', 'ai-skepticism'])
    assert 'src=research:claude,rss:good' in seen[0]
    assert 'evidence=HN loved it [[research/2026-08-19-x]]' in seen[0]
    assert 'rust-async, ai-skepticism' in seen[0]
    assert 'matches-profile' in seen[0]
    assert 'likely-clickbait' in seen[0]


def test_stage1_drops_exposed_rule_blocked_and_too_long(tmp_path: Path):
    out_root = tmp_path / 'out'
    kb = out_root / 'kb'
    (kb / 'videos').mkdir(parents=True)
    (kb / 'rules.md').write_text('- never channel: spam\n- never topic: crypto\n')
    (kb / 'videos' / 'seen1.md').write_text('---\nid: seen1\nexposure: finished\n---\n')
    (out_root / 'feedback').mkdir()
    (out_root / 'feedback' / 'events.jsonl').write_text(
        json.dumps({'id': 'e', 'ts': '2026-08-20T10:00:00Z', 'video': 'ev1', 'device': 'p', 'type': 'skip'}) + '\n'
    )
    rows = [
        _cand('ok', trend='x'),
        _cand('seen1'),
        _cand('ev1'),
        _cand('hist'),
        _cand('spam', channel='Spam'),
        _cand('crypto1', title='Crypto prices will moon'),
        _cand('long', duration=5 * 3600),
        _cand('unknown-dur', duration=None),
        _cand('short', duration=60),
    ]
    kept = recommend.stage1(rows, out_root, {'hist'}, max_s=4 * 3600)
    assert [r['id'] for r in kept] == ['ok', 'unknown-dur']
    assert kept[0]['trend'] == 'x'  # extra keys survive


def _ranked(vid: str, prio: int, dur: int | None, *tags: str) -> dict:
    explore = bool({'explore', 'off-profile'} & set(tags))
    return {**_cand(vid, duration=dur), 'priority': prio, 'reason_tags': list(tags), 'explore': explore}


def test_pick_fills_hours_budget_short_items_win_near_limit():
    ranked = [
        _ranked('a', 1, 3600),
        _ranked('b', 2, 3000),
        _ranked('c', 3, 3000),  # does not fit after a+b in a 2h budget
        _ranked('d', 4, 300),  # short ones slip in
        _ranked('e', 5, 300),
    ]
    picks = recommend.pick(ranked, hours=2.0, explore=0.0, max_per_channel=None)
    assert [(p['id'], p['summarize']) for p in picks] == [
        ('a', True),
        ('b', True),
        ('c', False),
        ('d', True),
        ('e', True),
    ]


def test_pick_unknown_duration_counts_as_20_minutes():
    ranked = [_ranked('a', 1, None), _ranked('b', 2, None), _ranked('c', 3, None), _ranked('d', 4, 60)]
    picks = recommend.pick(ranked, hours=0.5, explore=0.0, max_per_channel=None)
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'd']


def test_pick_reserves_explore_share():
    ranked = [
        _ranked('m1', 1, 3600),
        _ranked('m2', 2, 3600),
        _ranked('m3', 3, 3600),
        _ranked('x1', 4, 1200, 'explore'),
        _ranked('x2', 5, 1200, 'off-profile'),
        _ranked('m4', 6, 600),
    ]
    # 3h budget, 20% explore = 36 min reserved. Main share 2h24: m1, m2, m4 (m3 does not fit);
    # explore gets 36 min + 14 min left over: x1, x2.
    picks = recommend.pick(ranked, hours=3.0, explore=0.2, max_per_channel=None)
    chosen = [p['id'] for p in picks if p['summarize']]
    assert chosen == ['m1', 'm2', 'x1', 'x2', 'm4']
    assert [p['explore'] for p in picks] == [False, False, False, True, True, False]
    # without explore candidates the reserve goes back to the main list (m3 still too long for the 50 min left)
    picks = recommend.pick([r for r in ranked if not r['explore']], hours=3.0, explore=0.2, max_per_channel=None)
    assert [p['id'] for p in picks if p['summarize']] == ['m1', 'm2', 'm4']
    # a 3h20 budget lets m3 in through the returned reserve
    picks = recommend.pick([r for r in ranked if not r['explore']], hours=3.5, explore=0.2, max_per_channel=None)
    assert [p['id'] for p in picks if p['summarize']] == ['m1', 'm2', 'm3', 'm4']


def test_write_curator_and_picks_carry_tags(tmp_path: Path):
    run_dir = tmp_path / 'r1'
    d = _item(run_dir, 'a', summary=False)
    pick = _pick('a', 1, topic='rust-async', reason_tags=['matches-profile'], explore=False, links=['videos/zz'])
    recommend.write_curator(run_dir, pick)
    data = json.loads((d / 'curator.json').read_text())
    assert data['topic'] == 'rust-async'
    assert data['reason_tags'] == ['matches-profile']
    assert data['explore'] is False
    assert data['links'] == ['videos/zz']


def test_assess_pick_uses_vault_context_overlaps_and_tags(tmp_path: Path, monkeypatch):
    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    d = _item(run_dir, 'a')
    # an older video on the same topic with claims -> overlap candidates
    old = _item(out_root / 'agents' / 'r0', 'old')
    (old / 'curator.json').write_text(json.dumps({'topic': 'rust-async', 'channel': 'Ch'}))
    (old / 'claims.json').write_text(json.dumps({'claims': [{'text': 'Tokio trades latency', 'kind': 'evergreen'}]}))
    kb = out_root / 'kb'
    (kb / 'topics').mkdir(parents=True)
    (kb / 'rules.md').write_text('- never recommend crypto\n')
    (kb / 'profile.md').write_text('# Profile\n\n## Want more\n- [[topics/rust-async]]\n')
    (kb / 'topics' / 'rust-async.md').write_text('---\nslug: rust-async\n---\n# rust-async\n')
    prompts: list[str] = []

    def fake_claude(prompt, target, timeout=600, agent_cmd=None):
        prompts.append(prompt)
        target.write_text(
            json.dumps(
                {
                    'verdict': 'demote',
                    'priority': 7,
                    'reason': 'thin',
                    'reason_tags': ['likely-clickbait', 'nonsense'],
                    'overlaps': ['[[videos/old]]', 'videos/nope'],
                }
            )
        )
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)
    pick = _pick('a', 2, topic='rust-async', reason_tags=['matches-profile'], sources=['rss:ch'], evidence='ev')
    res = recommend.assess_pick(run_dir, pick, 'PROFILE', out_root)
    assert res['verdict'] == 'demote'
    assert res['reason_tags'] == ['likely-clickbait']
    assert res['overlaps'] == ['videos/old']
    p = prompts[0]
    assert '- never recommend crypto' in p
    assert 'rust-async' in p
    assert 'Tokio trades latency' in p
    assert '[[videos/old]]' in p
    assert 'matches-profile' in p
    assert 'rss:ch' in p
    assert 'evidence: ev' in p
    curator = json.loads((d / 'curator.json').read_text())
    assert curator['assessed']['overlaps'] == ['videos/old']


def _events(out_root: Path, events: list[dict]) -> None:
    (out_root / 'feedback').mkdir(parents=True, exist_ok=True)
    (out_root / 'feedback' / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))


def test_assess_honours_disputed_skip(tmp_path: Path, monkeypatch):
    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    _item(run_dir, 'new')
    _item(out_root / 'agents' / 'r0', 'old')
    # earlier: video `x` was skipped as second-hand of [[videos/old]]; the user disputed that skip
    x = _item(out_root / 'agents' / 'r0', 'x')
    (x / 'curator.json').write_text(
        json.dumps({'priority': 3, 'assessed': {'verdict': 'skip', 'priority': 3, 'overlaps': ['videos/old']}})
    )
    _events(
        out_root,
        [{'id': 'd1', 'ts': '2026-08-20T10:00:00Z', 'video': 'x', 'device': 'p', 'type': 'dispute', 'verdict': 'skip'}],
    )
    assert recommend.disputed_overlaps(out_root) == {'videos/old', 'videos/x'}

    prompts: list[str] = []

    def fake_claude(prompt, target, timeout=600, agent_cmd=None):
        prompts.append(prompt)
        target.write_text(
            json.dumps({'verdict': 'skip', 'priority': 9, 'reason': 'same story', 'overlaps': ['videos/old']})
        )
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)
    res = recommend.assess_pick(run_dir, _pick('new', 4), '', out_root)
    assert res['verdict'] == 'keep'
    assert res['priority'] == 4
    assert 'disputed' in res['reason']
    assert 'videos/old' in prompts[0]  # the prompt names the disputed overlap


def test_write_digest_shows_tags_topic_explore_and_proposed_rules(tmp_path: Path):
    from datetime import UTC, datetime

    out_root = tmp_path / 'out'
    run_dir = out_root / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    picks = [
        {
            **_cand('a'),
            'priority': 1,
            'reason': 'why a',
            'topic': 'rust-async',
            'reason_tags': ['matches-profile'],
            'explore': False,
            'summarize': True,
        },
        {
            **_cand('b'),
            'priority': 2,
            'reason': 'why b',
            'topic': None,
            'reason_tags': ['explore'],
            'explore': True,
            'summarize': False,
        },
    ]
    rules = ['- never channel: spam  # clickbait x3']
    out = recommend.write_digest(
        run_dir, datetime(2026, 8, 20, tzinfo=UTC), 'prof', [], picks, 'BY', proposed_rules=rules
    )
    page = out.read_text()
    assert 'rust-async' in page
    assert 'matches-profile' in page
    assert 'explore' in page
    assert 'Proposed rules' in page
    assert 'never channel: spam' in page


def test_stage1_keeps_disputed_video_over_history_library_and_vault(tmp_path: Path):
    out_root = tmp_path / 'out'
    kb = out_root / 'kb'
    (kb / 'videos').mkdir(parents=True)
    (kb / 'videos' / 'disp.md').write_text('---\nid: disp\nexposure: skipped\n---\n')  # stale vault note
    (out_root / 'disp-local').mkdir()
    (out_root / 'disp-local' / 'meta.json').write_text(json.dumps({'id': 'disp'}))
    (out_root / 'feedback').mkdir()
    (out_root / 'feedback' / 'events.jsonl').write_text(
        json.dumps({'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'disp', 'device': 'p', 'type': 'skip'})
        + '\n'
        + json.dumps(
            {
                'id': 'e2',
                'ts': '2026-08-20T11:00:00Z',
                'video': 'disp',
                'device': 'p',
                'type': 'dispute',
                'verdict': 'skip',
            }
        )
        + '\n'
        + json.dumps(
            {
                'id': 'e3',
                'ts': '2026-08-20T09:00:00Z',
                'video': 'redo',
                'device': 'p',
                'type': 'dispute',
                'verdict': 'skip',
            }
        )
        + '\n'
        + json.dumps({'id': 'e4', 'ts': '2026-08-20T10:00:00Z', 'video': 'redo', 'device': 'p', 'type': 'skip'})
        + '\n'
    )
    kept = recommend.stage1([_cand('disp'), _cand('redo'), _cand('ok')], out_root, {'disp', 'redo'})
    assert [r['id'] for r in kept] == ['disp', 'ok']


# --- diversity: channel cap + round-robin over topic/source buckets ---


def test_pick_caps_items_per_channel():
    ranked = [
        _ranked('a', 1, 600),
        _ranked('b', 2, 600),
        _ranked('c', 3, 600),
        _ranked('d', 4, 600),
        {**_ranked('e', 5, 600), 'channel': 'Other'},
        {**_ranked('f', 6, 600), 'channel': None},  # unknown channel is never capped
    ]
    picks = recommend.pick(ranked, hours=3.0, explore=0.0)  # default max_per_channel=2
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'b', 'e', 'f']
    picks = recommend.pick(ranked, hours=3.0, explore=0.0, max_per_channel=3)
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'b', 'c', 'e', 'f']


def test_pick_spreads_across_sources_and_topics_when_budget_allows():
    ranked = [
        {**_ranked('a', 1, 3600), 'channel': 'c1', 'topic': 'rust', 'sources': ['ytrec']},
        {**_ranked('b', 2, 3600), 'channel': 'c2', 'topic': 'rust', 'sources': ['ytrec']},
        {**_ranked('c', 3, 3600), 'channel': 'c3', 'topic': 'rust', 'sources': ['ytrec']},
        {**_ranked('d', 4, 3600), 'channel': 'c4', 'topic': 'db', 'sources': ['rss:x']},
        {**_ranked('e', 5, 3600), 'channel': 'c5', 'topic': 'os', 'sources': ['research:claude']},
        {**_ranked('f', 6, 3600), 'channel': 'c6', 'topic': 'rust', 'sources': ['rss:x']},
    ]
    picks = recommend.pick(ranked, hours=3.0, explore=0.0)
    # a first (best priority), then the least-represented buckets: d (db/rss), e (os/research)
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'd', 'e']
    assert [p['id'] for p in picks] == ['a', 'b', 'c', 'd', 'e', 'f']  # output order stays by priority
    assert recommend.diversity(picks) == {'channels': 3, 'topics': 3, 'sources': 3}
    # a bigger budget keeps alternating: the 4th is the best of the now least-represented bucket
    picks = recommend.pick(ranked, hours=4.0, explore=0.0)
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'b', 'd', 'e']


def test_pick_falls_back_to_priority_when_only_one_bucket_remains():
    ranked = [
        {**_ranked(v, i + 1, 1800), 'channel': f'c{i}', 'topic': 'rust', 'sources': ['ytrec']}
        for i, v in enumerate('abcdef')
    ]
    picks = recommend.pick(ranked, hours=2.0, explore=0.0)
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'b', 'c', 'd']
    # the budget still rules: an item that does not fit is skipped, a shorter later one may fit
    ranked[3]['duration'] = 1500  # same duration bin as the others, so no bucket preference kicks in
    ranked[4]['duration'] = 1200
    picks = recommend.pick(ranked, hours=1.4, explore=0.0)  # 84 min: a, b (60), then only e (20) fits
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'b', 'e']


def test_pick_diversity_respects_explore_slot():
    ranked = [
        {**_ranked('m1', 1, 3600), 'channel': 'c1', 'sources': ['ytrec']},
        {**_ranked('m2', 2, 3600), 'channel': 'c2', 'sources': ['ytsubs']},
        {**_ranked('m3', 3, 3600), 'channel': 'c3', 'sources': ['rss:x']},
        {**_ranked('x1', 4, 1200, 'explore'), 'channel': 'c4', 'sources': ['trend-BY:y']},
    ]
    picks = recommend.pick(ranked, hours=3.0, explore=0.2)
    assert [p['id'] for p in picks if p['summarize']] == ['m1', 'm2', 'x1']


def test_write_digest_has_diversity_line(tmp_path: Path):
    from datetime import UTC, datetime

    run_dir = tmp_path / 'out' / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    picks = [
        {**_cand('a'), 'priority': 1, 'reason': 'r', 'topic': 'rust', 'channel': 'c1', 'summarize': True},
        {
            **_cand('b'),
            'priority': 2,
            'reason': 'r',
            'topic': 'db',
            'channel': 'c2',
            'sources': ['rss:x'],
            'summarize': True,
        },
        {**_cand('c'), 'priority': 3, 'reason': 'r', 'topic': 'os', 'channel': 'c3', 'summarize': False},
    ]
    page = recommend.write_digest(run_dir, datetime(2026, 8, 20, tzinfo=UTC), 'prof', [], picks, 'BY').read_text()
    assert 'Diversity' in page
    assert '2 channels, 2 topics, 2 sources' in page


def test_cli_has_max_per_channel_flag():
    import argparse

    parser = recommend.build_parser()
    assert isinstance(parser, argparse.ArgumentParser)
    assert parser.parse_args([]).max_per_channel == 2
    assert parser.parse_args(['--max-per-channel', '0']).max_per_channel == 0


def test_variety_reports_shares_durations_and_source_families():
    picks = [
        {**_ranked('a', 1, 600), 'channel': 'c1', 'topic': 'rust', 'sources': ['ytrec', 'rss:x'], 'summarize': True},
        {**_ranked('b', 2, 1500), 'channel': 'c1', 'topic': 'rust', 'sources': ['ytrec'], 'summarize': True},
        {**_ranked('c', 3, 3000), 'channel': 'c2', 'topic': 'db', 'sources': ['research:claude'], 'summarize': True},
        {**_ranked('d', 4, 4000), 'channel': 'c3', 'topic': 'os', 'sources': ['trend-BY:y'], 'summarize': False},
        {**_ranked('e', 5, None), 'channel': None, 'topic': None, 'sources': ['ytsubs'], 'summarize': True},
    ]
    v = recommend.variety(picks)
    assert v['picks'] == 4
    assert v['minutes'] == 10 + 25 + 50 + 20  # unknown duration counts as 20 min
    assert (v['channels'], v['topics'], v['sources']) == (2, 2, 4)
    assert v['max_channel_share'] == pytest.approx(0.5)
    assert v['max_topic_share'] == pytest.approx(0.5)
    assert v['max_source_share'] == pytest.approx(0.5)
    assert v['durations'] == {'<15': 1, '15-30': 2, '30-60': 1, '60+': 0}
    assert v['by_source'] == {'ytrec': 2, 'rss': 1, 'research': 1, 'ytsubs': 1}
    assert recommend.variety([])['max_channel_share'] == pytest.approx(0.0)


def test_pick_mixes_durations_when_priorities_are_close():
    ranked = [
        {**_ranked('l1', 1, 4200), 'channel': 'c1'},
        {**_ranked('l2', 2, 4200), 'channel': 'c2'},
        {**_ranked('l3', 3, 4200), 'channel': 'c3'},
        {**_ranked('s1', 4, 600), 'channel': 'c4'},
        {**_ranked('s2', 5, 600), 'channel': 'c5'},
        {**_ranked('l4', 6, 4200), 'channel': 'c6'},
    ]
    picks = recommend.pick(ranked, hours=3.5, explore=0.0, long_share=1.0)
    # l1 first; then the unrepresented <15 bin beats a second hour-long item of the same topic/source
    assert [p['id'] for p in picks if p['summarize']] == ['l1', 'l2', 's1', 's2']
    assert recommend.variety(picks)['durations'] == {'<15': 2, '15-30': 0, '30-60': 0, '60+': 2}


def test_defaults_hours_and_feed_depth():
    args = recommend.build_parser().parse_args([])
    assert (args.hours, args.max_per_channel, args.rec, args.subs, args.search_areas) == (5.0, 2, 100, 60, 6)


def test_rank_prompt_asks_for_depth_and_variety():
    text = (recommend.PROMPTS / 'rank.md').read_text()
    assert 'Rank, do not filter' in text
    assert 'two thirds' in text
    assert 'more than\ntwo of your top ten' in text or 'two of your top ten' in text
    assert 'search:<profile-area>' in text


def test_rank_skips_a_batch_whose_call_keeps_failing(tmp_path: Path, monkeypatch):
    import subprocess

    run_dir = tmp_path / 'r'
    run_dir.mkdir()
    cands = [_cand(v) for v in 'abcd']
    calls: list[str] = []

    def fake_claude(prompt: str, target: Path, timeout: int = 600, agent_cmd: str | None = None) -> str:
        calls.append(target.name)
        if target.name == 'rank_1.json':
            raise subprocess.TimeoutExpired('claude', timeout)
        ids = [line.split('id=')[1].split(' ')[0] for line in prompt.splitlines() if line.startswith('- id=')]
        target.write_text(json.dumps([{'priority': n, 'id': i, 'topic': 'x'} for n, i in enumerate(ids, 1)]))
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)
    ranked = recommend.rank(run_dir, 'ctx', cands, 'BY', batch_size=2, workers=2)
    assert [r['id'] for r in ranked] == ['a', 'c']  # batch 1 (b, d) skipped, the rest ranked
    assert calls.count('rank_1.json') == 2  # one retry
    assert not (run_dir / 'rank_1.json').exists()  # a resumed run asks again


def test_pick_caps_the_share_of_hour_plus_items():
    ranked = [
        {**_ranked('big', 1, 135 * 60), 'channel': 'c1'},
        {**_ranked('l1', 2, 70 * 60), 'channel': 'c2'},
        {**_ranked('m1', 3, 30 * 60), 'channel': 'c3'},
        {**_ranked('m2', 4, 30 * 60), 'channel': 'c4'},
        {**_ranked('m3', 5, 30 * 60), 'channel': 'c5'},
        {**_ranked('m4', 6, 30 * 60), 'channel': 'c6'},
        {**_ranked('m5', 7, 30 * 60), 'channel': 'c7'},
    ]
    # 5 h budget, 40 % (120 min) for 60+ items: the 135-min talk never fits that share, the 70-min one does
    picks = recommend.pick(ranked, hours=5.0, explore=0.0)
    assert [p['id'] for p in picks if p['summarize']] == ['l1', 'm1', 'm2', 'm3', 'm4', 'm5']
    # long_share=1 lifts the cap: the 135-min talk leads, the bucket rule then alternates bins (l1 joins)
    picks = recommend.pick(ranked, hours=5.0, explore=0.0, long_share=1.0)
    assert [p['id'] for p in picks if p['summarize']] == ['big', 'l1', 'm1', 'm2', 'm3']


def test_probe_uses_small_chunks_of_urls_and_ignores_errors(monkeypatch):
    calls: list[list[str]] = []

    def fake_yt(args, **kw):
        calls.append(args)
        urls = [a for a in args if a.startswith('https://')]
        return [
            f'{u.rsplit("=", 1)[1]}\t20260819\t10\t600\tCh\tT\tNA\tNA' for u in urls[:-1]
        ]  # last id of each call fails

    monkeypatch.setattr(recommend, '_yt', fake_yt)
    ids = [f'-id{i:02d}' for i in range(45)]
    meta = recommend.probe(ids, workers=2, chunk=20)
    assert sorted(len([a for a in c if a.startswith('https://')]) for c in calls) == [5, 20, 20]
    assert all('--ignore-errors' in c and not any(a.startswith('-id') for a in c) for c in calls)
    assert len(meta) == 42
    assert meta['-id00']['duration'] == 600


def test_seed_topics_merges_vault_notes_and_profile_areas(tmp_path: Path):
    (tmp_path / 'kb' / 'topics').mkdir(parents=True)
    (tmp_path / 'kb' / 'topics' / 'ai-bubble.md').write_text('# t')
    profile = (
        '## Interest areas\n- AI bubble & AI industry criticism (weight 5): x\n- GregTech: New Horizons (weight 4): y\n'
        '- Russian-language politics and war coverage (weight 3): z\n- Software engineering craft (weight 3): w\n'
        '- AI as a working developer (weight 2): v\n'
    )
    # seeds are the short head of each area (at most 3 words), not the whole area name
    assert recommend.seed_topics(tmp_path, profile) == [
        'ai-bubble',
        'gregtech',
        'russian-language-politics',
        'software-engineering-craft',
        'ai-working-developer',
    ]
    assert recommend.seed_topics(tmp_path, '') == ['ai-bubble']


def test_probe_captures_timestamp_as_published_at(monkeypatch):
    def fake_yt(args, **kw):
        assert '%(timestamp)s' in args[args.index('--print') + 1]
        return ['v1\t20260819\t10\t600\tCh\tT\t1787133600\t1787126400', 'v2\t20260819\t10\t600\tCh\tT\tNA\tNA']

    monkeypatch.setattr(recommend, '_yt', fake_yt)
    meta = recommend.probe(['v1', 'v2'], workers=1)
    assert meta['v1']['published_at'] == '2026-08-19T10:00:00+00:00'  # timestamp wins over release_timestamp
    assert meta['v2']['published_at'] is None
    assert meta['v2']['upload_date'] == '20260819'


def test_probe_release_timestamp_fills_in_when_timestamp_is_na(monkeypatch):
    monkeypatch.setattr(recommend, '_yt', lambda args, **kw: ['v1\t20260819\t10\t600\tCh\tT\tNA\t1787126400'])
    assert recommend.probe(['v1'], workers=1)['v1']['published_at'] == '2026-08-19T08:00:00+00:00'


def test_fmt_row_states_age_from_published_at():
    from datetime import UTC, datetime

    now = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
    row = _cand('a', published_at='2026-08-20T06:30:00+00:00')
    assert '| 5h ago |' in recommend._fmt_row(row, now)
    assert '| 2026-08-20T06:30:00+00:00 |' in recommend._fmt_row(row, now)
    assert '| 1d ago |' in recommend._fmt_row(_cand('b'), now)  # upload_date 20260819 -> midnight UTC
    assert '| ? |' in recommend._fmt_row(_cand('c', upload_date=None), now)


def test_curator_keys_persist_published_at(tmp_path: Path):
    run_dir = tmp_path / 'r1'
    d = _item(run_dir, 'a', summary=False)
    recommend.write_curator(run_dir, _pick('a', 1, published_at='2026-08-19T10:00:00+00:00'))
    assert json.loads((d / 'curator.json').read_text())['published_at'] == '2026-08-19T10:00:00+00:00'


def _aged(vid: str, prio: int, hours_old: float, now) -> dict:
    from datetime import timedelta

    return _ranked(vid, prio, 1800) | {'published_at': (now - timedelta(hours=hours_old)).isoformat()}


def test_pick_fresh_share_floors_recent_items():
    from datetime import UTC, datetime

    now = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
    # four stale items outrank the fresh ones; a 2 h budget fits four 30-min items
    ranked = [_aged(f's{i}', i, 200, now) for i in range(1, 5)] + [_aged(f'f{i}', 10 + i, 5, now) for i in range(1, 4)]
    picks = recommend.pick(ranked, hours=2.0, explore=0.0, max_per_channel=None, now=now)
    chosen = [p['id'] for p in picks if p['summarize']]
    assert sum(c.startswith('f') for c in chosen) == 2  # 0.5 of 4 slots
    assert chosen[:2] == ['s1', 's2']  # output order stays priority order
    assert 'f1' in chosen
    assert 'f2' in chosen
    off = recommend.pick(ranked, hours=2.0, explore=0.0, max_per_channel=None, now=now, fresh_share=0.0)
    assert [p['id'] for p in off if p['summarize']] == ['s1', 's2', 's3', 's4']


def test_pick_fresh_share_needs_enough_fresh_candidates():
    from datetime import UTC, datetime

    now = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
    ranked = [_aged(f's{i}', i, 200, now) for i in range(1, 5)] + [_aged('f1', 9, 40, now)]
    chosen = [
        p['id'] for p in recommend.pick(ranked, hours=2.0, explore=0.0, max_per_channel=None, now=now) if p['summarize']
    ]
    assert chosen == ['s1', 's2', 's3', 'f1']  # only one fresh item exists: it is taken, the rest by priority


def test_pick_breaks_priority_ties_by_newest():
    from datetime import UTC, datetime

    now = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
    ranked = [_aged('old', 1, 300, now), _aged('new', 1, 100, now), _aged('mid', 1, 200, now)]
    chosen = [
        p['id'] for p in recommend.pick(ranked, hours=0.5, explore=0.0, max_per_channel=None, now=now) if p['summarize']
    ]
    assert chosen == ['new']


def test_cli_accepts_fresh_share():
    args = recommend.build_parser().parse_args(['--fresh-share', '0.3'])
    assert args.fresh_share == pytest.approx(0.3)
    assert recommend.build_parser().parse_args([]).fresh_share == pytest.approx(0.5)


def test_stage1_drops_non_en_ru_candidates_from_probe_language(tmp_path: Path):
    out_root = tmp_path / 'out'
    (out_root / 'kb' / 'videos').mkdir(parents=True)
    rows = [_cand('en1', lang='en'), _cand('de1', lang='de'), _cand('ru1', lang='RU'), _cand('na', lang=None)]
    kept = recommend.stage1(rows, out_root, set(), langs={'en', 'ru'})
    assert [r['id'] for r in kept] == ['en1', 'ru1', 'na']
    assert [r['id'] for r in recommend.stage1(rows, out_root, set(), langs=None)] == ['en1', 'de1', 'ru1', 'na']


def test_probe_emits_lang_from_language_field(monkeypatch):
    def fake_yt(args, **kw):
        assert args[args.index('--print') + 1].endswith('\t%(language)s')
        return ['v1\t20260819\t10\t600\tCh\tT\tNA\tNA\tde', 'v2\t20260819\t10\t600\tCh\tT\tNA\tNA\tNA']

    monkeypatch.setattr(recommend, '_yt', fake_yt)
    meta = recommend.probe(['v1', 'v2'], workers=1)
    assert meta['v1']['lang'] == 'de'
    assert meta['v2']['lang'] is None


def test_rank_prompt_carries_channel_stats_and_langs(tmp_path: Path, monkeypatch):
    run_dir = tmp_path / 'out' / 'agents' / 'r1'
    run_dir.mkdir(parents=True)
    seen: list[str] = []

    def fake_claude(prompt, target, timeout=600, agent_cmd=None):
        seen.append(prompt)
        target.write_text('[{"id": "a", "priority": 1, "reason": "x", "topic": "t"}]')
        return target.read_text()

    monkeypatch.setattr(recommend, '_claude_file', fake_claude)
    cands = [_cand('a'), _cand('b', channel='Fresh Face')]
    stats = {'ch': {'finished': 0, 'skipped': 2, 'early_skips': 2}}
    recommend.rank(run_dir, 'CTX', cands, 'BY', channel_stats=stats, langs={'ru', 'en'})
    line_a = next(ln for ln in seen[0].splitlines() if ln.startswith('- id=a '))
    line_b = next(ln for ln in seen[0].splitlines() if ln.startswith('- id=b '))
    assert line_a.endswith(' | channel-stats: finished 0, skipped 2 (early 2)')
    assert 'channel-stats' not in line_b
    assert 'Only languages en, ru' in seen[0]
    assert 'Rules from your notes' in seen[0]
    assert 'channel-stats with 0 finished' in seen[0]


def test_pick_honours_per_channel_caps():
    ranked = [
        _ranked('a', 1, 600),
        _ranked('b', 2, 600),
        {**_ranked('c', 3, 600), 'channel': 'Other'},
        {**_ranked('d', 4, 600), 'channel': 'Other'},
        {**_ranked('e', 5, 600), 'channel': 'Other'},
    ]
    picks = recommend.pick(ranked, hours=3.0, explore=0.0, max_per_channel=2, channel_caps={'ch': 1})
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'c', 'd']
    # a vault cap never raises the global cap
    picks = recommend.pick(ranked, hours=3.0, explore=0.0, max_per_channel=2, channel_caps={'other': 5})
    assert [p['id'] for p in picks if p['summarize']] == ['a', 'b', 'c', 'd']


def test_cli_has_langs_flag_default_en_ru():
    args = recommend.build_parser().parse_args([])
    assert args.langs == 'en,ru'
    assert recommend.parse_langs('en,ru') == {'en', 'ru'}
    assert recommend.parse_langs('') is None


# --- ask fast lane (--fast --ask) ----------------------------------------------------------------
def test_cli_fast_ask_flags():
    args = recommend.build_parser().parse_args(['--fast', '--ask', 'rust io_uring'])
    assert (args.fast, args.ask) == (True, 'rust io_uring')
    args = recommend.build_parser().parse_args([])
    assert (args.fast, args.ask) == (False, None)


def test_fast_candidates_search_ask_and_top_areas_plus_research(tmp_path: Path, monkeypatch):
    from video_summarizer.sources import Candidate

    run_dir = tmp_path / 'run'
    run_dir.mkdir()
    out_root = tmp_path / 'out'
    rdir = out_root / 'kb' / 'research'
    rdir.mkdir(parents=True)
    (rdir / '2026-08-19-ask.json').write_text(
        json.dumps(
            {'date': '2026-08-19', 'candidates': [{'id': 'res1', 'title': 'R', 'agents': ['claude'], 'why': 'w'}]}
        )
    )
    today = datetime(2026, 8, 20, tzinfo=UTC)
    used: list = []

    def fake_collect(srcs, ctx):
        used.append(srcs)
        return [Candidate(f'v{i}', f'T{i}', source='search:x', published='2026-08-19') for i in range(40)]

    monkeypatch.setattr(recommend.sources, 'collect', fake_collect)
    monkeypatch.setattr(recommend, 'probe', lambda ids: {i: {'upload_date': '20260819', 'duration': 900} for i in ids})
    profile = '## Interest areas\n- Rust (weight 5): x\n- Go (weight 2): y\n- Zig (weight 1): z\n'
    rows = recommend.fast_candidates(run_dir, out_root, set(), today, profile, 'rust io_uring')
    [search] = used[0]
    assert isinstance(search, recommend.sources.ProfileSearch)
    assert search.areas == ['rust io_uring', 'Rust', 'Go']
    ids = [r['id'] for r in rows]
    assert 'res1' in ids
    assert len(rows) <= recommend.FAST_CAP == 30
    assert (run_dir / 'candidates_fast.json').is_file()


def test_main_fast_ask_skips_feeds_and_summaries(tmp_path: Path, monkeypatch):
    out_root = tmp_path / 'out'
    out_root.mkdir()
    calls: list[str] = []
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError('slow source called'))  # noqa: E731
    for name in ('personal_candidates', 'region_candidates', 'extra_candidates'):
        monkeypatch.setattr(recommend, name, boom)
    monkeypatch.setattr(recommend, 'history', list)
    monkeypatch.setattr(recommend, 'build_profile', lambda *a, **k: '## Interest areas\n- Rust (weight 5): x\n')
    monkeypatch.setattr(recommend, 'fast_candidates', lambda *a, **k: calls.append('fast') or [_cand('f1')])
    monkeypatch.setattr(recommend, 'stage1', lambda cands, *a, **k: cands)
    monkeypatch.setattr(recommend, 'rank', lambda run_dir, ctx, cands, *a, **k: [_ranked('f1', 1, 600)])
    monkeypatch.setattr(recommend, 'summarize_picks', lambda *a, **k: calls.append('summarize'))
    monkeypatch.setattr(recommend.kb, 'context', lambda *a, **k: '')
    assert recommend.main(['--out', str(out_root), '--fast', '--ask', 'rust io_uring']) == 0
    assert calls == ['fast']
    [run_dir] = list((out_root / 'agents').iterdir())
    assert run_dir.name.endswith('-ask')
    assert (run_dir / 'picks.json').is_file()


def test_parse_langs_normalises_regional_tags():
    assert recommend.parse_langs('en-US,RU_ru') == {'en', 'ru'}
