import json
from pathlib import Path

import pytest

from video_summarizer.feedback import append_events, latest_positions, load_events, retired_ids, validate_event


def _ev(**kw) -> dict:
    base = {'id': 'e1', 'ts': '2026-08-20T10:00:00Z', 'video': 'vid', 'device': 'pixel', 'type': 'progress'}
    base['pos_s'] = 12
    base.update(kw)
    return base


def test_append_writes_jsonl_and_adds_received(tmp_path: Path):
    accepted = append_events(tmp_path, [_ev()])

    assert accepted == ['e1']
    lines = (tmp_path / 'feedback' / 'events.jsonl').read_text().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row['id'] == 'e1'
    assert row['received']


def test_append_dedupes_by_id(tmp_path: Path):
    append_events(tmp_path, [_ev()])
    accepted = append_events(tmp_path, [_ev(), _ev(id='e2', type='finished')])

    assert accepted == ['e1', 'e2']  # already-known ids are still "accepted" (idempotent)
    assert len(load_events(tmp_path)) == 2


def test_load_events_empty(tmp_path: Path):
    assert load_events(tmp_path) == []


@pytest.mark.parametrize(
    'bad',
    [
        _ev(type='bogus'),
        _ev(type='rating', value=11),
        _ev(type='rating'),
        _ev(type='note'),
        _ev(type='progress', pos_s='x'),
        {'id': 'x', 'type': 'skip'},
    ],
)
def test_validate_rejects(bad: dict):
    assert validate_event(bad) is not None


@pytest.mark.parametrize(
    'good',
    [
        _ev(),
        _ev(type='downloaded'),
        _ev(type='finished'),
        _ev(type='skip'),
        _ev(type='rating', value=7),
        _ev(type='note', text='nice'),
    ],
)
def test_validate_accepts(good: dict):
    assert validate_event(good) is None


def test_latest_positions_and_retired():
    events = [
        _ev(id='a', pos_s=10, ts='2026-08-20T10:00:00Z'),
        _ev(id='b', pos_s=30, ts='2026-08-20T11:00:00Z'),
        _ev(id='c', video='other', type='finished'),
        _ev(id='d', video='third', type='skip'),
    ]
    assert latest_positions(events) == {'vid': 30}
    assert retired_ids(events) == {'other', 'third'}


# --- discovery-design §7: note(position_s) / audio_note / ask / dispute / tag ---


@pytest.mark.parametrize(
    'good',
    [
        _ev(type='note', text='t', position_s=12.5),
        _ev(type='note', text='t', position_s=None),  # Android serializes absent optionals as null
        _ev(type='audio_note', audio_path='feedback/audio/x.m4a', text='hi', position_s=3, lang='en'),
        _ev(type='ask', text='what is new in io_uring?'),
        _ev(type='ask', text='audio ask', audio_path='feedback/audio/a.m4a', lang='en', video=None),
        _ev(type='ask', text='', audio_path='feedback/audio/a.m4a', lang='', error='empty transcript'),
        _ev(type='ask', text='nulls ok', audio_path=None, lang=None),
        _ev(type='ask', text='general', video=None),
        {'id': 'a', 'ts': '2026-08-20T10:00:00Z', 'device': 'pixel', 'type': 'ask', 'text': 'no video key at all'},
        _ev(type='ask_done', ask='ask-uuid'),
        _ev(type='ask_reopen', ask='ask-uuid', video=None),
        {'id': 'a', 'ts': '2026-08-20T10:00:00Z', 'device': 'web', 'type': 'ask_done', 'ask': 'ask-uuid'},
        _ev(type='dispute', verdict='skip'),
        _ev(type='dispute', verdict='demote', text='not second-hand, it is the primary source'),
        _ev(type='tag', tag='clickbait'),
        _ev(type='tag', tag='more-like-this'),
    ],
)
def test_validate_accepts_new_types(good: dict):
    assert validate_event(good) is None


@pytest.mark.parametrize(
    'bad',
    [
        _ev(type='note', text='t', position_s=-1),
        _ev(type='note', text='t', position_s='12'),
        _ev(type='audio_note', text='hi'),
        _ev(type='audio_note', audio_path='p', text='hi', position_s=1),  # no lang
        _ev(type='ask'),
        _ev(type='ask', text=''),
        _ev(type='ask', text='', audio_path=''),  # empty text is only fine for an audio ask
        _ev(type='ask', text='t', audio_path=5),
        _ev(type='ask', text='t', lang=['en']),
        {'id': 'a', 'ts': '2026-08-20T10:00:00Z', 'device': 'pixel', 'type': 'note', 'text': 'notes need a video'},
        _ev(type='ask_done'),
        _ev(type='ask_reopen', ask=''),
        _ev(type='ask_done', ask=None),
        _ev(type='dispute'),
        _ev(type='dispute', verdict='skip', text=5),
        _ev(type='tag', tag='boring'),
        _ev(type='tag'),
    ],
)
def test_validate_rejects_new_types(bad: dict):
    assert validate_event(bad) is not None


