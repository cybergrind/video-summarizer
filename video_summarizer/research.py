"""Research agents: turn the vault into questions, hand one brief to several CLI agents
(claude, pi/Kimi K3, codex), resolve their answers to video ids and write research notes.

    uv run vsum-research questions                       # dry-run: what would be researched
    uv run vsum-research run --questions 2 --agents claude,pi,codex

Every agent gets research_prompts/brief.md and must write
  {"candidates": [{"url", "title", "why", "evidence_urls": [...], "confidence": 0-1}]}
to its target file. Results land in out/kb/research/<date>-<slug>.md (human) + .json (for the
curator, see recommend.research_candidates). Asks get an `ask_done` event once researched.
"""

import argparse
import contextlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from video_summarizer.download import DEFAULT_COOKIES_FROM_BROWSER, _probe
from video_summarizer.feedback import append_events, disputed_ids, effective_state, load_events, parse_ts
from video_summarizer.jobs import JobBusy, job_lock
from video_summarizer.kb import KB_DIR, context, slugify
from video_summarizer.sources import frontmatter, vault_exposure


log = logging.getLogger(__name__)

PROMPTS = Path(__file__).parent / 'research_prompts'
RESEARCH_DIR = 'research'
DEFAULT_AGENTS = ('claude', 'pi', 'codex')
AGENTS_ENV = 'VSUM_RESEARCH_AGENTS'  # comma-separated default for --agents (e.g. set per deployment in compose)
DEFAULT_TIMEOUT = 900
MAX_CANDIDATES = 8
MAX_EXPOSURE_IDS = 400
TOPIC_RECENT_DAYS = 30
GAP_EVERY_DAYS = 14
REF_KINDS = frozenset({'talk', 'video', 'paper'})
YT_ID_RE = re.compile(r'(?:youtu\.be/|[?&]v=|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])')


@dataclass
class Question:
    kind: str  # ask|topic|reference|gap
    slug: str
    text: str
    topics: list[str] = field(default_factory=list)
    ask_id: str | None = None
    ref: str | None = None


@dataclass
class AgentResult:
    name: str
    ok: bool
    seconds: float
    candidates: list[dict] = field(default_factory=list)
    error: str | None = None


# --- questions ---------------------------------------------------------------------------------


def _title_line(path: Path) -> str:
    for line in path.read_text().splitlines():
        if line.startswith('# '):
            return line[2:].strip()
    return path.stem


def _researched(vault: Path) -> tuple[set[str], set[str], date | None]:
    """(ask ids, reference texts, date of the last gap check) already covered by research notes."""
    asks, refs, last_gap = set(), set(), None
    for p in (vault / RESEARCH_DIR).glob('*.md'):
        fm = frontmatter(p)
        if fm.get('ask'):
            asks.add(fm['ask'])
        if fm.get('ref'):
            refs.add(fm['ref'])
        if fm.get('kind') == 'gap' and fm.get('date'):
            d = date.fromisoformat(fm['date'])
            last_gap = d if last_gap is None or d > last_gap else last_gap
    return asks, refs, last_gap


def _claims_references(out_root: Path) -> list[tuple[dict, dict]]:
    """(reference, video frontmatter-ish dict) for every talk/video/paper reference in claims.json files."""
    out = []
    for claims in sorted(out_root.glob('**/claims.json')):
        if KB_DIR in claims.relative_to(out_root).parts:
            continue
        try:
            data = json.loads(claims.read_text())
            meta = json.loads((claims.parent / 'meta.json').read_text())
        except json.JSONDecodeError, OSError:
            continue
        if not isinstance(data, dict) or not isinstance(meta, dict):
            continue
        for ref in data.get('references', []):
            if isinstance(ref, dict) and ref.get('kind') in REF_KINDS and ref.get('text'):
                out.append((ref, meta))
    return out


