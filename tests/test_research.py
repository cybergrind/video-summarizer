import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from video_summarizer import research
from video_summarizer.feedback import load_events
from video_summarizer.research import AgentResult, Question


TODAY = date(2026, 8, 20)


def _vault(out_root: Path) -> Path:
    vault = out_root / 'kb'
    for sub in ('videos', 'channels', 'topics', 'asks', 'research'):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    (vault / 'rules.md').write_text('- never channel: spam\n')
    (vault / 'profile.md').write_text('# Profile\n\n## Want more\n- [[topics/rust-async]]\n')
    (vault / 'topics' / 'rust-async.md').write_text(
        '---\nslug: rust-async\nname: Rust async\nlevel: advanced\ntrend: rising\n'
        'last_consumed: 2026-08-01\n---\n# Rust async\n'
    )
    (vault / 'topics' / 'old-topic.md').write_text(
        '---\nslug: old-topic\nname: Old\ntrend: steady\nlast_consumed: 2026-01-01\n---\n# Old\n'
    )
    (vault / 'topics' / 'recent-topic.md').write_text(
        '---\nslug: recent-topic\nname: Recent\ntrend: steady\nlast_consumed: 2026-08-15\n---\n# Recent\n'
    )
    (vault / 'asks' / '2026-08-19-thread-per-core.md').write_text(
        '---\nid: ask-1\ndate: 2026-08-19\nstatus: open\n---\n# thread per core runtimes\n'
    )
    (vault / 'asks' / '2026-08-10-done-ask.md').write_text(
        '---\nid: ask-0\ndate: 2026-08-10\nstatus: done\n---\n# old\n'
    )
    (vault / 'videos' / 'seen1.md').write_text(
        '---\nid: seen1\ntitle: Seen\ntopics: [rust-async]\nexposure: finished\nrating: 8\n---\n'
    )
    return vault


def _claims(out_root: Path) -> None:
    d = out_root / 'seen1-seen'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'meta.json').write_text(json.dumps({'id': 'seen1', 'title': 'Seen'}))
    (d / 'claims.json').write_text(
        json.dumps(
            {
                'claims': [{'text': 'x', 'kind': 'evergreen'}],
                'references': [
                    {'kind': 'talk', 'text': 'Thread-per-core by Glauber Costa', 'url': None},
                    {'kind': 'person', 'text': 'Glauber Costa', 'url': None},
                ],
            }
        )
    )


def test_form_questions_from_vault(tmp_path: Path):
    out_root = tmp_path / 'out'
    vault = _vault(out_root)
    _claims(out_root)
    qs = research.form_questions(vault, out_root, TODAY)
    kinds = [(q.kind, q.slug) for q in qs]
    assert kinds == [
        ('ask', '2026-08-19-thread-per-core'),
        ('topic', 'recent-topic'),
        ('topic', 'rust-async'),
        ('reference', 'ref-thread-per-core-by-glauber-costa'),
        ('gap', 'gap-2026-08-20'),
    ]
    ask = qs[0]
    assert ask.ask_id == 'ask-1'
    assert ask.text == 'thread per core runtimes'
    assert qs[2].topics == ['rust-async']
    assert 'since 2026-08-01' in qs[2].text
    assert 'advanced' in qs[2].text
    ref = qs[3]
    assert ref.ref == 'Thread-per-core by Glauber Costa'
    assert ref.topics == ['rust-async']
    assert '[[videos/seen1]]' in ref.text
    assert qs[4].topics == ['recent-topic', 'rust-async']

    # a research note for the ask / reference / gap suppresses them next time
    (vault / 'research' / '2026-08-20-x.md').write_text(
        '---\ndate: 2026-08-20\nkind: gap\nask: ask-1\nref: Thread-per-core by Glauber Costa\n---\n'
    )
    assert [q.kind for q in research.form_questions(vault, out_root, TODAY)] == ['topic', 'topic']
    # ...until the gap check is due again
    later = research.form_questions(vault, out_root, TODAY.replace(month=9, day=10))
    assert [q.kind for q in later][-1] == 'gap'


