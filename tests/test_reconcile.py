import hashlib
import json
from pathlib import Path

from tests.test_kb import _ev, _video, _write_events
from video_summarizer import reconcile
from video_summarizer.feedback import load_events
from video_summarizer.kb import asks, rebuild


def _vault(root: Path) -> Path:
    """Two videos on near-duplicate topics, one open ask, one research note tagged with the `into` topic."""
    _video(root, 'vid-a', topic='AI as a')
    _video(root, 'vid-b', topic='AI as a working developer')
    _write_events(
        root,
        [
            _ev(id='e1', type='rating', value=8, video='vid-a'),
            _ev(id='e2', type='rating', value=3, video='vid-b', ts='2026-08-20T11:00:00Z'),
            _ev(id='ask-1', type='ask', text='find talks about agents at work', video=None, ts='2026-08-20T12:00:00Z'),
            _ev(id='ask-0', type='ask', text='old question', video=None, ts='2026-08-10T12:00:00Z'),
            _ev(id='d0', type='ask_done', ask='ask-0', video=None, device='research', ts='2026-08-11T12:00:00Z'),
        ],
    )
    rebuild(root)
    research = root / 'kb' / 'research'
    research.mkdir(exist_ok=True)
    (research / '2026-08-20-ask-agents.md').write_text(
        '---\ndate: 2026-08-20\nkind: ask\ntopics: [ai-as-a-working-developer]\nask: ask-1\n---\n# agents at work\n'
    )
    (root / 'kb' / 'rules.md').write_text('- never recommend crypto\n')
    return root / 'kb'


DECISIONS = {
    'merge_topics': [{'from': 'ai-as-a', 'into': 'ai-as-a-working-developer', 'why': 'same thing, truncated slug'}],
    'close_asks': [{'id': 'ask-1', 'why': 'answered by 2026-08-20-ask-agents'}],
    'topic_notes': [
        {
            'topic': 'ai-as-a-working-developer',
            'summary': 'How working developers actually use AI assistants.',
            'research': ['2026-08-20-ask-agents'],
        }
    ],
    'profile': {
        'want_more': [{'topic': 'ai-as-a-working-developer', 'why': 'rated 8, asked for more'}],
        'done_with': [],
    },
}


def _runner(decisions: dict):
    briefs: list[str] = []

    def run(brief: str, target: Path) -> None:
        briefs.append(brief)
        target.write_text(json.dumps(decisions))

    run.briefs = briefs  # type: ignore[attr-defined]
    return run


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_brief_lists_topics_asks_research_and_aliases(tmp_path: Path):
    _vault(tmp_path)
    (tmp_path / 'kb' / 'reconcile.json').write_text(json.dumps({'aliases': {'old-slug': 'ai-as-a'}}))
    brief = reconcile.build_brief(tmp_path, Path('/x/target.json'))
    assert '`ai-as-a`' in brief
    assert 'ai-as-a-working-developer' in brief
    assert 'ask-1' in brief
    assert 'find talks about agents at work' in brief
    assert 'ask-0' not in brief  # done asks are not offered
    assert '2026-08-20-ask-agents' in brief
    assert 'old-slug -> ai-as-a' in brief
    assert '/x/target.json' in brief


def test_run_applies_decisions_and_is_idempotent(tmp_path: Path):
    kb = _vault(tmp_path)
    rules_before = _sha(kb / 'rules.md')
    runner = _runner(DECISIONS)

    assert reconcile.run(tmp_path, 'fake', runner, timeout=5) == 0

    assert 'find talks about agents at work' in runner.briefs[0]
    assert not (kb / 'topics' / 'ai-as-a.md').exists()
    topic = (kb / 'topics' / 'ai-as-a-working-developer.md').read_text()
    assert '[[videos/vid-a]]' in topic
    assert '[[videos/vid-b]]' in topic
    assert 'How working developers actually use AI assistants.' in topic
    assert '## Research' in topic
    assert '[[research/2026-08-20-ask-agents]]' in topic
    assert 'topics: [ai-as-a-working-developer]' in (kb / 'videos' / 'vid-a.md').read_text()
    events = load_events(tmp_path)
    done = [e for e in events if e['type'] == 'ask_done' and e['ask'] == 'ask-1']
    assert len(done) == 1
    assert done[0]['device'] == 'reconcile'
    assert {a['id']: a['status'] for a in asks(events)}['ask-1'] == 'done'
    profile = (kb / 'profile.md').read_text()
    assert '[[topics/ai-as-a-working-developer]]' in profile.split('## Done with')[0]
    assert 'rated 8, asked for more' in profile
    overlay = json.loads((kb / 'reconcile.json').read_text())
    assert overlay['aliases'] == {'ai-as-a': 'ai-as-a-working-developer'}
    log = (kb / 'reconcile.md').read_text()
    assert log.count('\n## ') + log.startswith('## ') == 1
    assert 'agent=fake' in log
    assert 'ai-as-a -> ai-as-a-working-developer' in log
    assert 'ask-1' in log
    assert _sha(kb / 'rules.md') == rules_before

    # a rebuild (any event batch) keeps the overlay
    rebuild(tmp_path)
    assert not (kb / 'topics' / 'ai-as-a.md').exists()
    assert '## Research' in (kb / 'topics' / 'ai-as-a-working-developer.md').read_text()

    # the same decisions again: nothing to do, nothing logged, no new event
    n_events = len(events)
    assert reconcile.run(tmp_path, 'fake', _runner(DECISIONS), timeout=5) == 0
    assert (kb / 'reconcile.md').read_text() == log
    assert len(load_events(tmp_path)) == n_events
    assert _sha(kb / 'rules.md') == rules_before


