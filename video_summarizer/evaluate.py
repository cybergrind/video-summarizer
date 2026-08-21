"""Evaluation harness: replay past curator runs against the listener's later feedback.

For every out/agents/<run>/ with picks + curator.json sidecars, the ranker's priority (and the
assessment verdict) is joined with rating / finished / skip / tag events, then:

  spearman        rank correlation of ranker priority vs rating (no scipy; average ranks for ties)
  top-N precision share of the top-N picks the listener judged that were rated >= 7 or finished
  skip-rate@10    share of the judged top-10 picks the listener skipped (overall and per run; lower is better)
  per source / per research agent / per verdict precision tables
  proposed rules  e.g. tag `clickbait` x3 from one channel -> `- never channel: <slug>` (never auto-applied)

    uv run vsum-eval [--out out] [--top 5]
    uv run vsum-eval --rerank out/agents/<run> [--agent-cmd CMD]   # re-run rank.md on the cached candidates

Report: out/eval/<date>.html (self-contained) + a compact table on stdout.
"""

import argparse
import contextlib
import html
import json
import logging
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from video_summarizer import kb, recommend
from video_summarizer.feedback import State, load_events
from video_summarizer.kb import KB_DIR, slugify


log = logging.getLogger(__name__)

EVAL_DIR = 'eval'
GOOD_RATING = 7
BAD_RATING = 3
RULE_MIN_COUNT = 3
PICK_COLUMNS = ['run', '#', 'title', 'channel', 'topic', 'tags', 'sources', 'verdict', 'rating', 'outcome', 'your tags']


# --- join ---------------------------------------------------------------------------------------