def form_questions(vault: Path, out_root: Path | None = None, today: date | None = None) -> list[Question]:
    """Open asks, then rising/recently consumed topics, then unresolved references, then a gap check
    (at most once per GAP_EVERY_DAYS)."""
    today = today or datetime.now(UTC).date()
    done_asks, done_refs, last_gap = _researched(vault)
    qs: list[Question] = []

    for p in sorted((vault / 'asks').glob('*.md')):
        fm = frontmatter(p)
        if fm.get('status') == 'done' or not fm.get('id'):
            continue
        if fm['id'] in done_asks and fm.get('status') != 'reopened':
            continue
        text = _title_line(p)
        qs.append(Question('ask', p.stem, text, topics=[], ask_id=fm['id']))

    cutoff = (today - timedelta(days=TOPIC_RECENT_DAYS)).isoformat()
    topic_slugs = []
    for p in sorted((vault / 'topics').glob('*.md')):
        fm = frontmatter(p)
        last = fm.get('last_consumed')
        if fm.get('trend') == 'rising' or (last and last >= cutoff):
            name = fm.get('name') or p.stem
            since = f' since {last}' if last else ' recently'
            level = f" The listener's level here: {fm['level']}." if fm.get('level') else ''
            qs.append(Question('topic', p.stem, f"What's new and worth watching in {name}{since}?{level}", [p.stem]))
            topic_slugs.append(p.stem)

    if out_root is not None:
        seen: set[str] = set()
        for ref, meta in _claims_references(out_root):
            text = ref['text']
            if text in done_refs or text in seen:
                continue
            seen.add(text)
            vid = meta.get('id') or ''
            where = f' (referenced in [[videos/{vid}]] "{meta.get("title") or vid}")' if vid else ''
            vfm = frontmatter(vault / 'videos' / f'{vid}.md') if vid else {}
            topics = [t.strip() for t in vfm.get('topics', '').strip('[]').split(',') if t.strip()]
            qs.append(
                Question(
                    'reference',
                    f'ref-{slugify(text)[:50]}',
                    f'Find the video of the {ref["kind"]} "{text}"{where}.',
                    topics,
                    ref=text,
                )
            )

    if last_gap is None or (today - last_gap).days >= GAP_EVERY_DAYS:
        slugs = topic_slugs or [p.stem for p in sorted((vault / 'topics').glob('*.md'))][:5]
        if slugs:
            names = ', '.join(f'[[topics/{s}]]' for s in slugs[:5])
            qs.append(
                Question(
                    'gap',
                    f'gap-{today.isoformat()}',
                    f'Canonical, widely recommended talks or deep-dives on {names} that the listener has not seen yet.',
                    slugs[:5],
                )
            )
    return qs


# --- brief + agents ----------------------------------------------------------------------------


def disputed(out_root: Path) -> set[str]:
    """Videos whose latest finished/skip/dispute event is a dispute (feedback.disputed_ids); they
    override every exposure source (events, vault notes, local meta.json, YT history/library)."""
    with contextlib.suppress(json.JSONDecodeError, OSError):
        return disputed_ids(load_events(out_root))
    return set()


def exposure_ids(out_root: Path) -> set[str]:
    """Everything presented already: vault exposure + every event-touched video + every local
    meta.json — minus currently disputed videos (one fold, feedback.effective_state)."""
    ids = vault_exposure(out_root / KB_DIR)
    disputed_now: set[str] = set()
    with contextlib.suppress(json.JSONDecodeError, OSError):
        state = effective_state(load_events(out_root))
        ids |= set(state)
        disputed_now = {v for v, st in state.items() if st.disputed}
    for meta in out_root.glob('**/meta.json'):
        if KB_DIR in meta.relative_to(out_root).parts:
            continue
        try:
            vid = json.loads(meta.read_text()).get('id')
        except json.JSONDecodeError, OSError, AttributeError:
            continue
        if isinstance(vid, str):
            ids.add(vid)
    return ids - disputed_now


def build_brief(out_root: Path, q: Question, exposure: set[str], target: Path, budget_chars: int = 12_000) -> str:
    ctx = context(out_root, 'rank', q.topics, budget_chars) or '(empty knowledge base)'
    exposed = ', '.join(sorted(exposure)[:MAX_EXPOSURE_IDS]) or '(none)'
    return (
        (PROMPTS / 'brief.md')
        .read_text()
        .format(question=q.text, context=ctx, exposure=exposed, max_candidates=MAX_CANDIDATES, target=target.resolve())
    )


def _pi_bin() -> str:
    # The pi launcher is machine-specific; point VSUM_PI_BIN at it, otherwise `pi` from PATH.
    return os.environ.get('VSUM_PI_BIN') or 'pi'


