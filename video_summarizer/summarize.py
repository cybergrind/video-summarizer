"""Summarize stage: feed the transcript to an agent and write summary.html."""

import shlex
from pathlib import Path

from video_summarizer._run import run


DEFAULT_AGENT_CMD = 'claude -p'

PROMPT_PATH = Path(__file__).parent / 'prompt.md'
SUMMARY_HTML = 'summary.html'


def _strip_fences(text: str) -> str:
    """Drop a leading ```html / ``` fence and its closing ``` if the model wrapped
    its output, despite the prompt asking for raw HTML."""
    text = text.strip()
    if text.startswith('```'):
        lines = text.splitlines()
        lines = lines[1:]  # opening fence (``` or ```html)
        if lines and lines[-1].strip() == '```':
            lines = lines[:-1]
        text = '\n'.join(lines).strip()
    return text


def summarize(transcript: Path, run_dir: Path, agent_cmd: str = DEFAULT_AGENT_CMD, force: bool = False) -> Path:
    """Summarize `transcript` into run_dir/summary.html.

    The summarizer is swappable: `agent_cmd` receives the prompt + transcript on
    stdin and must print the HTML to stdout. Defaults to `claude -p`. Skips work
    if the summary already exists, unless `force` is set.
    """
    summary = run_dir / SUMMARY_HTML
    if summary.exists() and not force:
        return summary

    stdin = f'{PROMPT_PATH.read_text()}\n\n{transcript.read_text()}'
    html = _strip_fences(run(shlex.split(agent_cmd), stdin=stdin).stdout)
    if not html:
        raise RuntimeError(f'summarizer {agent_cmd!r} produced no output')

    summary.write_text(html)
    return summary