def _tags_by_video(events: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for e in sorted((e for e in events if isinstance(e, dict) and e.get('type') == 'tag'), key=lambda e: e['ts']):
        if isinstance(e.get('video'), str) and isinstance(e.get('tag'), str) and e['tag'] not in out[e['video']]:
            out[e['video']].append(e['tag'])
    return out


def _outcome(row: dict) -> dict:
    rating, finished, skipped = row['rating'], row['finished'], row['skipped']
    judged = rating is not None or finished or skipped
    good = None if not judged else (rating >= GOOD_RATING if rating is not None else finished)
    return {**row, 'judged': judged, 'good': good}


def load_rows(out_root: Path) -> list[dict]:
    """One row per pick of every run: ranker data (curator.json, else picks.json) joined with the
    listener's later reaction (rating, finished, skipped, tags)."""
    events: list[dict] = []
    with contextlib.suppress(json.JSONDecodeError, OSError):
        events = load_events(out_root)
    rx = kb.reactions(events)
    tags = _tags_by_video(events)
    rows: list[dict] = []
    agents = out_root / 'agents'
    for run in sorted(d for d in agents.iterdir() if d.is_dir()) if agents.is_dir() else []:
        try:
            picks = json.loads((run / 'picks.json').read_text())
        except json.JSONDecodeError, OSError:
            picks = []
        by_pick = {p['id']: p for p in picks if isinstance(p, dict) and isinstance(p.get('id'), str)}
        seen: set[str] = set()
        for d in sorted(p for p in run.iterdir() if p.is_dir()):
            meta = kb._read_json(d / 'meta.json')
            curator = kb._read_json(d / 'curator.json')
            if not meta and not curator:
                continue
            vid = meta.get('id') if isinstance(meta.get('id'), str) else d.name.split('-')[0]
            seen.add(vid)
            rows.append(_row(run.name, vid, meta.get('title') or d.name, {**by_pick.get(vid, {}), **curator}, rx, tags))
        for vid, p in by_pick.items():
            if vid not in seen:
                rows.append(_row(run.name, vid, p.get('title') or vid, p, rx, tags))
    return rows


def _row(run: str, vid: str, title: str, data: dict, rx: dict[str, State], tags: dict[str, list[str]]) -> dict:
    assessed = data.get('assessed') if isinstance(data.get('assessed'), dict) else {}
    r = rx.get(vid) or State()
    return _outcome(
        {
            'run': run,
            'id': vid,
            'title': title,
            'channel': data.get('channel'),
            'priority': data.get('priority') if isinstance(data.get('priority'), int) else None,
            'sources': [s for s in data.get('sources') or [] if isinstance(s, str)],
            'topic': data.get('topic'),
            'reason_tags': [t for t in data.get('reason_tags') or [] if isinstance(t, str)],
            'explore': bool(data.get('explore')),
            'verdict': assessed.get('verdict'),
            'assessed_priority': assessed.get('priority'),
            'rating': r.rating,
            'finished': r.exposure == 'finished',
            'skipped': r.exposure == 'skipped',
            'started': r.exposure == 'started',
            'disputed': r.disputed,
            'tags': list(tags.get(vid, [])),
        }
    )


# --- metrics ------------------------------------------------------------------------------------


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Spearman rank correlation (Pearson over average ranks); None for n < 2 or zero variance."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx == 0 or vy == 0:
        return None
    return cov / (vx * vy) ** 0.5


def _precision(rows: list[dict]) -> dict:
    judged = [r for r in rows if r['judged']]
    good = sum(1 for r in judged if r['good'])
    return {'judged': len(judged), 'good': good, 'precision': good / len(judged) if judged else None}


def skip_rate(rows: list[dict], top: int = 10) -> float | None:
    """skipped / judged among picks with priority <= `top`; None when none of them was judged."""
    judged = [r for r in rows if r['judged'] and r['priority'] is not None and r['priority'] <= top]
    return sum(1 for r in judged if r['skipped']) / len(judged) if judged else None


def metrics(rows: list[dict], top: int = 5) -> dict:
    rated = [r for r in rows if r['rating'] is not None and r['priority'] is not None]
    top_rows = [r for r in rows if r['priority'] is not None and r['priority'] <= top]
    per_source: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        for s in r['sources']:
            per_source[s].append(r)
    per_agent = {s.split(':', 1)[1]: v for s, v in per_source.items() if s.startswith('research:') and ':' in s}
    per_verdict: dict[str, dict] = {}
    for r in rows:
        v = per_verdict.setdefault(r['verdict'] or '(none)', {'judged': 0, 'good': 0, 'unjudged': 0})
        if r['judged']:
            v['judged'] += 1
            v['good'] += int(bool(r['good']))
        else:
            v['unjudged'] += 1
    per_run = {}
    for run in sorted({r['run'] for r in rows}):
        rr = [r for r in rows if r['run'] == run]
        rated_run = [r for r in rr if r['rating'] is not None and r['priority'] is not None]
        per_run[run] = {
            'picks': len(rr),
            **_precision(rr),
            'spearman': spearman([r['priority'] for r in rated_run], [r['rating'] for r in rated_run]),
            'skip_rate_top10': skip_rate(rr, 10),
        }
    top_p = _precision(top_rows)
    return {
        'picks': len(rows),
        'judged': sum(1 for r in rows if r['judged']),
        'rated': len(rated),
        'spearman': spearman([r['priority'] for r in rated], [r['rating'] for r in rated]),
        'top': top,
        'top_judged': top_p['judged'],
        'top_good': top_p['good'],
        'top_precision': top_p['precision'],
        'skip_rate_top10': skip_rate(rows, 10),
        'per_source': {s: _precision(v) for s, v in sorted(per_source.items())},
        'per_agent': {a: _precision(v) for a, v in sorted(per_agent.items())},
        'per_verdict': dict(sorted(per_verdict.items())),
        'per_run': per_run,
    }


def propose_rules(rows: list[dict], min_count: int = RULE_MIN_COUNT) -> list[str]:
    """Patterns worth a hand-written rule (never applied automatically): `clickbait` tags or
    ratings <= 3 piling up on one channel, `too-basic` tags or low ratings on one topic."""
    hits: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for r in rows:
        chan = slugify(r['channel']) if r['channel'] else None
        low = r['rating'] is not None and r['rating'] <= BAD_RATING
        if chan and 'clickbait' in r['tags']:
            hits['channel', chan, 'tag clickbait'].append(r['id'])
        if chan and low:
            hits['channel', chan, f'rated <={BAD_RATING}'].append(r['id'])
        if r['topic'] and 'too-basic' in r['tags']:
            hits['topic', r['topic'], 'tag too-basic'].append(r['id'])
        if r['topic'] and low:
            hits['topic', r['topic'], f'rated <={BAD_RATING}'].append(r['id'])
    # Two lines per proposal: the evidence as a `#` comment, then the rule exactly as rules.md
    # wants it (sources.parse_rules strips comments, so pasting both lines is safe).
    return [
        f'# {why} x{len(ids)} ({", ".join(sorted(ids))})\n- never {kind}: {slug}'
        for (kind, slug, why), ids in sorted(hits.items())
        if len(ids) >= min_count
    ]


# --- rerank -------------------------------------------------------------------------------------


def cached_candidates(run: Path) -> tuple[list[dict], str]:
    """Every candidates_*.json of a stored run merged into one list, plus the Trends geo seen."""
    rows: list[dict] = []
    geo = 'BY'
    for path in sorted(run.glob('candidates_*.json')):
        kind = path.stem.removeprefix('candidates_')
        if kind not in ('personal', 'extra'):
            geo = kind
        with contextlib.suppress(json.JSONDecodeError, OSError):
            rows += [r for r in json.loads(path.read_text()) if isinstance(r, dict) and r.get('id')]
    for r in rows:
        r.setdefault('sources', [])
    return recommend._merge(rows), geo


def rerank(out_root: Path, run: Path, agent_cmd: str | None = None, batch_size: int = recommend.DEFAULT_BATCH) -> dict:
    """Re-run the current rank.md (over the current vault) on a run's cached candidates, under
    out/eval/rerank/<run>/, and compare with the stored ordering."""
    cands, geo = cached_candidates(run)
    work = out_root / EVAL_DIR / 'rerank' / run.name
    work.mkdir(parents=True, exist_ok=True)
    for stale in (work / 'picks.json', *work.glob('rank_*.json')):
        stale.unlink(missing_ok=True)
    known = sorted(p.stem for p in (out_root / KB_DIR / 'topics').glob('*.md'))
    profile = (run / 'profile.md').read_text() if (run / 'profile.md').is_file() else ''
    ctx = kb.context(out_root, 'rank', known) + (
        f'\n## Listener profile (YouTube history)\n{profile}\n' if profile else ''
    )
    new = recommend.rank(work, ctx, cands, geo, known_topics=known, batch_size=batch_size, agent_cmd=agent_cmd)
    try:
        old_rows = json.loads((run / 'picks.json').read_text())
    except json.JSONDecodeError, OSError:
        old_rows = []
    old = {p['id']: p['priority'] for p in old_rows if isinstance(p, dict) and isinstance(p.get('priority'), int)}
    new_p = {p['id']: p['priority'] for p in new}
    titles = {r['id']: r.get('title') or r['id'] for r in cands}
    common = sorted(set(old) & set(new_p))
    moves = sorted(
        (
            {'id': i, 'title': titles.get(i, i), 'old': old[i], 'new': new_p[i], 'delta': new_p[i] - old[i]}
            for i in common
        ),
        key=lambda m: (-abs(m['delta']), m['new']),
    )
    return {
        'run': run.name,
        'n': len(new),
        'candidates': len(cands),
        'spearman': spearman([old[i] for i in common], [new_p[i] for i in common]),
        'moves': moves,
        'dropped': sorted(set(old) - set(new_p)),
        'added': sorted(set(new_p) - set(old)),
    }


# --- report -------------------------------------------------------------------------------------


def _fmt(v: float | None, digits: int = 2) -> str:
    return '—' if v is None else f'{v:.{digits}f}'


def _table(headers: list[str], body: list[list[str]]) -> str:
    e = html.escape
    head = ''.join(f'<th>{e(h)}</th>' for h in headers)
    rows = ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in body)
    body_html = rows or '<tr><td colspan=11 class=sub>none</td></tr>'
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body_html}</tbody></table>'


