"""Claims stage: a small `claude -p` call over the transcript (+ summary when
present) that writes claims.json next to summary.html - 5-10 key claims tagged
news|evergreen plus references. Read by the knowledge-base rebuild (kb.py).

`vsum-claims backfill` generates it for existing run dirs; the pipeline calls
`extract_claims_safe` after every summary so a failure never fails the run.
"""

import argparse
import json
import logging
import os
import re
import shlex
import sys
from pathlib import Path

from video_summarizer._run import run
from video_summarizer.summarize import DEFAULT_AGENT_CMD, SUMMARY_HTML


log = logging.getLogger(__name__)

CLAIMS_JSON = 'claims.json'
TRANSCRIPT_TXT = 'transcript.txt'
PROMPT_PATH = Path(__file__).parent / 'claims_prompt.md'
DEFAULT_TIMEOUT = 300
# Long transcripts are cut in the middle: the opening states the thesis and the
# ending the conclusions; the summary (when present) covers the rest.
MAX_TRANSCRIPT_CHARS = 40_000
MAX_SUMMARY_CHARS = 20_000
MAX_CLAIMS = 12
MAX_REFERENCES = 20
CLAIM_KINDS = frozenset({'news', 'evergreen'})
REFERENCE_KINDS = frozenset({'talk', 'person', 'paper', 'url', 'video'})
_TAG_RE = re.compile(r'<[^>]+>')


