import json
from pathlib import Path

import pytest

from video_summarizer import evaluate


def _ev(i: str, video: str, kind: str, ts: str = '2026-08-20T12:00:00Z', **rest: object) -> dict:
    return {'id': i, 'ts': ts, 'video': video, 'device': 'pixel', 'type': kind, **rest}


def _run(out_root: Path, name: str, picks: list[dict], curators: dict[str, dict]) -> Path:
    run = out_root / 'agents' / name
    run.mkdir(parents=True, exist_ok=True)
    (run / 'picks.json').write_text(json.dumps(picks))
    for vid, cur in curators.items():
        d = run / f'{vid}-slug'
        d.mkdir()
        (d / 'meta.json').write_text(json.dumps({'id': vid, 'title': f'Title {vid}', 'channel': cur.get('channel')}))
        (d / 'curator.json').write_text(json.dumps({'run': name, **cur}))
    return run


@pytest.fixture
def out_root(tmp_path: Path) -> Path:
    root = tmp_path / 'out'
    _run(
        root,
        '2026-08-19-aaaa',
        [{'id': v, 'priority': i + 1} for i, v in enumerate(['a', 'b', 'c', 'd', 'e', 'f'])],
        {
            'a': {'priority': 1, 'channel': 'Good', 'sources': ['ytrec', 'research:claude'], 'topic': 'rust-async'},
            'b': {
                'priority': 2,
                'channel': 'Good',
                'sources': ['ytsubs'],
                'assessed': {'verdict': 'keep', 'priority': 2},
            },
            'c': {
                'priority': 3,
                'channel': 'Bait',
                'sources': ['ytrec'],
                'assessed': {'verdict': 'demote', 'priority': 8},
            },
            'd': {'priority': 4, 'channel': 'Bait', 'sources': ['research:pi']},
            'e': {'priority': 5, 'channel': 'Bait', 'sources': ['trend-BY:x'], 'topic': 'celebrity-gossip'},
            'f': {'priority': 6, 'channel': 'Good', 'sources': ['ytrec']},
        },
    )
    events = [
        _ev('1', 'a', 'rating', value=9),
        _ev('2', 'a', 'finished'),
        _ev('3', 'b', 'rating', value=7),
        _ev('4', 'c', 'rating', value=3),
        _ev('5', 'c', 'tag', tag='clickbait'),
        _ev('6', 'd', 'skip'),
        _ev('7', 'd', 'tag', tag='clickbait'),
        _ev('8', 'e', 'rating', value=2),
        _ev('9', 'e', 'tag', tag='clickbait'),
        _ev('10', 'e', 'tag', tag='too-basic'),
        _ev('11', 'zzz', 'rating', value=10),  # not a pick: ignored
    ]
    (root / 'feedback').mkdir()
    (root / 'feedback' / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))
    return root


def test_spearman_known_values():
    assert evaluate.spearman([1, 2, 3, 4], [1, 2, 3, 4]) == pytest.approx(1.0)
    assert evaluate.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    # ties use average ranks: ranks of ys = [1.5, 1.5, 3]
    assert evaluate.spearman([1, 2, 3], [5, 5, 9]) == pytest.approx(0.866, abs=1e-3)
    assert evaluate.spearman([1, 2], [3, 3]) is None  # zero variance
    assert evaluate.spearman([1], [1]) is None


def test_join_runs_with_outcomes(out_root: Path):
    rows = evaluate.load_rows(out_root)
    by_id = {r['id']: r for r in rows}
    assert len(rows) == 6
    assert by_id['a']['rating'] == 9
    assert by_id['a']['finished'] is True
    assert by_id['a']['good'] is True
    assert by_id['a']['sources'] == ['ytrec', 'research:claude']
    assert by_id['c']['verdict'] == 'demote'
    assert by_id['c']['tags'] == ['clickbait']
    assert by_id['c']['good'] is False
    assert by_id['d']['skipped'] is True
    assert by_id['d']['judged'] is True
    assert by_id['d']['rating'] is None
    assert by_id['f']['judged'] is False
    assert by_id['f']['good'] is None
    assert by_id['a']['run'] == '2026-08-19-aaaa'


def test_metrics_on_known_data(out_root: Path):
    m = evaluate.metrics(evaluate.load_rows(out_root), top=5)
    # priority vs rating over rated picks: a(1,9) b(2,7) c(3,3) e(5,2) -> better priority, better rating
    assert m['spearman'] == pytest.approx(-1.0)
    assert m['rated'] == 4
    # top-5 picks a..e; judged: all five; good: a, b
    assert m['top_precision'] == pytest.approx(2 / 5)
    assert m['top_judged'] == 5
    assert m['per_source']['ytrec'] == {'judged': 2, 'good': 1, 'precision': 0.5}
    assert m['per_source']['research:claude'] == {'judged': 1, 'good': 1, 'precision': 1.0}
    assert m['per_agent'] == {
        'claude': {'judged': 1, 'good': 1, 'precision': 1.0},
        'pi': {'judged': 1, 'good': 0, 'precision': 0.0},
    }
    assert m['per_verdict']['demote'] == {'judged': 1, 'good': 0, 'unjudged': 0}
    assert m['per_verdict']['(none)'] == {'judged': 3, 'good': 1, 'unjudged': 1}


def test_proposed_rules_from_tags(out_root: Path):
    rules = evaluate.propose_rules(evaluate.load_rows(out_root), min_count=3)
    assert rules == ['# tag clickbait x3 (c, d, e)\n- never channel: bait']
    assert evaluate.propose_rules(evaluate.load_rows(out_root), min_count=4) == []