def _prec_rows(table: dict[str, dict]) -> list[list[str]]:
    e = html.escape
    return [[e(k), str(v['judged']), str(v['good']), _fmt(v['precision'])] for k, v in table.items()]


def render_report(m: dict, rows: list[dict], rules: list[str], rr: dict | None, today: datetime) -> str:
    e = html.escape
    tiles = [
        (
            'Spearman priority↔rating',
            _fmt(m['spearman']),
            f'{m["rated"]} rated picks (negative = good: priority 1 is best)',
        ),
        (
            f'Top-{m["top"]} precision',
            _fmt(m['top_precision']),
            f'{m["top_good"]}/{m["top_judged"]} judged top picks good',
        ),
        ('skip-rate@10', _fmt(m['skip_rate_top10']), 'skipped share of judged top-10 picks (lower is better)'),
        ('Picks', str(m['picks']), f'{m["judged"]} judged'),
    ]
    tile_html = ''.join(
        f'<div class="tile"><div class="v">{e(v)}</div><div class="k">{e(k)}</div><div class="sub">{e(s)}</div></div>'
        for k, v, s in tiles
    )
    verdict_rows = [[e(k), str(v['judged']), str(v['good']), str(v['unjudged'])] for k, v in m['per_verdict'].items()]
    run_rows = [
        [
            e(k),
            str(v['picks']),
            str(v['judged']),
            str(v['good']),
            _fmt(v['precision']),
            _fmt(v['spearman']),
            _fmt(v['skip_rate_top10']),
        ]
        for k, v in m['per_run'].items()
    ]
    pick_rows = [
        [
            e(r['run']),
            str(r['priority'] if r['priority'] is not None else '—'),
            e(r['title']),
            e(r['channel'] or ''),
            e(r['topic'] or ''),
            e(', '.join(r['reason_tags'])) + (' <span class=tag>explore</span>' if r['explore'] else ''),
            e(', '.join(r['sources'])),
            e(r['verdict'] or ''),
            '—' if r['rating'] is None else str(r['rating']),
            'finished' if r['finished'] else 'skipped' if r['skipped'] else 'started' if r['started'] else '',
            e(', '.join(r['tags'])),
        ]
        for r in sorted(rows, key=lambda r: (r['run'], r['priority'] is None, r['priority'] or 0), reverse=False)
    ]
    rerank_html = ''
    if rr:
        mv = [[e(x['id']), e(x['title']), str(x['old']), str(x['new']), f'{x["delta"]:+d}'] for x in rr['moves'][:40]]
        rerank_html = (
            f'<h2>Re-rank of {e(rr["run"])}</h2><p class=sub>{rr["candidates"]} cached candidates → {rr["n"]} ranked; '
            f'Spearman old↔new {_fmt(rr["spearman"])}; dropped {len(rr["dropped"])}, added {len(rr["added"])}.</p>'
            + _table(['id', 'title', 'old', 'new', 'Δ'], mv)
        )
    rules_html = ''.join(f'<li><code>{e(r).replace(chr(10), "<br>")}</code></li>' for r in rules)
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Curator eval {today:%Y-%m-%d}</title>
<style>
:root{{--bg:#f7f6f3;--panel:#fff;--ink:#26251f;--mut:#6d6a60;--line:#dedbd2;--sub:#3667b8;
  --acc-bg:#f8efdc;--acc:#a06a1f;--code-bg:#f0eee8}}
@media (prefers-color-scheme: dark){{:root{{--bg:#191a1c;--panel:#212327;--ink:#e6e4de;--mut:#9b988f;
  --line:#3a3c40;--sub:#7aa0e0;--acc-bg:#362d1c;--acc:#d0a050;--code-bg:#2a2c30}}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 "Segoe UI",system-ui,sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:2rem 1.4rem 4rem}}h1{{font-size:1.7rem;margin:.2rem 0}}
h2{{font-size:1.25rem;margin:2.2rem 0 .6rem;padding-top:.8rem;border-top:1px solid var(--line)}}
.sub{{color:var(--mut);font-size:.9rem}}a{{color:var(--sub)}}
code{{font:13px ui-monospace,monospace;background:var(--code-bg);border-radius:4px;padding:0 .3em}}
.tiles{{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}}
.tile{{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:.8rem 1rem;min-width:200px}}
.tile .v{{font-size:1.8rem;font-weight:600}}.tile .k{{font-weight:600}}
table{{border-collapse:collapse;width:100%;font-size:.88rem;background:var(--panel)}}
th,td{{border:1px solid var(--line);padding:.35rem .5rem;vertical-align:top;text-align:left}}
th{{color:var(--mut);font-weight:600}}
.tag{{font-size:.75rem;background:var(--acc-bg);color:var(--acc);border-radius:.6em;padding:0 .4em}}
.wrap{{overflow-x:auto}}
</style>
<main>
<h1>Curator evaluation — {today:%Y-%m-%d}</h1>
<p class=sub>Ranker priority and assessment verdicts of every stored run, joined with your later ratings,
finishes, skips and tags. "Good" = rated ≥ {GOOD_RATING} or finished (an explicit rating wins).
Judged = rated, finished or skipped.</p>
<div class=tiles>{tile_html}</div>
<h2>Per run</h2>{_table(['run', 'picks', 'judged', 'good', 'precision', 'spearman', 'skip-rate@10'], run_rows)}
<h2>Per source</h2>{_table(['source', 'judged', 'good', 'precision'], _prec_rows(m['per_source']))}
<h2>Per research agent</h2>{_table(['agent', 'judged', 'good', 'precision'], _prec_rows(m['per_agent']))}
<h2>Per assessment verdict</h2>{_table(['verdict', 'judged', 'good', 'unjudged'], verdict_rows)}
<h2>Proposed rules</h2>
<p class=sub>Learned patterns; never applied automatically. Copy a line into <code>out/kb/rules.md</code>
to confirm it.</p>
{'<ul>' + rules_html + '</ul>' if rules_html else '<p class=sub>none yet</p>'}
{rerank_html}
<h2>All picks</h2><div class=wrap>{_table(PICK_COLUMNS, pick_rows)}</div>
</main></html>"""


def print_summary(m: dict, rules: list[str], rr: dict | None) -> None:
    print(f'picks {m["picks"]}  judged {m["judged"]}  rated {m["rated"]}')
    print(f'spearman(priority, rating) {_fmt(m["spearman"])}   (negative = ranker agrees with you)')
    print(f'top-{m["top"]} precision {_fmt(m["top_precision"])}  ({m["top_good"]}/{m["top_judged"]} judged)')
    last_two = list(m['per_run'].items())[-2:]
    print(
        'skip-rate@10 last two runs: '
        + (' '.join(f'{run}={_fmt(v["skip_rate_top10"])}' for run, v in last_two) or '—')
        + f'  (overall {_fmt(m["skip_rate_top10"])}; lower is better)'
    )
    for title, table in (('source', m['per_source']), ('research agent', m['per_agent'])):
        print(f'{title:<16}{"judged":>7}{"good":>6}{"prec":>7}')
        for k, v in table.items():
            print(f'  {k:<14}{v["judged"]:>7}{v["good"]:>6}{_fmt(v["precision"]):>7}')
    print(f'{"verdict":<16}{"judged":>7}{"good":>6}{"unjudged":>9}')
    for k, v in m['per_verdict'].items():
        print(f'  {k:<14}{v["judged"]:>7}{v["good"]:>6}{v["unjudged"]:>9}')
    if rules:
        print('proposed rules:')
        for r in rules:
            print(f'  {r}')
    if rr:
        print(
            f'rerank {rr["run"]}: {rr["n"]} ranked, spearman old/new {_fmt(rr["spearman"])}, '
            f'dropped {len(rr["dropped"])}, added {len(rr["added"])}'
        )
        for mv in rr['moves'][:10]:
            print(f'  {mv["old"]:>3} -> {mv["new"]:<3} {mv["title"][:70]}')


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog='vsum-eval', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--out', type=Path, default=Path('out'))
    ap.add_argument('--top', type=int, default=5, help='N for top-N precision (default 5)')
    ap.add_argument('--rerank', type=Path, help='run dir whose cached candidates are re-ranked with the current prompt')
    ap.add_argument('--agent-cmd', default=None, help='command replacing `claude -p` for --rerank (stdin prompt)')
    ap.add_argument('--batch', type=int, default=recommend.DEFAULT_BATCH)
    ap.add_argument('--html', type=Path, help='report path (default out/eval/<date>.html)')
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')

    rows = load_rows(args.out)
    m = metrics(rows, args.top)
    rules = propose_rules(rows)
    rr = rerank(args.out, args.rerank, args.agent_cmd, args.batch) if args.rerank else None
    today = datetime.now(UTC)
    report = args.html or args.out / EVAL_DIR / f'{today:%Y-%m-%d}.html'
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(render_report(m, rows, rules, rr, today))
    print_summary(m, rules, rr)
    print(report)
    return 0


if __name__ == '__main__':
    sys.exit(main())
