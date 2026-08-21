import json
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from video_summarizer import segments
from video_summarizer.segments import (
    SEGMENTS_JSON,
    backfill,
    extract_segments,
    extract_segments_safe,
    fetch_sponsorblock,
    format_transcript,
    load_segments,
    normalize,
    normalize_llm,
)
from video_summarizer.webapp import create_app


VID = 'dQw4w9WgXcQ'
SB_ROW = {
    'videoID': VID,
    'segments': [
        {'segment': [10.0, 40.5], 'category': 'sponsor', 'votes': 3, 'locked': 0, 'videoDuration': 600.0},
        {'segment': [590.0, 600.0], 'category': 'outro', 'votes': 0, 'locked': 1, 'videoDuration': 600.0},
        {'segment': [100.0, 101.0], 'category': 'interaction', 'votes': 0, 'videoDuration': 600.0},  # < 3 s
    ],
}


def _run_dir(tmp_path: Path, name: str = f'{VID}-slug', transcript: bool = False, vid: str = VID) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True)
    (d / 'meta.json').write_text(json.dumps({'id': vid, 'title': 't', 'url': f'https://youtu.be/{vid}'}))
    (d / 'audio.mp3').write_bytes(b'mp3')
    if transcript:
        (d / 'transcript.json').write_text(
            json.dumps(
                [
                    {'start': 0.0, 'end': 5.0, 'text': 'Welcome back'},
                    {'start': 5.0, 'end': 30.0, 'text': 'This video is sponsored by Acme VPN'},
                    {'start': 30.0, 'end': 500.0, 'text': 'Actual content'},
                ]
            )
        )
    return d


def _sb(payload: object):
    """A fake http_get returning `payload` (None = 404) and recording urls."""
    calls: list[str] = []

    def get(url: str, timeout: float = 5.0):
        calls.append(url)
        if isinstance(payload, Exception):
            raise payload
        return payload

    get.calls = calls  # type: ignore[attr-defined]
    return get


class FakeRunner:
    def __init__(self, payload: object | str | None, fail: Exception | None = None):
        self.payload, self.fail, self.calls = payload, fail, []

    def __call__(self, cmd: list[str], stdin: str | None = None, timeout: float | None = None):
        assert stdin is not None
        self.calls.append(stdin)
        if self.fail:
            raise self.fail
        target = Path(stdin.split('Target file: ', 1)[1].splitlines()[0])
        if self.payload is not None:
            target.write_text(self.payload if isinstance(self.payload, str) else json.dumps(self.payload))

        class Res:
            stdout = stderr = ''

        return Res()


# ----------------------------------------------------------------------------- SponsorBlock


def test_fetch_sponsorblock_uses_hash_prefix_and_filters_video():
    other = {'videoID': 'other00000x', 'segments': [{'segment': [1, 50], 'category': 'sponsor'}]}
    get = _sb([other, SB_ROW])
    segs = fetch_sponsorblock(VID, http_get=get)
    assert get.calls[0].startswith('https://sponsor.ajay.app/api/skipSegments/')
    prefix = get.calls[0].split('/api/skipSegments/')[1].split('?')[0]
    assert len(prefix) == 4
    assert VID not in get.calls[0]
    assert '"sponsor"' in get.calls[0] or 'sponsor' in get.calls[0]
    assert segs is not None
    assert len(segs) == 3
    assert segs[0]['source'] == 'sponsorblock'
    assert segs[0]['category'] == 'sponsor'
    assert segs[0]['confidence'] == pytest.approx(0.9)  # 0.6 + 3 votes * 0.1
    assert segs[1]['confidence'] == pytest.approx(1.0)  # locked


def test_fetch_sponsorblock_404_means_no_data():
    assert fetch_sponsorblock(VID, http_get=_sb(None)) is None
    assert fetch_sponsorblock(VID, http_get=_sb([])) is None


