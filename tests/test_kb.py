import json
from pathlib import Path

from video_summarizer.kb import context, main, rebuild, show


def _ev(**kw) -> dict:
    base = {'id': kw.get('id', 'e1'), 'ts': '2026-08-20T10:00:00Z', 'video': 'abc123', 'device': 'pixel'}
    base.update(kw)
    return base


def _write_events(root: Path, events: list[dict]) -> None:
    path = root / 'feedback' / 'events.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in events))


def _video(root: Path, vid: str = 'abc123', *, claims: bool = True, topic: str | None = 'Rust Async') -> Path:
    d = root / 'agents' / '2026-08-20-aaaa' / f'{vid}-why-tokio'
    d.mkdir(parents=True)
    (d / 'meta.json').write_text(
        json.dumps({'id': vid, 'title': 'Why Tokio is not the only runtime', 'url': f'https://youtu.be/{vid}'})
    )
    curator = {'channel': 'Jon Gjengset', 'upload_date': '20260812', 'run': '2026-08-20-aaaa'}
    if topic:
        curator['topic'] = topic
    (d / 'curator.json').write_text(json.dumps(curator))
    (d / 'summary.html').write_text('<html><p>tldr</p></html>')
    if claims:
        (d / 'claims.json').write_text(
            json.dumps(
                {
                    'claims': [
                        {'text': 'Tokio trades latency for throughput', 'kind': 'evergreen'},
                        {'text': 'smol targets thread-per-core', 'kind': 'news'},
                    ],
                    'references': [
                        {'kind': 'talk', 'text': 'Thread-per-core by Glauber Costa', 'url': None},
                        {'kind': 'url', 'text': 'io_uring docs', 'url': 'https://example.com/io_uring'},
                    ],
                }
            )
        )
    return d