def test_parse_output_tolerates_fences_and_junk():
    payload = (
        '{"candidates": [{"url": " https://youtu.be/abcdefghijk ", "why": "w", "confidence": 1.7}, '
        '{"title": "no url"}, "junk"]}'
    )
    text = f'Here you go:\n```json\n{payload}\n```'
    rows = research.parse_output(text)
    assert rows == [
        {
            'url': 'https://youtu.be/abcdefghijk',
            'title': 'https://youtu.be/abcdefghijk',
            'why': 'w',
            'evidence_urls': [],
            'confidence': 1.0,
        }
    ]
    with pytest.raises(ValueError, match='no JSON object'):
        research.parse_output('no json here')
    with pytest.raises(ValueError, match='no "candidates"'):
        research.parse_output('{"foo": 1}')


def test_video_id_regex_then_probe():
    assert research.video_id('https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1') == 'dQw4w9WgXcQ'
    assert research.video_id('https://youtu.be/dQw4w9WgXcQ') == 'dQw4w9WgXcQ'
    assert research.video_id('https://www.youtube.com/live/dQw4w9WgXcQ?si=x') == 'dQw4w9WgXcQ'
    assert research.video_id('https://example.com/talk') is None
    assert research.video_id('https://example.com/talk', lambda u: 'probed01234') == 'probed01234'

    def boom(url: str) -> str:
        raise RuntimeError('offline')

    assert research.video_id('https://example.com/talk', boom) is None


def _fake_runner(rows: list[dict] | None = None, *, fail: bool = False, prose: bool = False):
    def run(brief: str, target: Path) -> None:
        run.briefs.append(brief)  # type: ignore[attr-defined]
        if fail:
            raise RuntimeError('agent exploded')
        payload = json.dumps({'candidates': rows or []})
        target.write_text(f'Sure!\n```json\n{payload}\n```' if prose else payload)

    run.briefs = []  # type: ignore[attr-defined]
    return run


def test_run_question_writes_note_and_ask_done(tmp_path: Path):
    out_root = tmp_path / 'out'
    vault = _vault(out_root)
    (out_root / 'feedback').mkdir()
    (out_root / 'feedback' / 'events.jsonl').write_text(
        json.dumps(
            {'id': 'e1', 'ts': '2026-08-19T10:00:00Z', 'video': 'exposed0001', 'device': 'p', 'type': 'finished'}
        )
        + '\n'
    )
    a = {
        'url': 'https://www.youtube.com/watch?v=agreed00001',
        'title': 'Agreed talk',
        'why': 'both found it',
        'evidence_urls': ['https://news.ycombinator.com/item?id=1'],
        'confidence': 0.9,
    }
    b = {
        'url': 'https://youtu.be/agreed00001',
        'title': 'Agreed talk',
        'why': 'short',
        'evidence_urls': ['https://lobste.rs/s/x'],
        'confidence': 0.6,
    }
    only_claude = {
        'url': 'https://youtu.be/claudeonly1',
        'title': 'Claude only',
        'why': 'c',
        'evidence_urls': [],
        'confidence': 0.5,
    }
    exposed = {
        'url': 'https://youtu.be/exposed0001',
        'title': 'Seen',
        'why': 'e',
        'evidence_urls': [],
        'confidence': 0.5,
    }
    external = {
        'url': 'https://conf.example/talk',
        'title': 'Conf page',
        'why': 'x',
        'evidence_urls': ['https://conf.example'],
        'confidence': 0.4,
    }
    runners = {
        'claude': _fake_runner([a, only_claude, exposed, external]),
        'pi': _fake_runner([b], prose=True),
        'codex': _fake_runner(fail=True),
    }
    q = research.form_questions(vault, None, TODAY)[0]
    assert q.kind == 'ask'

    note = research.run_question(
        out_root, q, ['claude', 'pi', 'codex'], runners, probe=lambda u: 'probed00001', today=TODAY
    )

    assert note == vault / 'research' / '2026-08-20-2026-08-19-thread-per-core.md'
    text = note.read_text()
    assert text.startswith('---\ndate: 2026-08-20\nkind: ask\nquestion: thread per core runtimes\n')
    assert (
        'agents: [claude, pi]\nfailed: [codex]\ncandidates: 3\nagreed: 1\nask: ask-1\n'
        'reason: "ask:2026-08-19-thread-per-core"\n---' in text
    )
    assert '## Agreed by 1 agent(s)' in text
    assert '**Agreed talk** — https://www.youtube.com/watch?v=agreed00001 (agents: claude, pi; confidence 0.9)' in text
    assert '[1](https://news.ycombinator.com/item?id=1) [2](https://lobste.rs/s/x)' in text
    assert '## codex — failed after' in text
    assert 'agent exploded' in text
    assert 'exposed0001' not in text.split('---', 2)[2]
    assert 'https://conf.example/talk' in text  # probed external page kept with its own url

    data = json.loads((vault / 'research' / '2026-08-20-2026-08-19-thread-per-core.json').read_text())
    assert [c['id'] for c in data['candidates']] == ['agreed00001', 'claudeonly1', 'probed00001']
    assert data['reason'] == 'ask:2026-08-19-thread-per-core'
    assert data['agents']['codex']['ok'] is False

    events = load_events(out_root)
    done = [e for e in events if e['type'] == 'ask_done']
    assert len(done) == 1
    assert done[0]['ask'] == 'ask-1'
    assert done[0]['video'] is None
    assert done[0]['device'] == 'research'

    # every agent got the same brief: question, rules, exposure, contract, its own target
    briefs = runners['claude'].briefs + runners['pi'].briefs  # type: ignore[attr-defined]
    assert len(briefs) == 2
    for brief in briefs:
        assert 'thread per core runtimes' in brief
        assert '- never channel: spam' in brief
        assert 'exposed0001' in brief
        assert 'seen1' in brief
        assert '"candidates"' in brief
    assert briefs[0].replace('claude.json', 'X') == briefs[1].replace('pi.json', 'X')

    # the ask is no longer an open question
    assert [x.kind for x in research.form_questions(vault, None, TODAY) if x.kind == 'ask'] == []