def test_report_and_cli(out_root: Path, capsys, monkeypatch):
    rc = evaluate.main(['--out', str(out_root)])
    assert rc == 0
    out = capsys.readouterr().out
    assert 'spearman' in out
    assert 'top-5' in out
    assert 'research:claude' in out
    reports = list((out_root / 'eval').glob('*.html'))
    assert len(reports) == 1
    page = reports[0].read_text()
    assert 'prefers-color-scheme' in page
    assert 'Proposed rules' in page
    assert 'never channel: bait' in page
    assert 'research:claude' in page
    assert 'demote' in page


def test_rerank_uses_cached_candidates_and_injected_agent(out_root: Path, tmp_path: Path):
    run = out_root / 'agents' / '2026-08-19-aaaa'
    (run / 'candidates_personal.json').write_text(
        json.dumps([{'id': v, 'title': f'T {v}', 'duration': 600, 'sources': ['ytrec']} for v in 'abc'])
    )
    (run / 'candidates_BY.json').write_text(json.dumps([{'id': 'd', 'title': 'T d', 'sources': ['trend-BY:x']}]))
    script = tmp_path / 'agent.py'
    script.write_text(
        'import sys,re\n'
        'text=sys.stdin.read()\n'
        'target=re.search(r"Target file: (.*)", text).group(1).strip()\n'
        'ids=[l.split("id=")[1].split(" ")[0] for l in text.splitlines() if l.startswith("- id=")]\n'
        'import json\n'
        'rows=[{"id":i,"priority":n+1,"reason":"x","topic":"t"} for n,i in enumerate(sorted(ids, reverse=True))]\n'
        'open(target,"w").write(json.dumps(rows))\n'
    )
    res = evaluate.rerank(out_root, run, agent_cmd=f'python3 {script}')
    assert res['n'] == 4
    assert res['spearman'] == pytest.approx(-1.0)
    assert res['moves'][0]['id'] == 'd'
    assert res['moves'][0]['old'] == 4
    assert res['moves'][0]['new'] == 1
    assert (out_root / 'eval' / 'rerank' / '2026-08-19-aaaa' / 'picks.json').is_file()


def test_disputed_skip_is_not_retired_in_eval(out_root: Path):
    events = out_root / 'feedback' / 'events.jsonl'
    with events.open('a') as fh:
        fh.write(json.dumps(_ev('12', 'd', 'dispute', ts='2026-08-20T13:00:00Z', verdict='skip')) + '\n')
    rows = {r['id']: r for r in evaluate.load_rows(out_root)}
    assert rows['d']['skipped'] is False
    assert rows['d']['finished'] is False
    assert rows['d']['judged'] is False
    assert rows['d']['disputed'] is True
    assert rows['a']['finished'] is True


def test_proposed_rule_round_trips_into_prefilter(out_root: Path, tmp_path: Path):
    from video_summarizer import sources

    rules = evaluate.propose_rules(evaluate.load_rows(out_root), min_count=2)
    assert any('\n- never channel: bait' in r for r in rules)  # rule on its own line, evidence as a comment
    vault = tmp_path / 'kb'
    (vault / 'videos').mkdir(parents=True)
    (vault / 'rules.md').write_text('\n'.join(rules) + '\n')
    parsed = sources.parse_rules((vault / 'rules.md').read_text())
    assert 'bait' in parsed['channel']
    cands = [
        sources.Candidate('x1', 'From Bait', channel='Bait', source='rss:a', duration=900),
        sources.Candidate('x2', 'From Good', channel='Good', source='rss:a', duration=900),
    ]
    kept = sources.prefilter(cands, vault, set(), (vault / 'rules.md').read_text(), set())
    assert [c.id for c in kept] == ['x2']


def test_skip_rate_top10_per_run_and_summary_line(out_root: Path, capsys):
    _run(
        out_root,
        '2026-08-20-bbbb',
        [{'id': v, 'priority': i + 1} for i, v in enumerate(['g', 'h', 'i', 'j'])],
        {v: {'priority': i + 1, 'channel': 'X', 'sources': ['ytrec']} for i, v in enumerate(['g', 'h', 'i', 'j'])},
    )
    events = [_ev('20', 'g', 'skip'), _ev('21', 'h', 'skip'), _ev('22', 'i', 'finished')]
    with (out_root / 'feedback' / 'events.jsonl').open('a') as fh:
        fh.write(''.join(json.dumps(e) + '\n' for e in events))

    rows = evaluate.load_rows(out_root)
    # run aaaa: judged a..e, skipped d -> 1/5; run bbbb: judged g,h,i, skipped g,h -> 2/3
    assert evaluate.skip_rate([r for r in rows if r['run'] == '2026-08-19-aaaa'], top=10) == pytest.approx(1 / 5)
    assert evaluate.skip_rate([r for r in rows if r['run'] == '2026-08-19-aaaa'], top=3) == pytest.approx(0.0)
    assert evaluate.skip_rate([], top=10) is None
    m = evaluate.metrics(rows, top=5)
    assert m['skip_rate_top10'] == pytest.approx(3 / 8)
    assert m['per_run']['2026-08-19-aaaa']['skip_rate_top10'] == pytest.approx(1 / 5)
    assert m['per_run']['2026-08-20-bbbb']['skip_rate_top10'] == pytest.approx(2 / 3)

    evaluate.main(['--out', str(out_root)])
    out = capsys.readouterr().out
    assert 'skip-rate@10 last two runs: 2026-08-19-aaaa=0.20 2026-08-20-bbbb=0.67' in out
    page = next((out_root / 'eval').glob('*.html')).read_text()
    assert 'skip-rate@10' in page
