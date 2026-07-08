"""Summarize stage: feed the transcript to an agent and write summary.html."""

import logging
import shlex
from pathlib import Path

from video_summarizer._run import run


log = logging.getLogger(__name__)

# Headless claude runs as a full agent: without these flags it loads the user's
# global hooks/skills and sometimes tries tools it has no permission for, ending
# the turn with a bare "Execution error" on stdout. Restrict it to exactly one
# tool — Write, pre-approved — so it saves the page itself; --setting-sources ""
# keeps user/project config out of the session. (Path-scoped rules like
# "Write(out/**)" are not honored by --allowedTools as of claude 2.1.204.)
DEFAULT_AGENT_CMD = 'claude -p --setting-sources "" --tools Write --allowedTools Write'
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

    The summarizer is swappable: `agent_cmd` receives the prompt (including the
    target file path) + transcript on stdin and either writes the target file
    itself (the default claude command does, via its Write tool) or prints the
    HTML to stdout. Skips work if a valid summary already exists, unless `force`
    is set. `timeout` (seconds) bounds the agent so a hung run fails cleanly.
    """
    summary = run_dir / SUMMARY_HTML
    if summary.exists() and not force:
        if looks_like_html(summary.read_text()):
            log.info('Summary cached: %s', summary)
            return summary
        log.info('Cached summary is not valid HTML — regenerating: %s', summary)

    log.info('Summarizing %s with %r', transcript.name, agent_cmd)
    # Drop any stale summary so a leftover file can't be mistaken for the
    # agent's fresh output below.
    summary.unlink(missing_ok=True)
    stdin = f'{PROMPT_PATH.read_text()}\nTarget file: {summary.resolve()}\n\n{transcript.read_text()}'
    result = run(shlex.split(agent_cmd), stdin=stdin, timeout=timeout)

    if summary.is_file() and looks_like_html(summary.read_text()):
        log.info('Agent wrote summary → %s', summary)
        return summary

    # Fallback: the agent printed the page to stdout instead of writing the file.
    html = _extract_html(result.stdout)

    # The agent may exit 0 yet print an error (e.g. claude's "Execution error") or
    # plain prose instead of a page. Refuse to save that as a summary.
    if not html:
        summary.unlink(missing_ok=True)  # whatever it wrote, it isn't a summary
        detail = f'summarizer {agent_cmd!r} did not return HTML.\n  stdout: {result.stdout[:300]!r}'
        stderr = result.stderr.strip()
        if stderr:
            detail += f'\n  stderr: {stderr[:300]!r}'
        raise RuntimeError(detail)

    summary.write_text(html)
    log.info('Wrote summary → %s', summary)
    return summary