def in_container() -> bool:
    """True inside the Docker image (Dockerfile sets VSUM_IN_CONTAINER=1); /.dockerenv is the fallback signal."""
    return os.environ.get('VSUM_IN_CONTAINER') == '1' or Path('/.dockerenv').exists()


def codex_sandbox() -> str:
    """codex `-s` mode. In the container: danger-full-access (no bwrap) because the workspace-write sandbox
    needs user namespaces, which Docker's default seccomp profile denies ("bwrap: No permissions to create
    new namespace"); the agent only writes its own JSON into workdir and the container is the sandbox.
    On the host: workspace-write, so the agent stays confined to workdir."""
    return 'danger-full-access' if in_container() else 'workspace-write'


def agent_command(name: str, target: Path, workdir: Path) -> tuple[list[str], bool]:
    """(argv, brief_on_stdin). pi takes the brief as its message argument (appended by the runner)."""
    if name == 'claude':
        return shlex.split(
            'claude -p --setting-sources "" --tools Write,WebSearch,WebFetch --allowedTools Write,WebSearch,WebFetch'
        ), True
    if name == 'pi':
        return [
            _pi_bin(),
            '--provider',
            'kimi-coding',
            '--model',
            'k3',
            '-p',
            '--no-session',
            '--no-extensions',
            '--no-skills',
            '--no-prompt-templates',
            '--no-context-files',
            '--tools',
            'bash,write',
        ], False
    if name == 'codex':
        return [
            'codex',
            'exec',
            '--skip-git-repo-check',
            '--ephemeral',
            # see codex_sandbox(): danger-full-access only inside the container, workspace-write on the host
            '-s',
            codex_sandbox(),
            '-C',
            str(workdir),
            '-c',
            'tools.web_search=true',
            '-o',
            str(workdir / f'{name}-last.txt'),
            '-',
        ], True
    raise ValueError(f'unknown agent {name!r} (known: {", ".join(DEFAULT_AGENTS)})')


RUNNER_HINTS = {
    'claude': 'install the claude CLI (curl -fsSL https://claude.ai/install.sh | bash) and mount ~/.claude in Docker',
    'pi': 'npm i -g @earendil-works/pi-coding-agent or set VSUM_PI_BIN to a launcher; KIMI_API_KEY must be exported',
    'codex': 'npm i -g @openai/codex and mount ~/.codex (auth) in Docker; '
    'runs with -s danger-full-access (no bwrap) inside the container, -s workspace-write on the host',
}


def missing_runners(agents: list[str]) -> list[str]:
    """Requested agents whose CLI binary is not on PATH. One WARNING per missing runner, with the fix hint,
    so a multi-agent run silently degrading to fewer agents is visible in the job log."""
    missing = []
    for name in agents:
        try:
            exe = agent_command(name, Path('x.json'), Path('.'))[0][0]
        except ValueError:
            continue
        if shutil.which(exe) is None:
            log.warning(
                'agent %s: runner %r not found on PATH, it will fail (%s)', name, exe, RUNNER_HINTS.get(name, '')
            )
            missing.append(name)
        elif name == 'pi' and not os.environ.get('KIMI_API_KEY'):
            log.warning('agent pi: KIMI_API_KEY is not set (export it, e.g. via .envrc or the compose environment)')
    return missing


def parse_output(text: str) -> list[dict]:
    """The agent's JSON object (tolerating prose/code fences around it) -> validated candidate dicts."""
    text = text.strip()
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end < start:
        raise ValueError('no JSON object in output')
    data = json.loads(text[start : end + 1])
    rows = data.get('candidates') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError('JSON has no "candidates" list')
    out = []
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get('url'), str) or not r['url'].strip():
            continue
        conf = r.get('confidence')
        out.append(
            {
                'url': r['url'].strip(),
                'title': str(r.get('title') or '').strip() or r['url'].strip(),
                'why': str(r.get('why') or '').strip(),
                'evidence_urls': [u for u in r.get('evidence_urls') or [] if isinstance(u, str) and u.strip()],
                'confidence': max(0.0, min(1.0, float(conf))) if isinstance(conf, int | float) else None,
            }
        )
    return out


