import json
from pathlib import Path

import pytest

from video_summarizer import claims
from video_summarizer.claims import (
    CLAIMS_JSON,
    MAX_CLAIMS,
    MAX_TRANSCRIPT_CHARS,
    backfill,
    extract_claims,
    extract_claims_safe,
    normalize,
    trim_transcript,
)


GOOD = {
    'claims': [{'text': 'Tokio uses a work-stealing scheduler', 'kind': 'evergreen'}],
    'references': [{'kind': 'talk', 'text': 'Thread-per-core by Glauber Costa', 'url': None}],
    'lang': 'en',
}


def _run_dir(tmp_path: Path, name: str = 'abc123', transcript: str = '[00:00] hello world') -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / 'transcript.txt').write_text(transcript)
    return d


class FakeRunner:
    """Stands in for claims.run: records the stdin it got and writes `payload` to the target file."""

    def __init__(self, payload: object | str | None = GOOD, fail: Exception | None = None):
        self.payload = payload
        self.fail = fail
        self.calls: list[str] = []

    def __call__(self, cmd: list[str], stdin: str | None = None, timeout: float | None = None):
        assert stdin is not None
        self.calls.append(stdin)
        if self.fail:
            raise self.fail
        target = Path(stdin.split('Target file: ', 1)[1].splitlines()[0])
        if self.payload is not None:
            target.write_text(self.payload if isinstance(self.payload, str) else json.dumps(self.payload))

        class Res:
            stdout = ''
            stderr = ''

        return Res()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    runner = FakeRunner()
    monkeypatch.setattr(claims, 'run', runner)
    return runner


def test_valid_output_written(tmp_path: Path, fake: FakeRunner):
    d = _run_dir(tmp_path)
    out = extract_claims(d)
    assert out == d / CLAIMS_JSON
    assert json.loads(out.read_text()) == GOOD
    assert not list(d.glob('*.tmp'))


def test_prompt_includes_transcript_and_summary(tmp_path: Path, fake: FakeRunner):
    d = _run_dir(tmp_path, transcript='[00:00] the quick brown fox')
    (d / 'summary.html').write_text('<html><body><p>TLDR: foxes</p></body></html>')
    extract_claims(d)
    stdin = fake.calls[0]
    assert 'the quick brown fox' in stdin
    assert 'TLDR: foxes' in stdin
    assert f'Target file: {(d / CLAIMS_JSON).resolve()}' in stdin


def test_trim_transcript_caps_length():
    long = 'x' * (MAX_TRANSCRIPT_CHARS * 3)
    trimmed = trim_transcript(long)
    assert len(trimmed) <= MAX_TRANSCRIPT_CHARS + 100  # small marker allowed
    assert 'x' * 1000 in trimmed
    assert trim_transcript('short') == 'short'


def test_trim_transcript_keeps_head_and_tail():
    text = 'HEAD' + 'm' * (MAX_TRANSCRIPT_CHARS * 2) + 'TAIL'
    trimmed = trim_transcript(text)
    assert trimmed.startswith('HEAD')
    assert trimmed.endswith('TAIL')


def test_normalize_drops_malformed_entries():
    raw = {
        'claims': [
            {'text': 'ok', 'kind': 'news'},
            {'text': '', 'kind': 'news'},  # empty text
            {'text': 'bad kind', 'kind': 'opinion'},  # unknown kind
            'not a dict',
            {'kind': 'evergreen'},  # no text
            {'text': 42, 'kind': 'news'},  # wrong type
        ],
        'references': [
            {'kind': 'paper', 'text': 'Attention is all you need', 'url': 'https://arxiv.org/abs/1706.03762'},
            {'kind': 'blog', 'text': 'x', 'url': None},  # unknown kind
            {'kind': 'url', 'text': '', 'url': None},  # empty
            {'kind': 'person', 'text': 'Someone', 'url': 7},  # bad url -> null
            ['nope'],
        ],
        'lang': 'EN ',
    }
    out = normalize(raw)
    assert out == {
        'claims': [{'text': 'ok', 'kind': 'news'}],
        'references': [
            {'kind': 'paper', 'text': 'Attention is all you need', 'url': 'https://arxiv.org/abs/1706.03762'},
            {'kind': 'person', 'text': 'Someone', 'url': None},
        ],
        'lang': 'en',
    }


def test_normalize_caps_claims():
    raw = {'claims': [{'text': f'c{i}', 'kind': 'evergreen'} for i in range(20)], 'references': [], 'lang': 'en'}
    out = normalize(raw)
    assert out is not None
    assert len(out['claims']) == MAX_CLAIMS == 12
    assert out['claims'][0]['text'] == 'c0'


def test_normalize_requires_kind():
    raw = {'claims': [{'text': 'no kind'}, {'text': 'typed', 'kind': 'news'}], 'references': [], 'lang': 'en'}
    out = normalize(raw)
    assert out is not None
    assert out['claims'] == [{'text': 'typed', 'kind': 'news'}]


