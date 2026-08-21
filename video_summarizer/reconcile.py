"""KB reconciliation: one CLI agent reads a brief of the vault (topics, open asks, research notes)
and proposes housekeeping decisions; the validator applies only what checks out.

kb.rebuild() regenerates topics/channels/asks/videos/profile.md on every event batch, so results
live only in (a) `ask_done` events (device "reconcile") and (b) the overlay out/kb/reconcile.json
(topic aliases, topic summaries + research links, profile want_more/done_with) that rebuild
consumes. out/kb/reconcile.md is an append-only changelog: one `## <ISO ts> agent=<name>` block per
run that accepted or rejected something; nothing is written when nothing changed. Best effort: an
agent failure is a WARNING and exit 0, so a chained curate is never blocked.

    uv run vsum-kb reconcile [--agent claude] [--timeout 600]
"""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from video_summarizer.feedback import append_events, load_events, ordered_events
from video_summarizer.kb import (
    KB_DIR,
    OVERLAY_FILE,
    _frontmatter,
    _list_value,
    asks,
    load_overlay,
    rebuild,
    resolve_alias,
)
from video_summarizer.research import run_cli_agent


log = logging.getLogger(__name__)

PROMPTS = Path(__file__).parent / 'reconcile_prompts'
CHANGELOG = 'reconcile.md'
DEFAULT_AGENT = 'claude'
DEFAULT_TIMEOUT = 600
DEVICE = 'reconcile'
EMPTY_PROFILE: dict[str, list] = {'want_more': [], 'done_with': []}

Runner = Callable[[str, Path], None]


# --- brief -------------------------------------------------------------------------------------


def _topic_lines(kb: Path) -> list[str]:
    lines = []
    for path in sorted((kb / 'topics').glob('*.md')):
        text = path.read_text()
        fm = _frontmatter(text)
        liked = text.split('## Liked', 1)[-1].split('## ', 1)[0].count('\n- [[')
        disliked = text.split('## Disliked', 1)[-1].split('## ', 1)[0].count('\n- [[')
        n = text.split(' video(s)', 1)[0].rsplit('\n', 1)[-1] if ' video(s)' in text else '?'
        lines.append(
            f'- `{path.stem}` — {fm.get("name", path.stem)} · {n} videos · liked {liked}/disliked {disliked}'
            f' · last {fm.get("last_consumed", "never")}'
        )
    return lines


def _research_rows(kb: Path) -> list[dict]:
    rows = []
    for path in sorted((kb / 'research').glob('*.md')):
        fm = _frontmatter(path.read_text())
        rows.append(
            {
                'stem': path.stem,
                'kind': fm.get('kind', ''),
                'topics': _list_value(fm.get('topics', '')),
                'question': fm.get('question', '').strip('"'),
                'ask': fm.get('ask', ''),
            }
        )
    return rows


def build_brief(out_root: Path, target: Path) -> str:
    kb = out_root / KB_DIR
    overlay = load_overlay(out_root)
    open_asks = [a for a in asks(load_events(out_root)) if a['status'] != 'done']
    research = _research_rows(kb)
    profile = (kb / 'profile.md').read_text() if (kb / 'profile.md').is_file() else ''
    return (
        (PROMPTS / 'brief.md')
        .read_text()
        .format(
            topics='\n'.join(_topic_lines(kb)) or '- (none)',
            aliases='\n'.join(f'- {k} -> {v}' for k, v in sorted(overlay['aliases'].items())) or '- (none)',
            notes='\n'.join(
                f'- {slug}: {n["summary"]}' + (f' (research: {", ".join(n["research"])})' if n['research'] else '')
                for slug, n in sorted(overlay['topic_notes'].items())
            )
            or '- (none)',
            profile_overlay='\n'.join(
                f'- {key} {p["topic"]}: {p["why"]}'
                for key in ('want_more', 'done_with')
                for p in overlay['profile'][key]
            )
            or '- (none)',
            asks='\n'.join(f'- {a["id"]} · {a["date"]} · {a["text"]}' for a in open_asks) or '- (none)',
            research='\n'.join(
                f'- {r["stem"]} · {r["kind"]} · [{", ".join(r["topics"])}] · {r["question"]}'
                + (f' (ask {r["ask"]})' if r['ask'] else '')
                for r in research
            )
            or '- (none)',
            profile=profile.strip() or '(empty)',
            target=target.resolve(),
        )
    )


# --- decisions ---------------------------------------------------------------------------------


def _str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ''


def _rows(data: dict, key: str, *fields: str) -> list[dict]:
    out = []
    for r in data.get(key) or []:
        if isinstance(r, dict):
            out.append({f: _str(r.get(f)) for f in fields})
    return out