def run_cli_agent(
    name: str,
    brief: str,
    target: Path,
    timeout: float = DEFAULT_TIMEOUT,
    parse: Callable[[str], object] = parse_output,
) -> None:
    """Run one CLI agent on the brief; it must leave JSON in `target` (or, failing that, print it, in
    which case `parse` validates the printed text and its result is written to `target`)."""
    workdir = target.parent.resolve()
    argv, on_stdin = agent_command(name, target.resolve(), workdir)
    if not on_stdin:
        argv.append(brief)
    env = {**os.environ, 'NO_COLOR': '1'}
    res = subprocess.run(
        argv,
        input=brief if on_stdin else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=workdir,
        env=env,
        check=False,
    )
    if target.is_file():
        return
    last = workdir / f'{name}-last.txt'
    for text in (last.read_text() if last.is_file() else '', res.stdout):
        try:
            data = parse(text)
        except ValueError, json.JSONDecodeError:
            continue
        target.write_text(json.dumps(data if isinstance(data, dict) else {'candidates': data}, ensure_ascii=False))
        return
    raise RuntimeError(f'{name} exited {res.returncode} without writing {target.name}: {res.stderr.strip()[-300:]!r}')


Runner = Callable[[str, Path], None]


def run_agent(name: str, brief: str, target: Path, runner: Runner) -> AgentResult:
    t0 = time.monotonic()
    target.unlink(missing_ok=True)
    try:
        runner(brief, target)
        rows = parse_output(target.read_text())
    except Exception as exc:
        log.warning('agent %s failed: %s', name, exc)
        return AgentResult(name, False, time.monotonic() - t0, error=f'{type(exc).__name__}: {exc}')
    log.info('agent %s: %d candidates in %.0fs', name, len(rows), time.monotonic() - t0)
    return AgentResult(name, True, time.monotonic() - t0, rows)


# --- resolve + note ----------------------------------------------------------------------------


def video_id(url: str, probe: Callable[[str], str | None] | None = None) -> str | None:
    """YouTube id from the URL shape; other pages go through the yt-dlp probe (best effort)."""
    m = YT_ID_RE.search(url)
    if m:
        return m.group(1)
    if probe is None:
        return None
    try:
        return probe(url) or None
    except Exception as exc:
        log.info('probe failed for %s: %s', url, exc)
        return None


def _yt_probe(url: str) -> str | None:
    return _probe(url, DEFAULT_COOKIES_FROM_BROWSER)[0]


def merge_results(
    results: list[AgentResult], exposure: set[str], probe: Callable[[str], str | None] | None
) -> list[dict]:
    """One row per resolved video id across agents: agents/evidence accumulate; exposed ids drop."""
    by_id: dict[str, dict] = {}
    for res in results:
        for c in res.candidates:
            vid = video_id(c['url'], probe)
            if not vid or vid in exposure:
                continue
            row = by_id.setdefault(
                vid,
                {
                    'id': vid,
                    'url': f'https://www.youtube.com/watch?v={vid}' if YT_ID_RE.search(c['url']) else c['url'],
                    'title': c['title'],
                    'why': c['why'],
                    'evidence_urls': [],
                    'agents': [],
                    'confidence': c['confidence'],
                },
            )
            if res.name not in row['agents']:
                row['agents'].append(res.name)
            row['evidence_urls'] += [u for u in c['evidence_urls'] if u not in row['evidence_urls']]
            if c['confidence'] is not None:
                row['confidence'] = max(row['confidence'] or 0.0, c['confidence'])
            if len(c['why']) > len(row['why']):
                row['why'] = c['why']
    return sorted(by_id.values(), key=lambda r: (-len(r['agents']), -(r['confidence'] or 0.0), r['id']))


def _fm_value(value: object) -> str:
    if isinstance(value, list):
        return '[' + ', '.join(str(v) for v in value) + ']'
    if isinstance(value, str) and (':' in value or value[:1] in '"[-#'):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _line(r: dict) -> str:
    ev = ' '.join(f'[{i}]({u})' for i, u in enumerate(r['evidence_urls'], 1))
    conf = f'{r["confidence"]:.1f}' if r.get('confidence') is not None else '?'
    return f'- **{r["title"]}** — {r["url"]} (agents: {", ".join(r["agents"])}; confidence {conf})\n  {r["why"]}' + (
        f'\n  evidence: {ev}' if ev else ''
    )