def test_rating_event_creates_video_note_and_topic_liked_entry(tmp_path: Path):
    _video(tmp_path)
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='finished'),
            _ev(id='e2', type='rating', value=8, ts='2026-08-20T11:00:00Z'),
            _ev(id='e3', type='note', text='good depth, skip the first 10 min', ts='2026-08-20T11:01:00Z'),
            _ev(
                id='e4', type='audio_note', text='io_uring part is outdated', position_s=760, ts='2026-08-20T12:00:00Z'
            ),
        ],
    )

    counts = rebuild(tmp_path)

    assert counts['videos'] == 1
    note = (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()
    assert note.startswith('---\nid: abc123\n')
    assert 'exposure: finished' in note
    assert 'rating: 8' in note
    assert 'channel: jon-gjengset' in note
    assert 'topics: [rust-async]' in note
    assert '[[channels/jon-gjengset]]' in note
    assert '[[topics/rust-async]]' in note
    assert '**Your note:** "good depth, skip the first 10 min"' in note
    assert '**Audio note @ 12:40:** "io_uring part is outdated"' in note
    assert '- Tokio trades latency for throughput' in note
    assert 'claims_kind: evergreen' in note
    assert '- talk: Thread-per-core by Glauber Costa' in note
    assert '- url: [io_uring docs](https://example.com/io_uring)' in note

    topic = (tmp_path / 'kb' / 'topics' / 'rust-async.md').read_text()
    assert 'slug: rust-async' in topic
    assert '## Liked\n- [[videos/abc123]] (8)' in topic
    assert 'last_consumed: 2026-08-20' in topic
    channel = (tmp_path / 'kb' / 'channels' / 'jon-gjengset.md').read_text()
    assert '[[videos/abc123]] (8)' in channel

    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    assert '<!-- generated -->' in profile
    for heading in ('## Want more', '## Done with', '## Formats', '## Channels', '## Level', '## Languages'):
        assert heading in profile
    assert '[[topics/rust-async]]' in profile
    assert '[[channels/jon-gjengset]]' in profile


def test_low_rating_keeps_exposure_and_lands_in_disliked(tmp_path: Path):
    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='skip'), _ev(id='e2', type='rating', value=2)])

    rebuild(tmp_path)

    note = (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()
    assert 'exposure: skipped' in note
    assert 'rating: 2' in note
    topic = (tmp_path / 'kb' / 'topics' / 'rust-async.md').read_text()
    assert '## Disliked\n- [[videos/abc123]] (2)' in topic
    assert '## Liked\n- [[videos/abc123]]' not in topic
    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    assert profile.index('## Done with') < profile.index('[[topics/rust-async]]')


def test_exposure_from_progress_and_queued_default(tmp_path: Path):
    _video(tmp_path, 'abc123')
    _video(tmp_path, 'def456')
    _write_events(tmp_path, [_ev(id='e1', type='progress', pos_s=12)])

    rebuild(tmp_path)

    assert 'exposure: started' in (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()
    assert 'exposure: queued' in (tmp_path / 'kb' / 'videos' / 'def456.md').read_text()


def test_ask_event_creates_open_ask_note(tmp_path: Path):
    _write_events(
        tmp_path,
        [
            _ev(id='a1', type='ask', text='Thread-per-core runtimes talk', video='', ts='2026-08-21T09:00:00Z'),
            _ev(id='a2', type='ask', text='Old ask', video='', ts='2026-08-19T09:00:00Z'),
            _ev(id='a3', type='ask_done', ask='a2', video='', ts='2026-08-20T09:00:00Z'),
        ],
    )

    counts = rebuild(tmp_path)

    assert counts['asks'] == 2
    note = (tmp_path / 'kb' / 'asks' / '2026-08-21-thread-per-core-runtimes-talk.md').read_text()
    assert 'status: open' in note
    assert 'Thread-per-core runtimes talk' in note
    assert 'status: done' in (tmp_path / 'kb' / 'asks' / '2026-08-19-old-ask.md').read_text()


def test_audio_ask_renders_transcript_and_audio_link(tmp_path: Path):
    _write_events(
        tmp_path,
        [
            _ev(id='a1', type='ask', text='io_uring in 2026', video=None, audio_path='feedback/audio/x.m4a', lang='en'),
            _ev(id='a2', type='ask', text='', video=None, audio_path='feedback/audio/y.m4a', lang='', error='empty'),
            _ev(id='a3', type='ask_done', ask='a1', video=None, ts='2026-08-21T09:00:00Z'),
        ],
    )

    counts = rebuild(tmp_path)

    assert counts['asks'] == 1  # an ask with no transcript has nothing to search for
    note = (tmp_path / 'kb' / 'asks' / '2026-08-20-io-uring-in-2026.md').read_text()
    assert '# io_uring in 2026' in note
    assert 'status: done' in note
    assert '[x.m4a](../../feedback/audio/x.m4a)' in note


def test_rules_md_created_once_and_preserved(tmp_path: Path):
    rebuild(tmp_path)
    rules = tmp_path / 'kb' / 'rules.md'
    assert rules.is_file()
    assert rules.read_text().startswith('<!--')

    rules.write_text('- never recommend X\n')
    rebuild(tmp_path)
    assert rules.read_text() == '- never recommend X\n'


def test_note_saying_never_does_not_leak_into_rules(tmp_path: Path):
    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='note', text='never show me crypto again')])
    rebuild(tmp_path)
    assert 'never show me crypto' not in (tmp_path / 'kb' / 'rules.md').read_text()
    assert 'never show me crypto' in (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()


def test_rebuild_is_idempotent_and_drops_stale_notes(tmp_path: Path):
    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='rating', value=9), _ev(id='a1', type='ask', text='q', video='')])
    (tmp_path / 'kb' / 'videos').mkdir(parents=True)
    (tmp_path / 'kb' / 'videos' / 'stale.md').write_text('old')

    rebuild(tmp_path)
    first = {p.relative_to(tmp_path): p.read_bytes() for p in (tmp_path / 'kb').rglob('*.md')}
    rebuild(tmp_path)
    second = {p.relative_to(tmp_path): p.read_bytes() for p in (tmp_path / 'kb').rglob('*.md')}

    assert first == second
    assert Path('kb/videos/stale.md') not in first


def test_unknown_event_types_and_garbage_are_ignored(tmp_path: Path):
    _video(tmp_path)
    _write_events(
        tmp_path,
        [
            _ev(id='x1', type='teleport', value='?'),
            {'type': 'rating'},
            _ev(id='e2', type='rating', value=7),
        ],
    )
    counts = rebuild(tmp_path)
    assert counts['videos'] == 1
    assert 'rating: 7' in (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()


def test_claims_json_absent_still_writes_video_note(tmp_path: Path):
    _video(tmp_path, claims=False)
    _write_events(tmp_path, [_ev(id='e1', type='finished')])
    rebuild(tmp_path)
    note = (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()
    assert '## Key claims\n' in note
    assert '_no claims extracted yet_' in note
    assert 'claims_kind' not in note


def test_topic_from_picks_json_and_unicode_slug(tmp_path: Path):
    d = _video(tmp_path, 'kgd1', topic=None)
    (d.parent / 'picks.json').write_text(json.dumps([{'id': 'kgd1', 'topic': 'Дождь', 'priority': 1}]))
    rebuild(tmp_path)
    assert (tmp_path / 'kb' / 'topics' / 'дождь.md').is_file()
    assert 'topics: [дождь]' in (tmp_path / 'kb' / 'videos' / 'kgd1.md').read_text()


def test_show_by_wikilink(tmp_path: Path):
    _video(tmp_path)
    rebuild(tmp_path)
    assert 'id: abc123' in show(tmp_path, 'videos/abc123')
    assert 'id: abc123' in show(tmp_path, '[[videos/abc123]]')
    assert show(tmp_path, 'videos/nope') is None


def test_context_rules_first_follows_links_and_respects_budget(tmp_path: Path):
    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='rating', value=8)])
    rebuild(tmp_path)
    (tmp_path / 'kb' / 'rules.md').write_text('RULE: no crypto\n')

    full = context(tmp_path, 'rank', ['rust-async'], 100_000)
    assert full.startswith('RULE: no crypto')
    assert full.index('## Want more') < full.index('slug: rust-async') < full.index('id: abc123')
    assert 'jon-gjengset' in full  # reached via [[channels/...]] link from the video note

    small = context(tmp_path, 'rank', ['rust-async'], 400)
    assert small.startswith('RULE: no crypto')
    assert len(small) <= 400 + len('RULE: no crypto\n') + 200  # rules always included, rest trimmed to budget
    assert 'id: abc123' not in small