def test_run_question_all_agents_failing_writes_note_and_closes_ask_with_error(tmp_path: Path):
    out_root = tmp_path / 'out'
    _vault(out_root)
    q = Question('ask', 'x', 'anything', ask_id='ask-1')
    note = research.run_question(out_root, q, ['claude'], {'claude': _fake_runner(fail=True)}, today=TODAY)
    assert 'failed: [claude]' in note.read_text()
    [done] = load_events(out_root)
    assert (done['type'], done['ask'], done['note'], done['error']) == (
        'ask_done',
        'ask-1',
        'research/2026-08-20-x',
        'agents-failed',
    )


def test_close_asks_cli_closes_researched_and_old_asks(tmp_path: Path, capsys):
    out_root = tmp_path / 'out'
    vault = _vault(out_root)
    (out_root / 'feedback').mkdir()
    events = [
        {
            'id': 'ask-1',
            'ts': '2026-08-19T10:00:00Z',
            'video': None,
            'device': 'p',
            'type': 'ask',
            'text': 'thread per core runtimes',
        },
        # relative to the real clock: the CLI has no `now`, and a fixed date eventually passes 48 h
        {
            'id': 'ask-2',
            'ts': (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec='seconds'),
            'video': None,
            'device': 'p',
            'type': 'ask',
            'text': 'fresh ask',
        },
        {
            'id': 'ask-3',
            'ts': '2020-01-01T10:00:00Z',
            'video': None,
            'device': 'p',
            'type': 'ask',
            'text': 'ancient ask',
        },
    ]
    (out_root / 'feedback' / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))
    (vault / 'asks' / '2026-08-20-fresh-ask.md').write_text(
        '---\nid: ask-2\ndate: 2026-08-20\nstatus: open\n---\n# fresh ask\n'
    )
    (vault / 'asks' / '2020-01-01-ancient-ask.md').write_text(
        '---\nid: ask-3\ndate: 2020-01-01\nstatus: open\n---\n# ancient ask\n'
    )
    (vault / 'research' / '2026-08-20-2026-08-19-thread-per-core.md').write_text(
        '---\nkind: ask\nask: ask-1\ndate: 2026-08-20\n---\n# note\n'
    )
    assert research.main(['--out', str(out_root), 'close-asks']) == 0
    done = {e['ask']: e for e in load_events(out_root) if e['type'] == 'ask_done'}
    assert set(done) == {'ask-1'}
    assert done['ask-1']['note'] == 'research/2026-08-20-2026-08-19-thread-per-core'
    assert research.main(['--out', str(out_root), 'close-asks', '--older-than', '48']) == 0
    done = {e['ask']: e for e in load_events(out_root) if e['type'] == 'ask_done'}
    assert set(done) == {'ask-1', 'ask-3'}  # ask-1 not closed twice
    assert done['ask-3']['note'] == 'stale'
    out = capsys.readouterr().out
    assert 'ask-3' in out