def test_dispute_unretires_video():
    events = [
        _ev(id='a', video='v1', type='skip', ts='2026-08-20T10:00:00Z'),
        _ev(id='b', video='v1', type='dispute', verdict='skip', ts='2026-08-20T11:00:00Z'),
        _ev(id='c', video='v2', type='finished', ts='2026-08-20T10:00:00Z'),
        _ev(id='d', video='v3', type='dispute', verdict='skip', ts='2026-08-20T09:00:00Z'),
        _ev(id='e', video='v3', type='skip', ts='2026-08-20T10:00:00Z'),
    ]
    assert retired_ids(events) == {'v2', 'v3'}


def test_history_lines_include_tags_asks_and_disputes():
    from video_summarizer.feedback import history_lines

    events = [
        _ev(id='a', video='v1', type='tag', tag='clickbait', ts='2026-08-20T10:00:00Z'),
        _ev(id='b', video='v1', type='skip', ts='2026-08-20T10:01:00Z'),
        _ev(id='c', video='v1', type='dispute', verdict='skip', text='wrong', ts='2026-08-20T10:02:00Z'),
        _ev(
            id='d',
            video='v1',
            type='audio_note',
            audio_path='p',
            text='spoken',
            position_s=4,
            lang='en',
            ts='2026-08-20T10:03:00Z',
        ),
        _ev(id='e', video='v2', type='ask', text='more on glommio', ts='2026-08-20T10:04:00Z'),
        _ev(id='f', video=None, type='ask', text='anything on io_uring', ts='2026-08-20T10:05:00Z'),
    ]
    text = '\n'.join(history_lines(events, {'v1': 'One', 'v2': 'Two'}))
    assert 'One: skip' in text
    assert 'tags: clickbait' in text
    assert "disputed skip: 'wrong'" in text
    assert "note: 'spoken'" in text
    assert "Two: in progress, ask: 'more on glommio'" in text
    assert "- ask: 'anything on io_uring'" in text


def test_debounce_coalesces_burst():
    import time

    from video_summarizer.feedback import debounced

    calls: list[int] = []
    fire = debounced(lambda: calls.append(1), delay=0.05)
    fire()
    fire()
    fire()
    assert calls == []
    time.sleep(0.3)
    assert calls == [1]


def test_rebuild_kb_tolerates_missing_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import builtins

    from video_summarizer.feedback import rebuild_kb

    real_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name == 'video_summarizer.kb':
            raise ImportError('not yet')
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, '__import__', fake_import)
    rebuild_kb(tmp_path)  # must not raise


# --- review 2026-08-21 findings 1, 3, 4, 9: one fold, ISO ts, locked append, single-flight rebuild ---


def test_validate_ts_must_be_iso_8601():
    assert validate_event(_ev(ts='t')) is not None
    assert validate_event(_ev(ts='2026-08-20 25:00:00')) is not None
    assert validate_event(_ev(ts='2026-08-20T10:00:00+02:00')) is None
    assert validate_event(_ev(ts='2026-08-20T10:00:00.123Z')) is None


def test_effective_state_latest_of_finished_skip_dispute_wins():
    from video_summarizer.feedback import effective_state

    events = [
        _ev(id='a', video='v1', type='skip', ts='2026-08-20T10:00:00Z'),
        _ev(id='b', video='v1', type='dispute', verdict='skip', ts='2026-08-20T11:00:00Z'),
        _ev(id='c', video='v2', type='dispute', verdict='skip', ts='2026-08-20T09:00:00Z'),
        _ev(id='d', video='v2', type='skip', ts='2026-08-20T10:00:00Z'),
        _ev(id='e', video='v3', type='finished', ts='2026-08-20T10:00:00Z'),
        _ev(id='f', video='v3', type='rating', value=8, ts='2026-08-20T10:01:00Z'),
        _ev(id='g', video='v3', type='tag', tag='great-author', ts='2026-08-20T10:02:00Z'),
        _ev(id='h', video='v4', pos_s=5, ts='2026-08-20T10:00:00Z'),
        _ev(id='i', video='v4', pos_s=50, ts='2026-08-20T11:00:00Z'),
    ]
    state = effective_state(events)
    assert (state['v1'].retired, state['v1'].disputed, state['v1'].exposure) == (False, True, 'disputed')
    assert (state['v2'].retired, state['v2'].disputed, state['v2'].exposure) == (True, False, 'skipped')
    assert (state['v3'].retired, state['v3'].rating, state['v3'].tags) == (True, 8, ['great-author'])
    assert state['v3'].exposure == 'finished'
    assert (state['v4'].exposure, state['v4'].position_s, state['v4'].retired) == ('started', 50, False)
    assert retired_ids(events) == {'v2', 'v3'}


def test_effective_state_orders_by_utc_instant_then_file_order():
    from video_summarizer.feedback import effective_state

    # 12:00+02:00 is 10:00Z, so the skip (11:00Z) is later despite sorting first as a string
    events = [
        _ev(id='a', video='v1', type='skip', ts='2026-08-20T11:00:00Z'),
        _ev(id='b', video='v1', type='dispute', verdict='skip', ts='2026-08-20T12:00:00+02:00'),
        # equal instants: file order decides (the later line wins)
        _ev(id='c', video='v2', type='skip', ts='2026-08-20T10:00:00Z'),
        _ev(id='d', video='v2', type='dispute', verdict='skip', ts='2026-08-20T10:00:00Z'),
    ]
    state = effective_state(events)
    assert state['v1'].retired
    assert (state['v2'].retired, state['v2'].disputed) == (False, True)