def render_note(q: Question, results: list[AgentResult], merged: list[dict], day: date) -> str:
    agreed = [r for r in merged if len(r['agents']) >= 2]
    fm: list[tuple[str, object]] = [
        ('date', day.isoformat()),
        ('kind', q.kind),
        ('question', q.text),
        ('topics', q.topics),
        ('agents', [r.name for r in results if r.ok]),
        ('failed', [r.name for r in results if not r.ok]),
        ('candidates', len(merged)),
        ('agreed', len(agreed)),
    ]
    if q.ask_id:
        fm.append(('ask', q.ask_id))
        fm.append(('reason', f'ask:{q.slug}'))
    if q.ref:
        fm.append(('ref', q.ref))
    head = ['---', *(f'{k}: {_fm_value(v)}' for k, v in fm if v not in (None, [], '')), '---']
    body = [f'# {q.text}', '']
    if q.ask_id:
        body += [f'For ask [[asks/{q.slug}]] · picks are tagged `reason: ask:{q.slug}`', '']
    body += [f'## Agreed by {len(agreed)} agent(s)' if agreed else '## Agreed by 2+ agents', '']
    body += [_line(r) for r in agreed] or ['- _none_']
    body.append('')
    for res in results:
        if not res.ok:
            body += [f'## {res.name} — failed after {res.seconds:.0f}s', '', f'_{res.error}_', '']
            continue
        mine = [r for r in merged if res.name in r['agents']]
        body += [f'## {res.name} ({res.seconds:.0f}s, {len(res.candidates)} proposed, {len(mine)} kept)', '']
        body += [_line(r) for r in mine] or ['- _nothing new_']
        body.append('')
    return '\n'.join(head) + '\n' + '\n'.join(body).rstrip('\n') + '\n'


def run_question(
    out_root: Path,
    q: Question,
    agents: list[str],
    runners: dict[str, Runner],
    *,
    exposure: set[str] | None = None,
    probe: Callable[[str], str | None] | None = None,
    today: date | None = None,
) -> Path:
    """Brief every agent (in parallel), merge, write the note + JSON sidecar, emit ask_done for asks."""
    today = today or datetime.now(UTC).date()
    vault = out_root / KB_DIR
    rdir = vault / RESEARCH_DIR
    rdir.mkdir(parents=True, exist_ok=True)
    stem = f'{today.isoformat()}-{q.slug}'[:120]
    work = rdir / f'.{stem}'
    work.mkdir(exist_ok=True)
    exposure = exposure if exposure is not None else exposure_ids(out_root)
    runners_missing = missing_runners(agents)

    def one(name: str) -> AgentResult:
        target = work / f'{name}.json'
        return run_agent(name, build_brief(out_root, q, exposure, target), target, runners[name])

    with ThreadPoolExecutor(max_workers=max(1, len(agents))) as pool:
        results = list(pool.map(one, agents))
    merged = merge_results(results, exposure, probe)
    note = rdir / f'{stem}.md'
    note.write_text(render_note(q, results, merged, today))
    (rdir / f'{stem}.json').write_text(
        json.dumps(
            {
                'date': today.isoformat(),
                'kind': q.kind,
                'question': q.text,
                'reason': f'ask:{q.slug}' if q.ask_id else None,
                'candidates': merged,
                'agents': {r.name: {'ok': r.ok, 'seconds': round(r.seconds, 1), 'error': r.error} for r in results},
                'runners_missing': runners_missing,
            },
            ensure_ascii=False,
            indent=1,
        )
    )
    if q.ask_id:  # the ask closes either way: a note exists; `error` records that no agent answered
        error = None if any(r.ok for r in results) else 'agents-failed'
        _ask_done(out_root, q.ask_id, f'{RESEARCH_DIR}/{stem}', error=error)
    log.info('wrote %s (%d candidates, %d agreed)', note, len(merged), sum(len(r['agents']) >= 2 for r in merged))
    return note


def _ask_done(out_root: Path, ask_id: str, note: str, error: str | None = None) -> None:
    event = {
        'id': str(uuid.uuid4()),
        'ts': datetime.now(UTC).isoformat(timespec='seconds'),
        'video': None,
        'device': 'research',
        'type': 'ask_done',
        'ask': ask_id,
        'note': note,
    }
    if error:
        event['error'] = error
    append_events(out_root, [event])


