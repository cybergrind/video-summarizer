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