def test_append_events_concurrent_same_id_writes_one_line(tmp_path: Path):
    import threading

    n = 8
    barrier = threading.Barrier(n)

    def worker() -> None:
        barrier.wait()
        append_events(tmp_path, [_ev(id='same'), _ev(id=f'own-{threading.get_ident()}')])

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = [e['id'] for e in load_events(tmp_path)]
    assert ids.count('same') == 1
    assert len(ids) == n + 1
    assert (tmp_path / 'feedback' / 'events.jsonl.lock').exists()


def test_reserve_audio_note_is_idempotent_until_released(tmp_path: Path):
    from video_summarizer.feedback import release_audio_note, reserve_audio_note

    event = {**_ev(id='aud-1', type='audio_note', position_s=1), 'audio_path': 'feedback/audio/x.m4a'}
    first, created = reserve_audio_note(tmp_path, event)
    assert (created, first['audio_path']) == (True, 'feedback/audio/x.m4a')
    again, created = reserve_audio_note(tmp_path, {**event, 'audio_path': 'feedback/audio/y.m4a'})
    assert (created, again['audio_path']) == (False, 'feedback/audio/x.m4a')

    append_events(tmp_path, [{**event, 'text': 'hi', 'lang': 'en'}])
    release_audio_note(tmp_path, 'aud-1')
    done, created = reserve_audio_note(tmp_path, {**event, 'audio_path': 'feedback/audio/z.m4a'})
    assert (created, done['audio_path'], done['text']) == (False, 'feedback/audio/x.m4a', 'hi')


def test_debounce_single_flight_with_one_follow_up():
    import threading
    import time

    from video_summarizer.feedback import debounced

    gate = threading.Event()
    started = threading.Event()
    active = 0
    overlap = False
    calls: list[float] = []
    lock = threading.Lock()

    def slow() -> None:
        nonlocal active, overlap
        with lock:
            active += 1
            overlap = overlap or active > 1
        calls.append(time.monotonic())
        started.set()
        gate.wait(2)
        with lock:
            active -= 1

    fire = debounced(slow, delay=0.02)
    fire()
    assert started.wait(1)
    for _ in range(5):  # triggers during the run coalesce into exactly one follow-up
        fire()
    time.sleep(0.2)
    assert len(calls) == 1
    gate.set()
    time.sleep(0.3)
    assert len(calls) == 2
    assert not overlap


def test_load_events_skips_corrupt_lines_and_logs(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    append_events(tmp_path, [_ev(id='ok1'), _ev(id='ok2')])
    path = tmp_path / 'feedback' / 'events.jsonl'
    with path.open('a') as fh:
        fh.write('not json\n')
        fh.write(json.dumps(_ev(id='ok3')) + '\n')
        fh.write('{"id": "trunc", "ts": "2026-')  # no newline: killed mid-append
    with caplog.at_level('WARNING'):
        events = load_events(tmp_path)
    assert [e['id'] for e in events] == ['ok1', 'ok2', 'ok3']
    assert any('line 3' in r.message for r in caplog.records)
    assert any('line 5' in r.message for r in caplog.records)
    # the next append lands on its own line, so the good events are never glued to the bad one
    append_events(tmp_path, [_ev(id='ok4')])
    assert [e['id'] for e in load_events(tmp_path)] == ['ok1', 'ok2', 'ok3', 'ok4']


@pytest.mark.parametrize(
    'bad',
    [
        _ev(pos_s=float('nan')),
        _ev(pos_s=float('inf')),
        _ev(type='note', text='t', position_s=float('nan')),
        _ev(type='audio_note', audio_path='p', text='t', position_s=float('inf'), lang='en'),
    ],
)
def test_validate_rejects_non_finite_numbers(bad: dict):
    assert validate_event(bad) is not None


def test_ad_mark_event_validation():
    from video_summarizer.feedback import validate_event

    base = {'id': 'm1', 'ts': '2026-08-21T10:00:00Z', 'video': 'v', 'device': 'pixel', 'type': 'ad_mark'}
    assert validate_event({**base, 'pos_s': 559}) is None
    assert validate_event({**base, 'pos_s': 559.0, 'start_s': 500, 'end_s': 559}) is None
    assert validate_event({**base, 'pos_s': 559.0, 'start_s': None, 'end_s': None}) is None
    assert validate_event(base) == 'ad_mark needs numeric pos_s >= 0'
    assert validate_event({**base, 'pos_s': -1}) == 'ad_mark needs numeric pos_s >= 0'
    assert validate_event({**base, 'pos_s': 10, 'start_s': 'x'}) == 'ad_mark start_s/end_s must be numbers >= 0'
    assert validate_event({**base, 'video': None, 'pos_s': 10}) == "missing or invalid 'video'"
