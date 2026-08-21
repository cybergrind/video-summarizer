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


def test_same_text_asks_get_their_own_notes(tmp_path: Path):
    from video_summarizer.kb import asks

    events = [
        _ev(id='a1', type='ask', text='Thank you.', video=None, ts='2026-08-21T09:00:00Z'),
        _ev(id='b2c3d4e5-0000', type='ask', text='Thank you.', video=None, ts='2026-08-21T10:00:00Z'),
    ]
    assert [a['slug'] for a in asks(events)] == ['2026-08-21-thank-you', '2026-08-21-thank-you-b2c3d4e5']
    _write_events(tmp_path, events)
    counts = rebuild(tmp_path)
    assert counts['asks'] == 2
    assert sorted(p.name for p in (tmp_path / 'kb' / 'asks').glob('*.md')) == [
        '2026-08-21-thank-you-b2c3d4e5.md',
        '2026-08-21-thank-you.md',
    ]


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


def test_two_early_skips_no_finish_mark_channel_distrusted_and_topic_done_with(tmp_path: Path):
    _video(tmp_path, 'abc123')
    _video(tmp_path, 'def456')
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='progress', pos_s=30, video='abc123'),
            _ev(id='e2', type='skip', video='abc123', ts='2026-08-20T10:01:00Z'),
            _ev(id='e3', type='skip', video='def456', ts='2026-08-20T10:02:00Z'),
        ],
    )

    rebuild(tmp_path)

    channel = (tmp_path / 'kb' / 'channels' / 'jon-gjengset.md').read_text()
    assert 'trust: distrusted' in channel
    assert 'finished: 0' in channel
    assert 'skipped: 2' in channel
    assert 'early_skips: 2' in channel
    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    done = profile.split('## Done with')[1].split('## Formats')[0]
    assert '- [[topics/rust-async]] — skipped 2/2, 0 finished' in done
    channels = profile.split('## Channels')[1].split('## Level')[0]
    assert '- distrusted: [[channels/jon-gjengset]] (skipped 2/2, 0 finished)' in channels
    assert '- only en, ru (hard rule: drop other languages, e.g. German)' in profile


def test_late_skip_after_a_finish_is_not_distrust(tmp_path: Path):
    _video(tmp_path, 'abc123')
    _video(tmp_path, 'def456')
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='finished', video='abc123'),
            _ev(id='e2', type='progress', pos_s=900, video='def456'),
            _ev(id='e3', type='skip', video='def456', ts='2026-08-20T10:02:00Z'),
        ],
    )
    rebuild(tmp_path)
    channel = (tmp_path / 'kb' / 'channels' / 'jon-gjengset.md').read_text()
    assert 'trust:' not in channel
    assert 'finished: 1' in channel
    assert 'skipped: 1' in channel
    assert 'early_skips: 0' in channel
    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    assert '- distrusted: _none yet_' in profile


def test_notes_on_skipped_videos_render_as_rules_in_profile(tmp_path: Path):
    _video(tmp_path, 'abc123')
    _video(tmp_path, 'def456')
    _video(tmp_path, 'ghi789')
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='skip', video='abc123'),
            _ev(id='e2', type='note', video='abc123', text='low effort, ai generated', ts='2026-08-20T10:05:00Z'),
            _ev(id='e3', type='finished', video='def456'),
            _ev(id='e4', type='rating', video='def456', value=8),
            _ev(id='e5', type='note', video='def456', text='great depth', ts='2026-08-20T10:06:00Z'),
            _ev(id='e6', type='finished', video='ghi789'),
            _ev(id='e7', type='rating', video='ghi789', value=3),
            _ev(
                id='e8',
                type='audio_note',
                video='ghi789',
                text="i don't know german",
                position_s=29.8,
                ts='2026-08-20T11:00:00Z',
            ),
        ],
    )

    rebuild(tmp_path)

    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    assert '## Rules from your notes' in profile
    rules = profile.split('## Rules from your notes')[1].split('## ')[0]
    lines = [ln for ln in rules.splitlines() if ln.startswith('- ')]
    assert lines == [
        '- "i don\'t know german" — [[channels/jon-gjengset]] [[videos/ghi789]]',
        '- "low effort, ai generated" — [[channels/jon-gjengset]] [[videos/abc123]]',
    ]
    assert 'great depth' not in profile


def test_channel_caps_from_vault(tmp_path: Path):
    from video_summarizer.kb import channel_caps, channel_stats_from_vault

    _video(tmp_path, 'abc123')
    _video(tmp_path, 'def456')
    other = _video(tmp_path, 'zzz999')
    (other / 'curator.json').write_text(json.dumps({'channel': 'Good One', 'topic': 'Rust Async'}))
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='skip', video='abc123'),
            _ev(id='e2', type='skip', video='def456'),
            _ev(id='e3', type='finished', video='zzz999'),
        ],
    )
    rebuild(tmp_path)

    assert channel_caps(tmp_path) == {'jon-gjengset': 1}
    stats = channel_stats_from_vault(tmp_path)
    assert stats['jon-gjengset'] == {'finished': 0, 'skipped': 2, 'early_skips': 2}
    assert stats['good-one'] == {'finished': 1, 'skipped': 0, 'early_skips': 0}
    assert channel_caps(tmp_path / 'nowhere') == {}


