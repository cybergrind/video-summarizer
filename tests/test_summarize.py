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


def test_summarize_rejects_non_html_output(tmp_path: Path):
    # mimics claude's "Execution error" landing on stdout with a zero exit code
    with pytest.raises(RuntimeError, match='did not return HTML'):
        summarize(_transcript(tmp_path), tmp_path, agent_cmd="printf 'Execution error'")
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