def test_normalize_rejects_garbage():
    assert normalize('nope') is None
    assert normalize({'claims': 'x'}) is None
    assert normalize({'claims': [], 'references': []}) is None  # zero valid claims is useless
    assert normalize({'claims': [{'text': 'a', 'kind': 'news'}]}) == {
        'claims': [{'text': 'a', 'kind': 'news'}],
        'references': [],
        'lang': '',
    }


def test_extract_rejects_invalid_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(claims, 'run', FakeRunner(payload='not json'))
    d = _run_dir(tmp_path)
    with pytest.raises(RuntimeError, match='not valid JSON'):
        extract_claims(d)
    assert not (d / CLAIMS_JSON).exists()


def test_extract_rejects_all_malformed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(claims, 'run', FakeRunner(payload={'claims': [{'text': 'x'}]}))
    d = _run_dir(tmp_path)
    with pytest.raises(RuntimeError, match='no valid claims'):
        extract_claims(d)
    assert not (d / CLAIMS_JSON).exists()


def test_extract_when_agent_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(claims, 'run', FakeRunner(payload=None))
    with pytest.raises(RuntimeError, match='did not write'):
        extract_claims(_run_dir(tmp_path))


def test_safe_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    monkeypatch.setattr(claims, 'run', FakeRunner(fail=RuntimeError('claude exploded')))
    d = _run_dir(tmp_path)
    assert extract_claims_safe(d) is None
    assert not (d / CLAIMS_JSON).exists()
    assert 'claude exploded' in caplog.text


def test_safe_returns_path_on_success(tmp_path: Path, fake: FakeRunner):
    d = _run_dir(tmp_path)
    assert extract_claims_safe(d) == d / CLAIMS_JSON


def test_extract_is_cached_unless_force(tmp_path: Path, fake: FakeRunner):
    d = _run_dir(tmp_path)
    (d / CLAIMS_JSON).write_text(json.dumps(GOOD))
    extract_claims(d)
    assert fake.calls == []
    extract_claims(d, force=True)
    assert len(fake.calls) == 1


def test_backfill_skips_existing_unless_force(tmp_path: Path, fake: FakeRunner):
    import os
    import time

    has = _run_dir(tmp_path, 'has')
    (has / CLAIMS_JSON).write_text(json.dumps(GOOD))
    no_transcript = tmp_path / 'notranscript'
    no_transcript.mkdir()
    old = _run_dir(tmp_path, 'old')
    new = _run_dir(tmp_path, 'new')
    now = time.time()
    os.utime(old / 'transcript.txt', (now - 100, now - 100))
    os.utime(new / 'transcript.txt', (now, now))

    done = backfill(tmp_path)
    assert done == [new / CLAIMS_JSON, old / CLAIMS_JSON]  # newest first, 'has' skipped
    assert len(fake.calls) == 2

    fake.calls.clear()
    done = backfill(tmp_path, force=True)
    assert len(done) == 3
    assert len(fake.calls) == 3


def test_backfill_limit_and_failure_continue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner = FakeRunner(fail=RuntimeError('boom'))
    monkeypatch.setattr(claims, 'run', runner)
    _run_dir(tmp_path, 'a')
    _run_dir(tmp_path, 'b')
    _run_dir(tmp_path, 'c')
    assert backfill(tmp_path, limit=2) == []
    assert len(runner.calls) == 2


def test_backfill_finds_nested_run_dirs(tmp_path: Path, fake: FakeRunner):
    nested = tmp_path / 'agents' / '2026-08-20-d529' / 'vid1'
    nested.mkdir(parents=True)
    (nested / 'transcript.txt').write_text('[00:00] nested')
    assert backfill(tmp_path) == [nested / CLAIMS_JSON]


def test_cli_show_and_backfill(tmp_path: Path, fake: FakeRunner, capsys: pytest.CaptureFixture[str]):
    d = _run_dir(tmp_path)
    assert claims.main(['backfill', '--out', str(tmp_path)]) == 0
    assert (d / CLAIMS_JSON).is_file()
    assert claims.main(['show', str(d)]) == 0
    out = capsys.readouterr().out
    assert 'Tokio uses a work-stealing scheduler' in out
    assert claims.main(['show', str(tmp_path / 'missing')]) == 1


def test_backfill_skips_voice_note_transcripts_under_feedback(tmp_path: Path, fake: FakeRunner):
    note = tmp_path / 'feedback' / 'audio' / 'uuid'
    note.mkdir(parents=True)
    (note / 'transcript.txt').write_text('[00:00] spoken note')
    real = _run_dir(tmp_path, 'real')
    assert backfill(tmp_path) == [real / CLAIMS_JSON]
    assert not (note / CLAIMS_JSON).exists()