def parse_decisions(text: str) -> dict:
    """The agent's JSON object (tolerating prose/code fences around it) -> normalized decisions."""
    text = text.strip()
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end < start:
        raise ValueError('no JSON object in output')
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError('output is not a JSON object')
    notes = []
    for r in data.get('topic_notes') or []:
        if isinstance(r, dict):
            stems = [s.strip() for s in (r.get('research') or []) if isinstance(s, str) and s.strip()]
            notes.append({'topic': _str(r.get('topic')), 'summary': _str(r.get('summary')), 'research': stems})
    profile = data.get('profile') if isinstance(data.get('profile'), dict) else {}
    return {
        'merge_topics': _rows(data, 'merge_topics', 'from', 'into', 'why'),
        'close_asks': _rows(data, 'close_asks', 'id', 'why'),
        'topic_notes': notes,
        'profile': {k: _rows(profile, k, 'topic', 'why') for k in EMPTY_PROFILE},
    }


def validate(
    decisions: dict,
    topics: set[str],
    open_asks: set[str],
    done_asks: dict[str, str],
    research: set[str],
    overlay: dict,
) -> tuple[dict, list[str]]:
    """(accepted, rejected reasons). Decisions already in effect are silently dropped (idempotent
    re-runs log nothing); anything referring to an unknown slug/id/stem, a self-merge, a merge
    cycle, a re-merge or an ask closed by someone else is rejected with a reason."""
    aliases = dict(overlay['aliases'])
    known = topics | set(aliases)
    accepted: dict = {
        'merge_topics': [],
        'close_asks': [],
        'topic_notes': [],
        'profile': {k: [] for k in EMPTY_PROFILE},
    }
    rejected: list[str] = []

    merges = []
    for m in decisions['merge_topics']:
        label = f'merge {m["from"]} -> {m["into"]}'
        if aliases.get(m['from']) == m['into']:
            continue
        if m['from'] not in known or m['into'] not in known:
            rejected.append(f'{label}: unknown topic {m["from"] if m["from"] not in known else m["into"]!r}')
        elif m['from'] == m['into']:
            rejected.append(f'{label}: self-merge')
        elif m['from'] in aliases:
            rejected.append(f'{label}: {m["from"]} is already merged into {aliases[m["from"]]}')
        elif any(x['from'] == m['from'] for x in merges):
            rejected.append(f'{label}: {m["from"]} merged twice in one run')
        else:
            merges.append(m)
    proposed = {**aliases, **{m['from']: m['into'] for m in merges}}
    for m in merges:
        if resolve_alias(m['into'], proposed) == m['from'] or resolve_alias(m['into'], proposed) in {
            x['from'] for x in merges
        }:
            rejected.append(f'merge {m["from"]} -> {m["into"]}: cycle')
        else:
            accepted['merge_topics'].append(m)

    for c in decisions['close_asks']:
        if done_asks.get(c['id']) == DEVICE:
            continue
        if c['id'] in done_asks:
            rejected.append(f'close ask {c["id"]}: already done (by {done_asks[c["id"]]})')
        elif c['id'] not in open_asks:
            rejected.append(f'close ask {c["id"]}: unknown ask')
        else:
            accepted['close_asks'].append(c)

    effective = {**aliases, **{m['from']: m['into'] for m in accepted['merge_topics']}}
    live = {t for t in known if resolve_alias(t, effective) == t}
    for n in decisions['topic_notes']:
        current = overlay['topic_notes'].get(n['topic'])
        if current == {'summary': n['summary'], 'research': n['research']}:
            continue
        missing = [s for s in n['research'] if s not in research]
        if n['topic'] not in live:
            rejected.append(f'note {n["topic"]}: unknown topic')
        elif not n['summary']:
            rejected.append(f'note {n["topic"]}: empty summary')
        elif missing:
            rejected.append(f'note {n["topic"]}: unknown research note(s) {", ".join(missing)}')
        else:
            accepted['topic_notes'].append(n)

    want = {p['topic'] for p in decisions['profile']['want_more']}
    both = want & {p['topic'] for p in decisions['profile']['done_with']}
    for key in EMPTY_PROFILE:
        for p in decisions['profile'][key]:
            if p in overlay['profile'][key]:
                continue
            if p['topic'] not in live:
                rejected.append(f'{key} {p["topic"]}: unknown topic')
            elif p['topic'] in both:
                rejected.append(f'{key} {p["topic"]}: listed in both want_more and done_with')
            else:
                accepted['profile'][key].append(p)
    return accepted, rejected


def _has_any(accepted: dict) -> bool:
    return bool(
        accepted['merge_topics']
        or accepted['close_asks']
        or accepted['topic_notes']
        or any(accepted['profile'][k] for k in EMPTY_PROFILE)
    )


# --- apply -------------------------------------------------------------------------------------