def close_asks(out_root: Path, older_than_h: float | None = None, now: datetime | None = None) -> list[dict]:
    """Close open asks that research already answered (a note with `ask: <id>` in kb/research/) and,
    with `older_than_h`, asks older than that many hours (note `stale`). Returns the ask rows closed."""
    from video_summarizer.kb import asks as ask_rows

    now = now or datetime.now(UTC)
    notes: dict[str, str] = {}
    for p in sorted((out_root / KB_DIR / RESEARCH_DIR).glob('*.md')):
        fm = frontmatter(p)
        if fm.get('ask'):
            notes[fm['ask']] = f'{RESEARCH_DIR}/{p.stem}'
    events = load_events(out_root)
    closed = []
    for row in ask_rows(events):
        if row['status'] == 'done':
            continue
        asked = parse_ts(next((e.get('ts') for e in events if e.get('id') == row['id']), None))
        if row['id'] in notes:
            note = notes[row['id']]
        elif older_than_h is not None and asked is not None and now - asked > timedelta(hours=older_than_h):
            note = 'stale'
        else:
            continue
        _ask_done(out_root, row['id'], note)
        closed.append({**row, 'note': note})
    return closed


def configured_agents() -> list[str]:
    """Default agent set: VSUM_RESEARCH_AGENTS (comma-separated) when set, else every known agent."""
    raw = os.environ.get(AGENTS_ENV, '')
    return [a.strip() for a in raw.split(',') if a.strip()] or list(DEFAULT_AGENTS)


def default_runners(timeout: float = DEFAULT_TIMEOUT) -> dict[str, Runner]:
    return {name: (lambda brief, target, n=name: run_cli_agent(n, brief, target, timeout)) for name in DEFAULT_AGENTS}


# --- CLI ---------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """CLI entry: one research run at a time (lock shared with the web app's job runner)."""
    out = Path('out')
    for i, arg in enumerate(argv if argv is not None else sys.argv[1:]):
        if arg == '--out':
            out = Path((argv if argv is not None else sys.argv[1:])[i + 1])
        elif arg.startswith('--out='):
            out = Path(arg.split('=', 1)[1])
    try:
        with job_lock(out, 'research', block=False):
            return _main(argv)
    except JobBusy as exc:
        print(exc, file=sys.stderr)
        return 2


def _main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS: the subparser's copy must not override `--out` given before the subcommand.
    common.add_argument('--out', type=Path, default=argparse.SUPPRESS, help='output root (default: ./out)')
    ap = argparse.ArgumentParser(
        prog='vsum-research',
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('questions', help='list the questions a run would research', parents=[common])
    p_run = sub.add_parser('run', help='research the first N questions with the given agents', parents=[common])
    p_run.add_argument('--questions', type=int, default=3)
    p_run.add_argument(
        '--agents', default=','.join(configured_agents()), help=f'comma-separated (default: ${AGENTS_ENV} or all)'
    )
    p_run.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='per-agent seconds')
    p_close = sub.add_parser(
        'close-asks', help='ask_done for open asks that already have a research note (or are old)', parents=[common]
    )
    p_close.add_argument(
        '--older-than', type=float, default=None, metavar='H', help='also close asks older than H hours'
    )
    args = ap.parse_args(argv)
    args.out = getattr(args, 'out', Path('out'))
    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', datefmt='%H:%M:%S'
    )

    if args.cmd == 'close-asks':
        for row in close_asks(args.out, args.older_than):
            print(f'closed {row["id"]} ({row["note"]}): {row["text"]}')
        return 0
    vault = args.out / KB_DIR
    qs = form_questions(vault, args.out)
    if args.cmd == 'questions':
        for q in qs:
            print(f'{q.kind:9} {q.slug:50} {q.text}')
        if not qs:
            print('(no questions: no open asks, rising/recent topics or unresolved references)')
        return 0
    agents = [a.strip() for a in args.agents.split(',') if a.strip()]
    for a in agents:
        agent_command(a, Path('x.json'), Path('.'))  # fail early on unknown names
    runners = default_runners(args.timeout)
    for q in qs[: args.questions]:
        print(run_question(args.out, q, agents, runners, probe=_yt_probe))
    return 0


if __name__ == '__main__':
    sys.exit(main())