def test_http_get_maps_404_to_none(monkeypatch: pytest.MonkeyPatch):
    class Opener:
        def open(self, req, timeout):
            raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', None, None)  # type: ignore[arg-type]

    monkeypatch.setattr(segments.urllib.request, 'build_opener', lambda *handlers: Opener())
    assert segments._http_get('https://sponsor.ajay.app/api/skipSegments/abcd') is None


def test_extract_tolerates_timeout_and_records_error(tmp_path: Path):
    d = _run_dir(tmp_path)
    path = extract_segments(d, llm=False, http_get=_sb(TimeoutError('timed out')))
    data = json.loads(path.read_text())
    assert data['segments'] == []
    assert data['sponsorblock'] == 'error'
    assert 'sponsorblock: error' in data['source_notes']
    # a later call retries the lookup
    path = extract_segments(d, llm=False, http_get=_sb([SB_ROW]))
    data = json.loads(path.read_text())
    assert data['sponsorblock'] == 'done'
    assert len(data['segments']) == 2


def test_extract_sponsorblock_writes_normalized_file(tmp_path: Path):
    d = _run_dir(tmp_path)
    get = _sb([SB_ROW])
    path = extract_segments(d, llm=False, http_get=get)
    assert path == d / SEGMENTS_JSON
    data = json.loads(path.read_text())
    assert [s['category'] for s in data['segments']] == ['sponsor', 'outro']  # 1 s interaction dropped
    assert data['segments'][0] == {
        'start_s': 10.0,
        'end_s': 40.5,
        'category': 'sponsor',
        'source': 'sponsorblock',
        'confidence': 0.9,
        'label': None,
    }
    assert data['source_notes'] == 'sponsorblock: 2 segment(s)'
    # cached: no second lookup
    extract_segments(d, llm=False, http_get=get)
    assert len(get.calls) == 1


def test_extract_requires_meta_id(tmp_path: Path):
    d = tmp_path / 'nometa'
    d.mkdir()
    with pytest.raises(RuntimeError, match=r'meta\.json'):
        extract_segments(d, llm=False, http_get=_sb([]))
    assert extract_segments_safe(d, llm=False, http_get=_sb([])) is None


# ----------------------------------------------------------------------------- normalize


def test_normalize_sorts_merges_clamps():
    raw = [
        {'start_s': 50, 'end_s': 70, 'category': 'selfpromo', 'source': 'llm', 'confidence': 0.4},
        {'start_s': -5, 'end_s': 10, 'category': 'intro', 'source': 'sponsorblock', 'confidence': 2},
        {'start_s': 60, 'end_s': 90, 'category': 'sponsor', 'source': 'llm', 'confidence': 0.9, 'label': 'Acme'},
        {'start_s': 95, 'end_s': 500, 'category': 'outro', 'source': 'sponsorblock', 'confidence': 1},
        {'start_s': 98, 'end_s': 99, 'category': 'filler', 'source': 'sponsorblock', 'confidence': 1},
        {'start_s': 1, 'end_s': 20, 'category': 'bogus', 'source': 'llm', 'confidence': 1},
        {'start_s': 'x', 'end_s': 20, 'category': 'sponsor', 'source': 'llm', 'confidence': 1},
    ]
    out = normalize(raw, duration=100.0)
    assert [(s['start_s'], s['end_s'], s['category']) for s in out] == [
        (0.0, 10.0, 'intro'),
        (50.0, 90.0, 'selfpromo'),
        (95.0, 100.0, 'outro'),
    ]
    merged = out[1]
    assert merged['confidence'] == pytest.approx(0.9)
    assert merged['label'] == 'Acme'
    assert out[0]['confidence'] == pytest.approx(1.0)
    assert normalize([{'start_s': 0, 'end_s': 2.9, 'category': 'sponsor'}], None) == []


# ----------------------------------------------------------------------------- LLM