def test_missing_runners_warns_and_lands_in_sidecar(tmp_path: Path, monkeypatch, caplog):
    monkeypatch.setattr(research.shutil, 'which', lambda exe: '/usr/bin/claude' if exe == 'claude' else None)
    monkeypatch.delenv('VSUM_PI_BIN', raising=False)
    monkeypatch.setenv('KIMI_API_KEY', 'x')
    with caplog.at_level('WARNING', logger='video_summarizer.research'):
        assert research.missing_runners(['claude', 'pi', 'codex', 'unknown']) == ['pi', 'codex']
    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) == 2
    assert "agent pi: runner 'pi' not found" in msgs[0]
    assert 'VSUM_PI_BIN' in msgs[0]
    assert "agent codex: runner 'codex' not found" in msgs[1]
    assert '~/.codex' in msgs[1]

    out_root = tmp_path / 'out'
    _vault(out_root)
    q = Question('topic', 'x', 'anything')
    note = research.run_question(
        out_root, q, ['claude', 'codex'], {'claude': _fake_runner(), 'codex': _fake_runner(fail=True)}, today=TODAY
    )
    side = json.loads(note.with_suffix('.json').read_text())
    assert side['runners_missing'] == ['codex']


def test_missing_runners_warns_when_kimi_key_unset(monkeypatch, caplog):
    monkeypatch.setattr(research.shutil, 'which', lambda exe: '/usr/bin/' + exe)
    monkeypatch.delenv('KIMI_API_KEY', raising=False)
    with caplog.at_level('WARNING', logger='video_summarizer.research'):
        assert research.missing_runners(['pi']) == []
    assert 'KIMI_API_KEY is not set' in caplog.text


def test_configured_agents_from_env(monkeypatch):
    monkeypatch.delenv(research.AGENTS_ENV, raising=False)
    assert research.configured_agents() == ['claude', 'pi', 'codex']
    monkeypatch.setenv(research.AGENTS_ENV, ' claude, pi ,')
    assert research.configured_agents() == ['claude', 'pi']
    monkeypatch.setenv(research.AGENTS_ENV, '')
    assert research.configured_agents() == ['claude', 'pi', 'codex']


def test_merge_results_orders_by_agreement_then_confidence():
    c = lambda url, conf: {'url': url, 'title': 't', 'why': 'w', 'evidence_urls': [], 'confidence': conf}  # noqa: E731
    results = [
        AgentResult('a', True, 1.0, [c('https://youtu.be/aaaaaaaaaaa', 0.3), c('https://youtu.be/bbbbbbbbbbb', 0.9)]),
        AgentResult('b', True, 1.0, [c('https://youtu.be/aaaaaaaaaaa', 0.5), c('https://youtu.be/ccccccccccc', 0.95)]),
    ]
    merged = research.merge_results(results, set(), None)
    assert [(r['id'], r['agents'], r['confidence']) for r in merged] == [
        ('aaaaaaaaaaa', ['a', 'b'], 0.5),
        ('ccccccccccc', ['b'], 0.95),
        ('bbbbbbbbbbb', ['a'], 0.9),
    ]