def test_invalid_decisions_are_rejected_and_listed(tmp_path: Path):
    kb = _vault(tmp_path)
    bad = {
        'merge_topics': [
            {'from': 'nope', 'into': 'ai-as-a', 'why': 'unknown'},
            {'from': 'ai-as-a', 'into': 'ai-as-a-working-developer', 'why': 'cycle 1'},
            {'from': 'ai-as-a-working-developer', 'into': 'ai-as-a', 'why': 'cycle 2'},
        ],
        'close_asks': [{'id': 'ask-0', 'why': 'already done'}, {'id': 'ask-x', 'why': 'unknown'}],
        'topic_notes': [{'topic': 'nope', 'summary': 'x', 'research': []}],
        'profile': {'want_more': [{'topic': 'nope', 'why': 'x'}], 'done_with': []},
    }
    n_events = len(load_events(tmp_path))

    assert reconcile.run(tmp_path, 'fake', _runner(bad), timeout=5) == 0

    assert (kb / 'topics' / 'ai-as-a.md').exists()
    assert (kb / 'topics' / 'ai-as-a-working-developer.md').exists()
    assert len(load_events(tmp_path)) == n_events
    assert not (kb / 'reconcile.json').exists()
    log = (kb / 'reconcile.md').read_text()
    assert 'rejected' in log
    for needle in ('nope', 'cycle', 'ask-0', 'ask-x'):
        assert needle in log
    assert all(line.startswith('- rejected ') for line in log.splitlines()[1:])


def test_runner_failure_is_best_effort(tmp_path: Path, caplog):
    kb = _vault(tmp_path)

    def boom(brief: str, target: Path) -> None:
        raise RuntimeError('agent exploded')

    with caplog.at_level('WARNING'):
        assert reconcile.run(tmp_path, 'fake', boom, timeout=5) == 0
    assert 'agent exploded' in caplog.text
    assert not (kb / 'reconcile.md').exists()
    assert (kb / 'topics' / 'ai-as-a.md').exists()


def test_validate_cycle_and_parse():
    text = 'Sure! ```json\n{"merge_topics": [{"from": "a", "into": "b"}], "close_asks": []}\n```'
    d = reconcile.parse_decisions(text)
    assert d['merge_topics'] == [{'from': 'a', 'into': 'b', 'why': ''}]
    assert d['topic_notes'] == []
    assert d['profile'] == {'want_more': [], 'done_with': []}
    accepted, rejected = reconcile.validate(
        {**d, 'merge_topics': [{'from': 'a', 'into': 'b', 'why': ''}, {'from': 'b', 'into': 'a', 'why': ''}]},
        topics={'a', 'b'},
        open_asks=set(),
        done_asks={},
        research=set(),
        overlay={'aliases': {}, 'topic_notes': {}, 'profile': {'want_more': [], 'done_with': []}},
    )
    assert accepted['merge_topics'] == []  # a cycle rejects both halves
    assert any('a -> b' in r and 'cycle' in r for r in rejected)
    assert any('b -> a' in r and 'cycle' in r for r in rejected)


def test_brief_shows_decisions_already_in_effect(tmp_path: Path):
    _vault(tmp_path)
    reconcile.run(tmp_path, 'fake', _runner(DECISIONS), timeout=5)
    brief = reconcile.build_brief(tmp_path, Path('/x/t.json'))
    assert '- ai-as-a -> ai-as-a-working-developer' in brief
    assert '- ai-as-a-working-developer: How working developers actually use AI assistants.' in brief
    assert '- want_more ai-as-a-working-developer: rated 8, asked for more' in brief