def test_format_transcript_keeps_timestamps_when_trimming():
    segs = [{'start': i * 10.0, 'end': i * 10.0 + 10, 'text': 'word ' * 20} for i in range(100)]
    text = format_transcript(segs, limit=2000)
    assert len(text) <= 2100
    assert '[... transcript trimmed ...]' in text
    assert text.startswith('[0.0-10.0] word')
    assert text.splitlines()[-1].startswith('[990.0-1000.0]')


def test_normalize_llm_validates():
    raw = {
        'segments': [
            {'start_s': 5, 'end_s': 30, 'category': 'sponsor', 'confidence': 0.8, 'label': 'Acme VPN'},
            {'start_s': 700, 'end_s': 710, 'category': 'sponsor', 'confidence': 0.8},  # beyond duration
            {'start_s': 40, 'end_s': 41, 'category': 'interaction', 'confidence': 0.8},  # too short
            {'start_s': 100, 'end_s': 120, 'category': 'intro', 'confidence': 0.8},  # not an llm category
            {'start_s': 400, 'end_s': 900, 'category': 'selfpromo', 'confidence': 0.3},  # clamped
        ]
    }
    out = normalize_llm(raw, 500.0)
    assert out is not None
    assert [(s['start_s'], s['end_s'], s['category'], s['source']) for s in out] == [
        (5.0, 30.0, 'sponsor', 'llm'),
        (400.0, 500.0, 'selfpromo', 'llm'),
    ]
    assert out[0]['label'] == 'Acme VPN'
    assert out[0]['confidence'] == pytest.approx(0.8)
    assert normalize_llm({'nope': 1}, 500.0) is None
    assert normalize_llm([], 500.0) is None
    many = {'segments': [{'start_s': i * 10, 'end_s': i * 10 + 5, 'category': 'sponsor'} for i in range(40)]}
    assert len(normalize_llm(many, None) or []) == 20


def test_llm_fallback_runs_only_without_sponsorblock_ads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner = FakeRunner({'segments': [{'start_s': 5, 'end_s': 30, 'category': 'sponsor', 'confidence': 0.7}]})
    monkeypatch.setattr(segments, 'run', runner)
    # SponsorBlock knows a sponsor -> no agent call
    d1 = _run_dir(tmp_path, 'a-has-ads', transcript=True)
    extract_segments(d1, llm=True, http_get=_sb([SB_ROW]))
    assert runner.calls == []
    assert json.loads((d1 / SEGMENTS_JSON).read_text())['llm'] == 'skipped'
    # SponsorBlock has only an outro -> agent fills in
    outro_only = {'videoID': VID, 'segments': [{'segment': [480.0, 500.0], 'category': 'outro', 'locked': 1}]}
    d2 = _run_dir(tmp_path, 'b-outro', transcript=True)
    extract_segments(d2, llm=True, agent_cmd='fake-agent', http_get=_sb([outro_only]))
    assert len(runner.calls) == 1
    assert '[5.0-30.0] This video is sponsored by Acme VPN' in runner.calls[0]
    data = json.loads((d2 / SEGMENTS_JSON).read_text())
    assert data['llm'] == 'done'
    assert [(s['category'], s['source']) for s in data['segments']] == [('sponsor', 'llm'), ('outro', 'sponsorblock')]
    assert data['segments'][0]['end_s'] == pytest.approx(30.0)
    # and it is not called again on a later pass
    extract_segments(d2, llm=True, http_get=_sb([outro_only]))
    assert len(runner.calls) == 1


def test_llm_waits_for_transcript_then_runs_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner = FakeRunner({'segments': []})
    monkeypatch.setattr(segments, 'run', runner)
    d = _run_dir(tmp_path)
    get = _sb(None)
    extract_segments(d, llm=True, http_get=get)  # pipeline: right after download
    assert runner.calls == []
    data = json.loads((d / SEGMENTS_JSON).read_text())
    assert data['llm'] == 'not-run'
    assert 'waiting for transcript' in data['source_notes']
    (d / 'transcript.json').write_text(json.dumps([{'start': 0, 'end': 100, 'text': 'hi'}]))
    extract_segments(d, llm=True, http_get=get)  # pipeline: after transcription
    assert len(runner.calls) == 1
    assert len(get.calls) == 1
    data = json.loads((d / SEGMENTS_JSON).read_text())
    assert data['llm'] == 'done'
    assert data['segments'] == []