def trim_transcript(text: str, limit: int = MAX_TRANSCRIPT_CHARS) -> str:
    """Keep the head and tail of an over-long transcript, marking the cut."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f'{text[:half]}\n[... transcript trimmed ...]\n{text[-half:]}'


def _summary_text(run_dir: Path) -> str:
    summary = run_dir / SUMMARY_HTML
    if not summary.is_file():
        return ''
    text = _TAG_RE.sub(' ', summary.read_text())
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n', text).strip()
    return text[:MAX_SUMMARY_CHARS]


def _clean_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ''


def normalize(raw: object) -> dict | None:
    """Coerce the agent's JSON into the documented shape, dropping malformed
    entries and capping counts. None if nothing usable is left."""
    if not isinstance(raw, dict) or not isinstance(raw.get('claims'), list):
        return None
    claims = []
    for item in raw['claims']:
        if not isinstance(item, dict):
            continue
        text = _clean_str(item.get('text'))
        kind = item.get('kind')
        if text and kind in CLAIM_KINDS:
            claims.append({'text': text, 'kind': kind})
    if not claims:
        return None
    references = []
    refs = raw.get('references')
    for item in refs if isinstance(refs, list) else []:
        if not isinstance(item, dict):
            continue
        text = _clean_str(item.get('text'))
        kind = item.get('kind')
        if text and kind in REFERENCE_KINDS:
            references.append({'kind': kind, 'text': text, 'url': _clean_str(item.get('url')) or None})
    return {
        'claims': claims[:MAX_CLAIMS],
        'references': references[:MAX_REFERENCES],
        'lang': _clean_str(raw.get('lang')).lower(),
    }


def extract_claims(
    run_dir: Path,
    agent_cmd: str = DEFAULT_AGENT_CMD,
    force: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> Path:
    """Write run_dir/claims.json from transcript.txt (+ summary.html). Raises on
    failure; the file is only ever replaced atomically with validated content."""
    target = run_dir / CLAIMS_JSON
    if target.is_file() and not force:
        log.info('Claims cached: %s', target)
        return target
    transcript = run_dir / TRANSCRIPT_TXT
    if not transcript.is_file():
        raise RuntimeError(f'no {TRANSCRIPT_TXT} in {run_dir}')

    # claude writes into a scratch file; the real name only appears once validated.
    scratch = run_dir / f'{CLAIMS_JSON}.tmp'
    scratch.unlink(missing_ok=True)
    parts = [PROMPT_PATH.read_text(), f'\nTarget file: {scratch.resolve()}\n']
    summary = _summary_text(run_dir)
    if summary:
        parts.append(f'\n## Summary\n\n{summary}\n')
    parts.append(f'\n## Transcript\n\n{trim_transcript(transcript.read_text())}\n')
    log.info('Extracting claims for %s', run_dir.name)
    try:
        result = run(shlex.split(agent_cmd), stdin=''.join(parts), timeout=timeout)
        if not scratch.is_file():
            raise RuntimeError(f'claims agent did not write {scratch}: {result.stdout[:300]!r} {result.stderr[:300]!r}')
        try:
            raw = json.loads(scratch.read_text())
        except json.JSONDecodeError as exc:
            raise RuntimeError(f'claims agent output is not valid JSON: {exc}') from exc
        data = normalize(raw)
        if data is None:
            raise RuntimeError('claims agent returned no valid claims')
        scratch.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    log.info('Wrote %d claims → %s', len(data['claims']), target)
    return target


def extract_claims_safe(run_dir: Path, **kwargs: object) -> Path | None:
    """extract_claims that logs instead of raising — the summary is done by the
    time this runs and must not be failed by a flaky side product."""
    try:
        return extract_claims(run_dir, **kwargs)
    except Exception:
        log.exception('claims extraction failed for %s (continuing)', run_dir)
        return None


def backfill(out_root: Path, limit: int | None = None, force: bool = False, **kwargs: object) -> list[Path]:
    """Generate claims.json for every run dir under out_root (any depth) that has
    a transcript but no claims, newest transcript first. Returns what was written."""
    # out/feedback/audio/<uuid>/transcript.txt are voice notes, not videos
    dirs = [t.parent for t in out_root.rglob(TRANSCRIPT_TXT) if 'feedback' not in t.relative_to(out_root).parts]
    if not force:
        dirs = [d for d in dirs if not (d / CLAIMS_JSON).is_file()]
    dirs.sort(key=lambda d: (d / TRANSCRIPT_TXT).stat().st_mtime, reverse=True)
    if limit is not None:
        dirs = dirs[:limit]
    log.info('Backfilling claims for %d run dir(s)', len(dirs))
    done = []
    for d in dirs:
        path = extract_claims_safe(d, force=force, **kwargs)
        if path:
            done.append(path)
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog='vsum-claims', description='Extract key claims (claims.json) from summarized runs'
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    bf = sub.add_parser('backfill', help='write claims.json for run dirs that have a transcript but no claims')
    bf.add_argument('--out', type=Path, default=Path('out'), help='output root to scan (default: out)')
    bf.add_argument('--limit', type=int, default=None, help='process at most N run dirs (newest first)')
    bf.add_argument('--force', action='store_true', help='regenerate even where claims.json exists')
    bf.add_argument('--agent-cmd', default=DEFAULT_AGENT_CMD, help='command used to run the extraction')
    bf.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='per-run agent timeout in seconds')
    show = sub.add_parser('show', help='print claims.json of a run dir')
    show.add_argument('run_dir', type=Path)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')

    if args.cmd == 'show':
        path = args.run_dir / CLAIMS_JSON
        if not path.is_file():
            print(f'no {CLAIMS_JSON} in {args.run_dir}', file=sys.stderr)
            return 1
        data = json.loads(path.read_text())
        print(f'lang: {data.get("lang") or "?"}')
        for c in data.get('claims', []):
            print(f'- [{c["kind"]}] {c["text"]}')
        refs = data.get('references', [])
        if refs:
            print('references:')
            for r in refs:
                print(f'- {r["kind"]}: {r["text"]}' + (f' → {r["url"]}' if r.get('url') else ''))
        return 0

    done = backfill(args.out, limit=args.limit, force=args.force, agent_cmd=args.agent_cmd, timeout=args.timeout)
    print(f'wrote {len(done)} claims file(s)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
