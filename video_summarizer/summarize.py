"""Summarize stage: feed the transcript to an agent and write summary.html."""

import logging
import shlex
from pathlib import Path

from video_summarizer._run import run


log = logging.getLogger(__name__)

DEFAULT_AGENT_CMD = 'claude -p'
# Cap the summarizer so a hung agent fails (and stays retryable) instead of
# leaving a job stuck forever. ~2x the slowest observed claude -p run.
DEFAULT_AGENT_TIMEOUT = 600

PROMPT_PATH = Path(__file__).parent / 'prompt.md'
SUMMARY_HTML = 'summary.html'


def looks_like_html(text: str) -> bool:
    """Cheap check that the text is an HTML document, not prose or an error."""
    lower = text.lower()
    return '<html' in lower or '<!doctype html' in lower


def _extract_html(text: str) -> str:
    """Pull the HTML document out of the agent's stdout, discarding anything
    around it: a code fence, a chatty preamble ("here it is:"), or trailing
    commentary. Returns '' if no HTML document is present."""
    lower = text.lower()
    start = lower.find('<!doctype html')
    if start == -1:
        start = lower.find('<html')
    if start == -1:
        return ''
    end = lower.rfind('</html>')
    end = end + len('</html>') if end != -1 else len(text)
    return text[start:end].strip()


def summarize(
    transcript: Path,
    run_dir: Path,
    agent_cmd: str = DEFAULT_AGENT_CMD,
    force: bool = False,
    timeout: float = DEFAULT_AGENT_TIMEOUT,
) -> Path:
    """Summarize `transcript` into run_dir/summary.html.

    The summarizer is swappable: `agent_cmd` receives the prompt + transcript on
    stdin and must print the HTML to stdout. Defaults to `claude -p`. Skips work
    if a valid summary already exists, unless `force` is set. `timeout` (seconds)
    bounds the agent so a hung run fails cleanly.
    """
    summary = run_dir / SUMMARY_HTML
    if summary.exists() and not force:
        if looks_like_html(summary.read_text()):
            log.info('Summary cached: %s', summary)
            return summary
        log.info('Cached summary is not valid HTML — regenerating: %s', summary)

    log.info('Summarizing %s with %r', transcript.name, agent_cmd)
    stdin = f'{PROMPT_PATH.read_text()}\n\n{transcript.read_text()}'
    result = run(shlex.split(agent_cmd), stdin=stdin, timeout=timeout)
    html = _extract_html(result.stdout)

    # The agent may exit 0 yet print an error (e.g. claude's "Execution error") or
    # plain prose instead of a page. Refuse to save that as a summary.
    if not html:
        detail = f'summarizer {agent_cmd!r} did not return HTML.\n  stdout: {result.stdout[:300]!r}'
        stderr = result.stderr.strip()
        if stderr:
            detail += f'\n  stderr: {stderr[:300]!r}'
        raise RuntimeError(detail)

    summary.write_text(html)
    log.info('Wrote summary → %s', summary)
    return summary