def test_llm_failure_is_recorded_not_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(segments, 'run', FakeRunner('not json'))
    d = _run_dir(tmp_path, transcript=True)
    extract_segments(d, llm=True, http_get=_sb(None))
    data = json.loads((d / SEGMENTS_JSON).read_text())
    assert data['llm'] == 'error'
    assert data['segments'] == []
    monkeypatch.setattr(segments, 'run', FakeRunner(None, fail=RuntimeError('claude exploded')))
    d2 = _run_dir(tmp_path, 'x2', transcript=True)
    extract_segments(d2, llm=True, http_get=_sb(TimeoutError()))
    data = json.loads((d2 / SEGMENTS_JSON).read_text())
    assert data['sponsorblock'] == 'error'
    assert data['llm'] == 'error'
    assert 'claude exploded' in data['source_notes']


# ----------------------------------------------------------------------------- pipeline / backfill


def test_pipeline_hooks_segments_after_download_and_transcription(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from video_summarizer import pipeline

    run_dir = tmp_path / 'vid'
    run_dir.mkdir()
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(pipeline, 'download_audio', lambda url, root, **kw: run_dir / 'audio.mp3')
    monkeypatch.setattr(
        pipeline, 'transcribe', lambda audio, rd, **kw: calls.append(('transcribe', True)) or rd / 'transcript.txt'
    )
    monkeypatch.setattr(pipeline, 'summarize', lambda t, rd, **kw: rd / 'summary.html')
    monkeypatch.setattr(pipeline, 'extract_claims_safe', lambda rd, **kw: None)
    monkeypatch.setattr(pipeline, 'extract_segments_safe', lambda rd, **kw: calls.append(('segments', kw['llm'])))
    pipeline.process('http://x', tmp_path)
    assert calls == [('segments', False), ('transcribe', True), ('segments', True)]


def test_pipeline_survives_segments_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from video_summarizer import pipeline

    run_dir = tmp_path / 'vid'
    run_dir.mkdir()
    monkeypatch.setattr(pipeline, 'download_audio', lambda url, root, **kw: run_dir / 'audio.mp3')
    monkeypatch.setattr(pipeline, 'transcribe', lambda audio, rd, **kw: rd / 'transcript.txt')
    monkeypatch.setattr(segments, 'extract_segments', lambda rd, **kw: (_ for _ in ()).throw(OSError('boom')))
    assert pipeline.process('http://x', tmp_path, transcript_only=True) == run_dir / 'transcript.txt'


def test_backfill_skips_existing_unless_force(tmp_path: Path):
    out = tmp_path / 'out'
    d1 = _run_dir(out, 'agents/run/one')
    d2 = _run_dir(out, 'two')
    (d2 / SEGMENTS_JSON).write_text('{"segments": [], "sponsorblock": "done", "llm": "done"}')
    (out / 'feedback' / 'audio' / 'u1').mkdir(parents=True)
    (out / 'feedback' / 'audio' / 'u1' / 'audio.mp3').write_bytes(b'x')
    (out / 'feedback' / 'audio' / 'u1' / 'meta.json').write_text('{"id": "zzz"}')
    get = _sb([SB_ROW])
    assert backfill(out, llm=False, http_get=get) == [d1 / SEGMENTS_JSON]
    assert len(get.calls) == 1
    assert backfill(out, llm=False, http_get=get) == []
    done = backfill(out, llm=False, force=True, http_get=get)
    assert sorted(done) == sorted([d1 / SEGMENTS_JSON, d2 / SEGMENTS_JSON])
    assert backfill(out, limit=1, llm=False, force=True, http_get=get) == [d2 / SEGMENTS_JSON]  # newest audio first


def test_cli_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    d = _run_dir(tmp_path)
    extract_segments(d, llm=False, http_get=_sb([SB_ROW]))
    assert segments.main(['show', str(d)]) == 0
    out = capsys.readouterr().out
    assert '00:10-00:40 sponsor (sponsorblock, 0.90)' in out
    assert segments.main(['show', str(tmp_path)]) == 1


# ----------------------------------------------------------------------------- manifest


def test_load_segments_and_manifest_field(tmp_path: Path):
    out = tmp_path / 'out'
    d = _run_dir(out, 'agents/2026-08-20-d529/abc123-slug', vid='abc123')
    assert load_segments(d) == []
    extract_segments(d, llm=False, http_get=_sb([{**SB_ROW, 'videoID': 'abc123'}]))
    assert [s['category'] for s in load_segments(d)] == ['sponsor', 'outro']
    (d / 'summary.html').write_text('<!DOCTYPE html><html><head><title>T</title></head><body>x</body></html>')
    _run_dir(out, 'agents/2026-08-20-d529/noseg-slug', vid='noseg')
    client = TestClient(create_app(out))
    items = {i['id']: i for i in client.get('/api/manifest?device=pixel').json()}
    assert items['abc123']['segments'] == load_segments(d)
    assert items['abc123']['segments'][0]['start_s'] == pytest.approx(10.0)
    assert items['noseg']['segments'] == []


# --- user-marked ads (ad_mark events) ----------------------------------------------------------


def _ad_mark(out_root: Path, **kw) -> None:
    path = out_root / 'feedback' / 'events.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    ev = {'id': kw.pop('id', 'm1'), 'ts': '2026-08-21T10:00:00Z', 'video': VID, 'device': 'pixel', 'type': 'ad_mark'}
    ev.update(kw)
    with path.open('a') as fh:
        fh.write(json.dumps(ev) + '\n')


def test_user_segments_span_ends_at_mark_and_defaults_to_60s(tmp_path: Path):
    _ad_mark(tmp_path, pos_s=559.0)
    segs = segments.user_segments(tmp_path, VID)
    assert segs == [
        {
            'start_s': 499.0,
            'end_s': 559.0,
            'category': 'sponsor',
            'source': 'user',
            'confidence': 1.0,
            'label': 'marked on phone',
        }
    ]
    assert segments.user_segments(tmp_path, 'other') == []


def test_user_segments_honour_explicit_span_and_merge_with_normalize(tmp_path: Path):
    _ad_mark(tmp_path, id='m1', pos_s=559.0, start_s=520.0, end_s=570.0)
    _ad_mark(tmp_path, id='m2', pos_s=30.0)  # clamps at 0
    segs = segments.user_segments(tmp_path, VID)
    assert [(s['start_s'], s['end_s']) for s in segs] == [(0.0, 30.0), (520.0, 570.0)]
    merged = normalize(
        [*segs, {'start_s': 560.0, 'end_s': 600.0, 'category': 'outro', 'source': 'sponsorblock'}], 600.0
    )
    assert [(s['start_s'], s['end_s'], s['source']) for s in merged] == [(0.0, 30.0, 'user'), (520.0, 600.0, 'user')]


def test_duration_of_clamps_transcript_overrun_to_curator(tmp_path: Path):
    d = _run_dir(tmp_path)
    (d / 'transcript.json').write_text(json.dumps([{'start': 0, 'end': 753.1, 'text': 'x'}]))
    (d / 'curator.json').write_text(json.dumps({'duration': 727}))
    assert segments.duration_of(d) == pytest.approx(727.0)
    (d / 'curator.json').write_text(json.dumps({'duration': 750}))  # within 5 s: the transcript wins
    assert segments.duration_of(d) == pytest.approx(753.1)
