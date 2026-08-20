import json
import shlex
from pathlib import Path

import pytest

from video_summarizer.summarize import summarize


def _transcript(tmp_path: Path) -> Path:
    t = tmp_path / 'transcript.txt'
    t.write_text('[00:00] hello world')
    return t


def test_summarize_writes_html(tmp_path: Path):
    out = summarize(_transcript(tmp_path), tmp_path, agent_cmd="printf '<!DOCTYPE html><html></html>'")
    assert out.name == 'summary.html'
    assert out.read_text().lower().startswith('<!doctype html')


def test_summarize_adds_backlink_to_original_video(tmp_path: Path):
    (tmp_path / 'meta.json').write_text(
        json.dumps({'id': 'x', 'title': 'My <Video>', 'url': 'https://youtu.be/x?a=1&b=2'})
    )
    out = summarize(
        _transcript(tmp_path),
        tmp_path,
        agent_cmd="printf '<!DOCTYPE html><html><body><h1>hi</h1></body></html>'",
    )
    saved = out.read_text()
    assert '<body>\n<p class="backlink">▶ <a href="https://youtu.be/x?a=1&amp;b=2">My &lt;Video&gt;</a></p>' in saved
    # still a valid page around the injected link
    assert saved.lower().startswith('<!doctype html')
    assert saved.lower().endswith('</html>')


def test_summarize_accepts_agent_written_file(tmp_path: Path):
    # the default claude command writes the target file itself via its Write tool
    script = f'printf "<!DOCTYPE html><html></html>" > "{tmp_path}/summary.html"; echo saved'
    out = summarize(_transcript(tmp_path), tmp_path, agent_cmd=f'sh -c {shlex.quote(script)}')
    assert out.read_text().lower().startswith('<!doctype html')


def test_summarize_failed_run_removes_stale_summary(tmp_path: Path):
    # a broken leftover file must not survive a failed regeneration as "done"
    (tmp_path / 'summary.html').write_text('Execution error')
    with pytest.raises(RuntimeError, match='did not return HTML'):
        summarize(_transcript(tmp_path), tmp_path, agent_cmd="printf 'still not html'")
    assert not (tmp_path / 'summary.html').exists()


def test_summarize_rejects_non_html_output(tmp_path: Path):
    # mimics claude's "Execution error" landing on stdout with a zero exit code
    with pytest.raises(RuntimeError, match='did not return HTML'):
        summarize(_transcript(tmp_path), tmp_path, agent_cmd="printf 'Execution error'")
    assert not (tmp_path / 'summary.html').exists()


def test_summarize_regenerates_invalid_cached_summary(tmp_path: Path):
    # a stale broken summary (e.g. "Execution error") must not be treated as cached
    (tmp_path / 'summary.html').write_text('Execution error')
    out = summarize(_transcript(tmp_path), tmp_path, agent_cmd="printf '<!DOCTYPE html><html></html>'")
    assert out.read_text().lower().startswith('<!doctype html')


def test_summarize_times_out(tmp_path: Path):
    with pytest.raises(RuntimeError, match='timed out'):
        summarize(_transcript(tmp_path), tmp_path, agent_cmd='sleep 5', timeout=0.3)
    assert not (tmp_path / 'summary.html').exists()


def test_summarize_strips_chatty_preamble(tmp_path: Path):
    # the model sometimes prepends prose / appends commentary around the page
    out = summarize(
        _transcript(tmp_path),
        tmp_path,
        agent_cmd="printf 'Sure, here it is:\\n\\n<!DOCTYPE html><html></html>\\n\\nHope that helps!'",
    )
    saved = out.read_text()
    assert saved.lower().startswith('<!doctype html')
    assert saved.lower().endswith('</html>')


def test_pipeline_extracts_claims_after_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from video_summarizer import pipeline

    run_dir = tmp_path / 'vid'
    run_dir.mkdir()
    calls: list[str] = []
    monkeypatch.setattr(pipeline, 'download_audio', lambda url, root, **kw: run_dir / 'audio.mp3')
    monkeypatch.setattr(pipeline, 'transcribe', lambda audio, rd, **kw: _transcript(rd))
    monkeypatch.setattr(pipeline, 'summarize', lambda t, rd, **kw: calls.append('summary') or rd / 'summary.html')
    monkeypatch.setattr(pipeline, 'extract_claims_safe', lambda rd, **kw: calls.append('claims') or None)
    out = pipeline.process('http://x', tmp_path)
    assert out == run_dir / 'summary.html'
    assert calls == ['summary', 'claims']


def test_pipeline_skips_claims_when_transcript_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from video_summarizer import pipeline

    run_dir = tmp_path / 'vid'
    run_dir.mkdir()
    monkeypatch.setattr(pipeline, 'download_audio', lambda url, root, **kw: run_dir / 'audio.mp3')
    monkeypatch.setattr(pipeline, 'transcribe', lambda audio, rd, **kw: _transcript(rd))
    monkeypatch.setattr(pipeline, 'extract_claims_safe', lambda rd, **kw: pytest.fail('must not run'))
    assert pipeline.process('http://x', tmp_path, transcript_only=True) == run_dir / 'transcript.txt'