def apply(out_root: Path, accepted: dict, agent: str, now: str) -> None:
    """Fold the accepted decisions into the overlay and the events log (never into rendered notes)."""
    kb = out_root / KB_DIR
    overlay = load_overlay(out_root)
    for m in accepted['merge_topics']:
        overlay['aliases'][m['from']] = m['into']
        overlay['topic_notes'].pop(m['from'], None)
        for key in EMPTY_PROFILE:
            overlay['profile'][key] = [p for p in overlay['profile'][key] if p['topic'] != m['from']]
    for n in accepted['topic_notes']:
        overlay['topic_notes'][n['topic']] = {'summary': n['summary'], 'research': n['research']}
    for key, other in (('want_more', 'done_with'), ('done_with', 'want_more')):
        for p in accepted['profile'][key]:
            overlay['profile'][other] = [q for q in overlay['profile'][other] if q['topic'] != p['topic']]
            overlay['profile'][key] = [q for q in overlay['profile'][key] if q['topic'] != p['topic']] + [p]
    overlay['updated'] = now
    overlay['agent'] = agent
    tmp = kb / f'{OVERLAY_FILE}.tmp'
    tmp.write_text(json.dumps(overlay, ensure_ascii=False, indent=1))
    tmp.replace(kb / OVERLAY_FILE)
    if accepted['close_asks']:
        append_events(
            out_root,
            [
                {
                    'id': f'reconcile-ask-done-{c["id"]}',
                    'ts': now,
                    'video': None,
                    'device': DEVICE,
                    'type': 'ask_done',
                    'ask': c['id'],
                    'note': c['why'],
                }
                for c in accepted['close_asks']
            ],
        )


def changelog_block(accepted: dict, rejected: list[str], agent: str, now: str, ask_texts: dict[str, str]) -> str:
    lines = [f'## {now} agent={agent}']
    for m in accepted['merge_topics']:
        lines.append(f'- merged {m["from"]} -> {m["into"]}: {m["why"]}')
    for c in accepted['close_asks']:
        lines.append(f'- closed ask {c["id"]} ("{ask_texts.get(c["id"], "")}"): {c["why"]}')
    for n in accepted['topic_notes']:
        research = f' (research: {", ".join(n["research"])})' if n['research'] else ''
        lines.append(f'- note {n["topic"]}: {n["summary"]}{research}')
    for key in EMPTY_PROFILE:
        for p in accepted['profile'][key]:
            lines.append(f'- {key} {p["topic"]}: {p["why"]}')
    for r in rejected:
        lines.append(f'- rejected {r}')
    return '\n'.join(lines) + '\n'


def _ask_state(out_root: Path) -> tuple[set[str], dict[str, str], dict[str, str]]:
    """(open ask ids, done ask id -> device that closed it, ask id -> text)."""
    events = load_events(out_root)
    rows = asks(events)
    done: dict[str, str] = {}
    for e in ordered_events(events):
        if e['type'] == 'ask_done' and isinstance(e.get('ask'), str):
            done[e['ask']] = str(e.get('device') or '?')
        elif e['type'] == 'ask_reopen' and isinstance(e.get('ask'), str):
            done.pop(e['ask'], None)
    return {a['id'] for a in rows if a['status'] != 'done'}, done, {a['id']: a['text'] for a in rows}


def run(
    out_root: Path, agent: str = DEFAULT_AGENT, runner: Runner | None = None, timeout: float = DEFAULT_TIMEOUT
) -> int:
    """Brief the agent, validate, apply, rebuild. Always returns 0 (best effort): an agent failure
    only logs a WARNING and leaves the vault untouched."""
    kb = out_root / KB_DIR
    if not (kb / 'topics').is_dir():
        rebuild(out_root)
    target = out_root / 'jobs' / f'reconcile-{agent}.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    brief = build_brief(out_root, target)
    if runner is None:
        runner = lambda b, t: run_cli_agent(agent, b, t, timeout, parse=parse_decisions)  # noqa: E731
    try:
        runner(brief, target)
        decisions = parse_decisions(target.read_text())
    except Exception as exc:
        log.warning('reconcile agent %s failed, vault unchanged (best effort): %s', agent, exc)
        return 0

    open_ids, done, texts = _ask_state(out_root)
    accepted, rejected = validate(
        decisions,
        topics={p.stem for p in (kb / 'topics').glob('*.md')},
        open_asks=open_ids,
        done_asks=done,
        research={p.stem for p in (kb / 'research').glob('*.md')},
        overlay=load_overlay(out_root),
    )
    if not _has_any(accepted) and not rejected:
        log.info('reconcile (%s): nothing to do', agent)
        return 0
    now = datetime.now(UTC).isoformat(timespec='seconds')
    if _has_any(accepted):
        apply(out_root, accepted, agent, now)
    with (kb / CHANGELOG).open('a') as fh:
        fh.write(('\n' if fh.tell() else '') + changelog_block(accepted, rejected, agent, now, texts))
    rebuild(out_root)
    for r in rejected:
        log.warning('reconcile (%s): rejected %s', agent, r)
    log.info(
        'reconcile (%s): merged %d, closed %d asks, %d notes, profile %d, rejected %d',
        agent,
        len(accepted['merge_topics']),
        len(accepted['close_asks']),
        len(accepted['topic_notes']),
        sum(len(accepted['profile'][k]) for k in EMPTY_PROFILE),
        len(rejected),
    )
    return 0
