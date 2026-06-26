"""Summarize stage: feed the transcript to an agent and write summary.html."""

import logging
import shlex
from pathlib import Path

from video_summarizer._run import run


log = logging.getLogger(__name__)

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
        log.info('Summary cached: %s', summary)
        return summary

    log.info('Summarizing %s with %r', transcript.name, agent_cmd)
    stdin = f'{PROMPT_PATH.read_text()}\n\n{transcript.read_text()}'
    result = run(shlex.split(agent_cmd), stdin=stdin)
    html = _strip_fences(result.stdout)

    # The agent may exit 0 yet print an error (e.g. claude's "Execution error") or
    # plain prose instead of a page. Refuse to save that as a summary.
    lowered = html.lower()
    if '<html' not in lowered and '<!doctype html' not in lowered:
        detail = f'summarizer {agent_cmd!r} did not return HTML.\n  stdout: {html[:300]!r}'
        stderr = result.stderr.strip()
        if stderr:
            detail += f'\n  stderr: {stderr[:300]!r}'
        raise RuntimeError(detail)

    summary.write_text(html)
    log.info('Wrote summary → %s', summary)
    return summary