def test_short_or_liked_notes_are_not_rules(tmp_path: Path):
    _video(tmp_path, 'abc123')
    _video(tmp_path, 'def456')
    _write_events(
        tmp_path,
        [
            _ev(id='e1', type='skip', video='abc123'),
            _ev(id='e2', type='note', video='abc123', text='Drop', ts='2026-08-20T10:01:00Z'),
            _ev(id='e3', type='audio_note', video='abc123', text='Thank you.', position_s=3, ts='2026-08-20T10:02:00Z'),
            _ev(
                id='e4', type='note', video='abc123', text='Over and out ok', ts='2026-08-20T10:03:00Z'
            ),  # 4 words, 15 chars
            _ev(id='e5', type='note', video='abc123', text='starts with the obvious', ts='2026-08-20T10:04:00Z'),
            _ev(id='e6', type='skip', video='def456'),
            _ev(id='e7', type='rating', video='def456', value=8),
            _ev(
                id='e8', type='note', video='def456', text='liked it, just had no time today', ts='2026-08-20T10:05:00Z'
            ),
        ],
    )
    rebuild(tmp_path)
    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    rules = profile.split('## Rules from your notes')[1].split('## ')[0]
    assert [ln for ln in rules.splitlines() if ln.startswith('- ')] == [
        '- "starts with the obvious" — [[channels/jon-gjengset]] [[videos/abc123]]',
        '- "Over and out ok" — [[channels/jon-gjengset]] [[videos/abc123]]',
    ]
    assert 'no time today' not in profile


def test_rebuild_honours_reconcile_aliases_transitively(tmp_path: Path):
    _video(tmp_path, 'v1', topic='AI as a')
    _video(tmp_path, 'v2', topic='AI as a working developer')
    _video(tmp_path, 'v3', topic='Agents at work')
    _write_events(tmp_path, [_ev(id='e1', type='rating', value=8, video='v1')])
    (tmp_path / 'kb').mkdir()
    (tmp_path / 'kb' / 'reconcile.json').write_text(
        json.dumps({'aliases': {'ai-as-a': 'ai-as-a-working-developer', 'ai-as-a-working-developer': 'agents-at-work'}})
    )

    counts = rebuild(tmp_path)

    assert counts['topics'] == 1
    topics = sorted(p.name for p in (tmp_path / 'kb' / 'topics').iterdir())
    assert topics == ['agents-at-work.md']
    for vid in ('v1', 'v2', 'v3'):
        assert 'topics: [agents-at-work]' in (tmp_path / 'kb' / 'videos' / f'{vid}.md').read_text()
    topic = (tmp_path / 'kb' / 'topics' / 'agents-at-work.md').read_text()
    assert '3 video(s)' in topic
    assert '[[videos/v1]] (8)' in topic
    assert 'name: Agents at work' in topic


def test_render_topic_lists_research_notes_and_overlay_note(tmp_path: Path):
    _video(tmp_path, 'v1', topic='Rust Async')
    _write_events(tmp_path, [_ev(id='e1', type='finished', video='v1')])
    research = tmp_path / 'kb' / 'research'
    research.mkdir(parents=True)
    (research / '2026-08-20-gap-x.md').write_text(
        '---\ndate: 2026-08-20\nkind: gap\ntopics: [rust-async, other]\n---\n# x\n'
    )
    (research / '2026-08-19-unrelated.md').write_text('---\ndate: 2026-08-19\nkind: gap\ntopics: [other]\n---\n# y\n')
    (tmp_path / 'kb' / 'reconcile.json').write_text(
        json.dumps(
            {
                'topic_notes': {'rust-async': {'summary': 'Runtimes and executors.', 'research': ['2026-08-18-ask-z']}},
                'profile': {'want_more': [{'topic': 'rust-async', 'why': 'keeps finishing'}], 'done_with': []},
            }
        )
    )

    rebuild(tmp_path)

    topic = (tmp_path / 'kb' / 'topics' / 'rust-async.md').read_text()
    assert 'Runtimes and executors.' in topic
    research_section = topic.split('## Research')[1]
    assert '[[research/2026-08-20-gap-x]]' in research_section
    assert '[[research/2026-08-18-ask-z]]' in research_section
    assert 'unrelated' not in topic
    profile = (tmp_path / 'kb' / 'profile.md').read_text()
    want = profile.split('## Want more')[1].split('## ')[0]
    assert '[[topics/rust-async]]' in want
    assert 'keeps finishing' in want