def test_cli_rebuild_show_context(tmp_path: Path, capsys):
    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='rating', value=8)])

    assert main(['rebuild', '--out', str(tmp_path)]) == 0
    assert 'videos=1' in capsys.readouterr().out
    assert main(['show', 'topics/rust-async', '--out', str(tmp_path)]) == 0
    assert 'slug: rust-async' in capsys.readouterr().out
    assert main(['show', 'topics/none', '--out', str(tmp_path)]) == 1
    capsys.readouterr()
    assert main(['context', '--for', 'assess', '--topics', 'rust-async', '--out', str(tmp_path)]) == 0
    assert '[[videos/abc123]]' in capsys.readouterr().out


def test_trend_query_no_longer_becomes_a_topic(tmp_path: Path):
    d = _video(tmp_path, 'tr1', topic=None)
    (d / 'curator.json').write_text(json.dumps({'channel': 'TV Rain', 'trend': 'дождь', 'run': 'x'}))
    rebuild(tmp_path)
    assert not (tmp_path / 'kb' / 'topics' / 'дождь.md').exists()
    assert 'topics:' not in (tmp_path / 'kb' / 'videos' / 'tr1.md').read_text()


# --- review 2026-08-21 finding 1/4: dispute in the fold, atomic swap ---


def test_dispute_after_skip_marks_video_disputed_not_retired(tmp_path: Path):
    _video(tmp_path)
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='skip', ts='2026-08-20T10:00:00Z'),
            _ev(id='e2', type='dispute', verdict='skip', ts='2026-08-20T11:00:00Z'),
        ],
    )
    rebuild(tmp_path)
    note = (tmp_path / 'kb' / 'videos' / 'abc123.md').read_text()
    assert 'exposure: disputed' in note
    assert 'disputed: true' in note


def test_rebuild_failure_leaves_live_vault_intact(tmp_path: Path, monkeypatch):
    import pytest

    from video_summarizer import kb

    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='rating', value=9)])
    (tmp_path / 'kb' / 'research').mkdir(parents=True)
    (tmp_path / 'kb' / 'research' / 'note.md').write_text('keep me')
    rebuild(tmp_path)
    (tmp_path / 'kb' / 'rules.md').write_text('- never X\n')
    before = {p.relative_to(tmp_path): p.read_bytes() for p in (tmp_path / 'kb').rglob('*') if p.is_file()}

    real_write = Path.write_text

    def boom(self: Path, *a, **kw):
        if self.name == 'abc123.md':  # fails while files are being written out
            raise RuntimeError('mid-build')
        return real_write(self, *a, **kw)

    monkeypatch.setattr(Path, 'write_text', boom)
    assert kb  # the module under test
    with pytest.raises(RuntimeError):
        rebuild(tmp_path)
    after = {p.relative_to(tmp_path): p.read_bytes() for p in (tmp_path / 'kb').rglob('*') if p.is_file()}
    assert after == before
    assert not list(tmp_path.glob('kb.tmp-*'))


def test_rebuild_swaps_subtrees_and_keeps_rules_and_research(tmp_path: Path):
    _video(tmp_path)
    _write_events(tmp_path, [_ev(id='e1', type='rating', value=9)])
    kb_dir = tmp_path / 'kb'
    (kb_dir / 'research').mkdir(parents=True)
    (kb_dir / 'research' / 'r.md').write_text('research stays')
    (kb_dir / 'rules.md').write_text('- never X\n')
    rebuild(tmp_path)
    assert (kb_dir / 'research' / 'r.md').read_text() == 'research stays'
    assert (kb_dir / 'rules.md').read_text() == '- never X\n'
    assert (kb_dir / 'videos' / 'abc123.md').is_file()
    assert not list(tmp_path.glob('kb.tmp-*'))