def test_codex_sandbox_full_access_only_in_container(monkeypatch):
    monkeypatch.setenv('VSUM_IN_CONTAINER', '1')
    assert research.codex_sandbox() == 'danger-full-access'
    monkeypatch.delenv('VSUM_IN_CONTAINER')
    monkeypatch.setattr(research.Path, 'exists', lambda self: False)
    assert research.codex_sandbox() == 'workspace-write'
    monkeypatch.setattr(research.Path, 'exists', lambda self: str(self) == '/.dockerenv')
    assert research.codex_sandbox() == 'danger-full-access'


def test_agent_commands(monkeypatch):
    argv, stdin = research.agent_command('claude', Path('t.json'), Path('/w'))
    assert argv[:2] == ['claude', '-p']
    assert stdin is True
    assert 'WebSearch,WebFetch' in ' '.join(argv)
    argv, stdin = research.agent_command('pi', Path('t.json'), Path('/w'))
    assert argv[1:6] == ['--provider', 'kimi-coding', '--model', 'k3', '-p']
    assert stdin is False
    argv, stdin = research.agent_command('codex', Path('t.json'), Path('/w'))
    assert argv[:2] == ['codex', 'exec']
    assert argv[-1] == '-'
    assert stdin is True
    # codex's bwrap sandbox needs user namespaces, which Docker's default seccomp profile denies
    # ("bwrap: No permissions to create new namespace"): full access only inside the container.
    monkeypatch.setenv('VSUM_IN_CONTAINER', '1')
    argv, _ = research.agent_command('codex', Path('t.json'), Path('/w'))
    assert argv[argv.index('-s') + 1] == 'danger-full-access'
    assert 'workspace-write' not in argv
    monkeypatch.delenv('VSUM_IN_CONTAINER')
    monkeypatch.setattr(research.Path, 'exists', lambda self: False)
    argv, _ = research.agent_command('codex', Path('t.json'), Path('/w'))
    assert argv[argv.index('-s') + 1] == 'workspace-write'
    assert 'danger-full-access' not in argv
    with pytest.raises(ValueError, match='unknown agent'):
        research.agent_command('gemini', Path('t.json'), Path('/w'))


def test_run_cli_agent_falls_back_to_stdout(tmp_path: Path, monkeypatch):
    class Res:
        returncode = 0
        stdout = 'blah {"candidates": [{"url": "https://youtu.be/abcdefghijk"}]} bye'
        stderr = ''

    monkeypatch.setattr(research.subprocess, 'run', lambda *a, **k: Res())
    target = tmp_path / 'claude.json'
    research.run_cli_agent('claude', 'brief', target)
    assert json.loads(target.read_text())['candidates'][0]['url'] == 'https://youtu.be/abcdefghijk'

    Res.stdout = 'nothing useful'
    target.unlink()
    with pytest.raises(RuntimeError, match='without writing'):
        research.run_cli_agent('codex', 'brief', target)


def test_cli_questions(tmp_path: Path, capsys):
    out_root = tmp_path / 'out'
    _vault(out_root)
    assert research.main(['questions', '--out', str(out_root)]) == 0
    out = capsys.readouterr().out
    assert 'ask       2026-08-19-thread-per-core' in out
    assert 'gap' in out


def test_exposure_ids_excludes_disputed_videos(tmp_path: Path):
    out_root = tmp_path / 'out'
    _vault(out_root)
    d = out_root / 'disp-local'
    d.mkdir(parents=True)
    (d / 'meta.json').write_text(json.dumps({'id': 'disp'}))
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
        + json.dumps({'id': 'e3', 'ts': '2026-08-20T10:00:00Z', 'video': 'gone', 'device': 'p', 'type': 'finished'})
        + '\n'
    )
    ids = research.exposure_ids(out_root)
    assert {'seen1', 'gone'} <= ids
    assert 'disp' not in ids


def test_pi_bin_comes_from_env_or_path(monkeypatch):
    monkeypatch.delenv('VSUM_PI_BIN', raising=False)
    assert research._pi_bin() == 'pi'
    monkeypatch.setenv('VSUM_PI_BIN', '/opt/pi/pi-test.sh')
    assert research._pi_bin() == '/opt/pi/pi-test.sh'
