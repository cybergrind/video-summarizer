"""Simplest recommender: profile the user from YouTube history + local summaries,
collect fresh (<= N days) candidates from the personalised feeds and from
Belarus trends, rank them with claude, summarize the top picks, write a digest.

Every step caches its result as JSON in the run dir, so a re-run resumes.

    uv run vsum-recommend                # new run under out/agents/<date>-<hex>/
    uv run vsum-recommend --run DIR      # resume an existing run
"""

import argparse
import html
import json
import logging
import os
import re
import secrets
import shlex
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from video_summarizer.download import DEFAULT_COOKIES_FROM_BROWSER, _base_args, download_audio
from video_summarizer.feedback import history_lines, load_events
from video_summarizer.pipeline import process
from video_summarizer.summarize import DEFAULT_AGENT_CMD


log = logging.getLogger(__name__)

FLAT_FMT = '%(id)s\t%(channel)s\t%(duration)s\t%(view_count)s\t%(title)s'
PROBE_FMT = '%(id)s\t%(upload_date)s\t%(view_count)s\t%(duration)s\t%(channel)s\t%(title)s'
TRENDS_RSS = 'https://trends.google.com/trending/rss?geo={geo}'
PROMPTS = Path(__file__).parent / 'recommend_prompts'


# ----------------------------------------------------------------- yt-dlp glue
def _yt(args: list[str], *, cookies: bool = True, proxy: str | None = None, timeout: int = 600) -> list[str]:
    """Run yt-dlp (flat/metadata only, never downloads) and return stdout lines."""
    cmd = _base_args(DEFAULT_COOKIES_FROM_BROWSER) if cookies else ['uvx', 'yt-dlp@latest', '--no-playlist']
    if proxy:
        cmd += ['--proxy', proxy]
    cmd += args
    log.info('yt-dlp %s', ' '.join(a for a in args if not a.startswith('%')))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if res.returncode != 0:
        log.warning('yt-dlp exited %s: %s', res.returncode, res.stderr.strip().splitlines()[-1:] or '')
    return [line for line in res.stdout.splitlines() if line.strip()]


def _num(value: str) -> int | None:
    try:
        return int(float(value))
    except ValueError:
        return None


def _flat(url: str, n: int, *, cookies: bool = True, proxy: str | None = None, source: str) -> list[dict]:
    rows = []
    for line in _yt(['--flat-playlist', '-I', f'1:{n}', '--print', FLAT_FMT, url], cookies=cookies, proxy=proxy):
        parts = line.split('\t', 4)
        if len(parts) != 5:
            continue
        vid, channel, duration, views, title = parts
        rows.append(
            {
                'id': vid,
                'channel': None if channel == 'NA' else channel,
                'duration': _num(duration),
                'view_count': _num(views),
                'title': title,
                'sources': [source],
            }
        )
    return rows


def probe(ids: list[str], workers: int = 3) -> dict[str, dict]:
    """Full metadata (upload_date, exact views...) for ids — ~4 s/id, so in parallel chunks."""
    ids = list(dict.fromkeys(ids))
    chunks = [ids[i::workers] for i in range(workers)] if ids else []

    def one(chunk: list[str]) -> list[str]:
        return _yt(['--skip-download', '--print', PROBE_FMT, *chunk], timeout=60 * max(4, len(chunk))) if chunk else []

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for lines in pool.map(one, chunks):
            for line in lines:
                parts = line.split('\t', 5)
                if len(parts) != 6:
                    continue
                vid, date, views, duration, channel, title = parts
                out[vid] = {
                    'id': vid,
                    'upload_date': None if date == 'NA' else date,
                    'view_count': _num(views),
                    'duration': _num(duration),
                    'channel': None if channel == 'NA' else channel,
                    'title': title,
                    'url': f'https://www.youtube.com/watch?v={vid}',
                }
    return out


def _merge(rows: list[dict]) -> list[dict]:
    """One record per id; sources accumulate."""
    by_id: dict[str, dict] = {}
    for row in rows:
        if row['id'] in by_id:
            by_id[row['id']]['sources'] = sorted({*by_id[row['id']]['sources'], *row['sources']})
        else:
            by_id[row['id']] = dict(row)
    return list(by_id.values())


# ------------------------------------------------------------------ the steps
def _cached(run_dir: Path, name: str, make):
    path = run_dir / name
    if path.exists():
        log.info('cached: %s', path)
        return json.loads(path.read_text())
    data = make()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    log.info('wrote %s', path)
    return data


def history(n: int = 300) -> list[dict]:
    rows = _flat(':ythistory', n, source='history')
    return [{'id': r['id'], 'title': r['title'], 'channel': r['channel']} for r in rows]


_TAG = re.compile(r'<[^>]+>')
_DETAILS = re.compile(r'<details[^>]*>(.*?)</details>', re.S | re.I)


def tldr_of(summary_html: Path, limit: int = 700) -> str:
    """Plain text of the first <details> block (the TLDR) of a summary page."""
    match = _DETAILS.search(summary_html.read_text(errors='ignore'))
    text = html.unescape(_TAG.sub(' ', match.group(1) if match else ''))
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:limit]


def local_library(out_root: Path) -> list[dict]:
    """Titles + TLDRs of everything already summarized locally (what the user actually chose to process)."""
    items = []
    for meta in sorted(out_root.glob('**/meta.json')):
        summary = meta.parent / 'summary.html'
        if not summary.is_file():
            continue
        data = json.loads(meta.read_text())
        items.append({'id': data.get('id'), 'title': data.get('title'), 'tldr': tldr_of(summary)})
    return items


def _claude_file(prompt: str, target: Path, timeout: int = 600) -> str:
    """Ask claude -p to write `target` (same Write-tool pattern as summarize.py); return its content."""
    target.unlink(missing_ok=True)
    stdin = f'{prompt}\nTarget file: {target.resolve()}\n'
    res = subprocess.run(shlex.split(DEFAULT_AGENT_CMD), input=stdin, capture_output=True, text=True, timeout=timeout)
    if not target.is_file():
        raise RuntimeError(f'claude did not write {target}: {res.stdout[:300]!r} {res.stderr[:300]!r}')
    return target.read_text()


def build_profile(run_dir: Path, hist: list[dict], library: list[dict]) -> str:
    target = run_dir / 'profile.md'
    if target.is_file():
        return target.read_text()
    prompt = (
        (PROMPTS / 'profile.md')
        .read_text()
        .format(
            history='\n'.join(f'- {h["title"]} — {h["channel"] or "?"}' for h in hist),
            library='\n'.join(f'- {x["title"]}\n  {x["tldr"]}' for x in library),
        )
    )
    return _claude_file(prompt, target)


def _fresh(rows: list[dict], meta: dict[str, dict], days: int, today: datetime) -> list[dict]:
    cutoff = (today - timedelta(days=days)).strftime('%Y%m%d')
    out = []
    for row in rows:
        m = meta.get(row['id'])
        if not m or not m['upload_date'] or m['upload_date'] < cutoff:
            continue
        out.append({**row, **{k: v for k, v in m.items() if v is not None}})
    out.sort(key=lambda r: (r.get('upload_date', ''), r.get('view_count') or 0), reverse=True)
    return out


def personal_candidates(
    run_dir: Path, exclude: set[str], days: int, today: datetime, n_rec: int, n_subs: int
) -> list[dict]:
    def make() -> list[dict]:
        rows = _merge(_flat(':ytrec', n_rec, source='ytrec') + _flat(':ytsubs', n_subs, source='ytsubs'))
        rows = [r for r in rows if r['id'] not in exclude and r['duration'] and r['duration'] >= 120]
        meta = _cached(run_dir, 'probe_personal.json', lambda: probe([r['id'] for r in rows]))
        return _fresh(rows, meta, days, today)

    return _cached(run_dir, 'candidates_personal.json', make)


def trends(geo: str) -> list[dict]:
    req = urllib.request.Request(TRENDS_RSS.format(geo=geo), headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        root = ET.fromstring(resp.read())
    ns = {'ht': 'https://trends.google.com/trending/rss'}
    out = []
    for item in root.iter('item'):
        out.append(
            {
                'topic': item.findtext('title'),
                'traffic': item.findtext('ht:approx_traffic', namespaces=ns),
                'news': (item.findtext('ht:news_item/ht:news_item_title', namespaces=ns) or '').strip(),
            }
        )
    return out


def region_candidates(
    run_dir: Path, geo: str, proxy: str | None, exclude: set[str], days: int, today: datetime, per_topic: int
) -> tuple[list[dict], list[dict]]:
    topics = _cached(run_dir, f'trends_{geo}.json', lambda: trends(geo))

    def make() -> list[dict]:
        rows: list[dict] = []
        for t in topics:
            found = _flat(
                f'ytsearch{per_topic}:{t["topic"]}',
                per_topic,
                cookies=False,
                proxy=proxy,
                source=f'trend-{geo}:{t["topic"]}',
            )
            for r in found:
                r['trend'] = t['topic']
            rows += found
        rows = [r for r in _merge(rows) if r['id'] not in exclude and r['duration'] and r['duration'] >= 120]
        meta = _cached(run_dir, f'probe_{geo}.json', lambda: probe([r['id'] for r in rows]))
        return _fresh(rows, meta, days, today)

    return topics, _cached(run_dir, f'candidates_{geo}.json', make)


def _fmt_row(r: dict) -> str:
    mins = (r.get('duration') or 0) // 60
    return (
        f'- id={r["id"]} | {r.get("upload_date")} | {mins} min | {r.get("view_count")} views | '
        f'{r.get("channel")} | {r["title"]} | src={",".join(r["sources"])}'
    )


def rank(
    run_dir: Path, profile: str, personal: list[dict], region: list[dict], geo: str, n_summaries: int
) -> list[dict]:
    target = run_dir / 'picks.json'
    if not target.is_file():
        prompt = (
            (PROMPTS / 'rank.md')
            .read_text()
            .format(
                profile=profile,
                personal='\n'.join(map(_fmt_row, personal)) or '(none)',
                region='\n'.join(map(_fmt_row, region)) or '(none)',
                geo=geo,
                n_summaries=n_summaries,
            )
        )
        _claude_file(prompt, target)
    picks = json.loads(target.read_text())
    known = {r['id']: r for r in personal + region}
    valid = [{**known[p['id']], **p} for p in picks if p.get('id') in known]
    if len(valid) != len(picks):
        log.warning('ranker returned %d unknown ids (dropped)', len(picks) - len(valid))
    return valid


CURATOR_KEYS = ('channel', 'view_count', 'upload_date', 'duration', 'reason', 'priority', 'sources', 'trend')
VERDICTS = ('keep', 'boost', 'demote', 'skip')


def _item_dir(run_dir: Path, vid: str) -> Path | None:
    """The item directory for a video id (run_dir/<id> or run_dir/<id>-<slug>), if the pipeline created one."""
    for cand in (run_dir / vid, *run_dir.glob(f'{vid}-*')):
        if (cand / 'meta.json').is_file():
            return cand
    return None


def write_curator(run_dir: Path, pick: dict) -> None:
    """Sidecar next to meta.json with what the curator knew (meta.json itself is
    rewritten by every download, so it cannot carry these keys). Written as soon
    as the item dir exists (audio only); an existing `assessed` block is kept."""
    item_dir = _item_dir(run_dir, pick['id'])
    if item_dir is None:
        return
    path = item_dir / 'curator.json'
    data = {k: pick[k] for k in CURATOR_KEYS if pick.get(k) is not None}
    data['run'] = run_dir.name
    try:
        old = json.loads(path.read_text()) if path.is_file() else {}
    except json.JSONDecodeError, OSError:
        old = {}
    if isinstance(old, dict) and old.get('assessed'):
        data['assessed'] = old['assessed']
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1))


def _titles(out_root: Path) -> dict[str, str]:
    titles = {}
    for meta in out_root.glob('**/meta.json'):
        try:
            data = json.loads(meta.read_text())
        except json.JSONDecodeError, OSError:
            continue
        if isinstance(data, dict) and data.get('id') and data.get('title'):
            titles[data['id']] = data['title']
    return titles


def assess_pick(run_dir: Path, pick: dict, profile: str, out_root: Path) -> dict | None:
    """Second look once summary.html exists: one small claude step that turns the
    TL;DR + listener profile + recent feedback into {verdict, priority, reason},
    stored in curator.json as `assessed`. Cached (skipped) once present; never raises."""
    summary = _summary_for(run_dir, pick['id'])
    if summary is None:
        return None
    curator_path = summary.parent / 'curator.json'
    curator = json.loads(curator_path.read_text()) if curator_path.is_file() else {}
    if curator.get('assessed'):
        return curator['assessed']
    try:
        events = load_events(out_root)
        prompt = (
            (PROMPTS / 'assess.md')
            .read_text()
            .format(
                profile=profile,
                title=pick.get('title') or pick['id'],
                channel=pick.get('channel') or '?',
                priority=pick.get('priority'),
                reason=pick.get('reason') or '',
                tldr=tldr_of(summary, 1500) or '(empty summary)',
                history='\n'.join(history_lines(events, _titles(out_root))) or '(none yet)',
            )
        )
        raw = json.loads(_claude_file(prompt, summary.parent / 'assess.json', timeout=300))
        verdict = raw.get('verdict')
        if verdict not in VERDICTS:
            raise ValueError(f'bad verdict {verdict!r}')
        priority = raw.get('priority')
        if not isinstance(priority, int):
            priority = pick.get('priority')
        assessed = {
            'verdict': verdict,
            'priority': priority,
            'reason': str(raw.get('reason') or ''),
            'ts': datetime.now(UTC).isoformat(timespec='seconds'),
        }
    except Exception:
        log.exception('assessment failed for %s (continuing)', pick['id'])
        return None
    curator['assessed'] = assessed
    curator_path.write_text(json.dumps(curator, ensure_ascii=False, indent=1))
    log.info('assessed %s: %s -> priority %s (%s)', pick['id'], verdict, priority, assessed['reason'])
    return assessed


def _prio(pick: dict) -> tuple[bool, int]:
    return (pick.get('priority') is None, pick.get('priority') or 0)


def summarize_picks(
    run_dir: Path, picks: list[dict], n: int, *, out_root: Path | None = None, profile: str = '', **opts: object
) -> None:
    """Audio first, assess after summary: download the audio of every pick (fast, so the
    phone can fetch it at once), then transcribe+summarize in priority order and run the
    assessment step after each summary."""
    todo = [p for p in picks if p.get('summarize')][:n]
    out_root = out_root or run_dir.parent.parent
    for i, p in enumerate(todo, 1):
        log.info('audio %d/%d: %s', i, len(todo), p['title'])
        try:
            download_audio(p['url'], run_dir)
        except Exception:
            log.exception('download failed: %s', p['url'])
        write_curator(run_dir, p)
    for i, p in enumerate(sorted(todo, key=_prio), 1):
        log.info('summarizing %d/%d: %s', i, len(todo), p['title'])
        try:
            process(p['url'], run_dir, **opts)  # type: ignore[arg-type]
        except Exception:
            log.exception('failed: %s', p['url'])
        write_curator(run_dir, p)
        assess_pick(run_dir, p, profile, out_root)


# ---------------------------------------------------------------------- digest
def _summary_for(run_dir: Path, vid: str) -> Path | None:
    for cand in (run_dir / vid, *run_dir.glob(f'{vid}-*')):
        if (cand / 'summary.html').is_file():
            return cand / 'summary.html'
    return None


def write_digest(run_dir: Path, today: datetime, profile: str, topics: list[dict], picks: list[dict], geo: str) -> Path:
    e = html.escape
    rows = []
    for p in picks:
        summary = _summary_for(run_dir, p['id'])
        link = f'<a href="{e(summary.relative_to(run_dir).as_posix())}">summary</a> · ' if summary else ''
        mins = (p.get('duration') or 0) // 60
        rows.append(
            f'<tr><td>{p["priority"]}</td><td><a href="{e(p["url"])}">{e(p["title"])}</a><br>'
            f'<small>{e(p.get("channel") or "")} · {p.get("upload_date")} · {mins} min · {p.get("view_count")} views · '
            f'{e(",".join(p["sources"]))}</small></td><td>{e(p.get("reason", ""))}</td>'
            f'<td>{link}<a href="{e(p["url"])}">▶</a></td></tr>'
        )
    summarized = []
    for p in picks:
        summary = _summary_for(run_dir, p['id'])
        if summary:
            rel = e(summary.relative_to(run_dir).as_posix())
            summarized.append(
                f'<section><h3>{e(p["title"])}</h3>'
                f'<p class="sub">{e(p.get("channel") or "")} · {p.get("upload_date")} · '
                f'<a href="{rel}">full summary</a> · <a href="{e(p["url"])}">video</a></p>'
                f'<p>{e(tldr_of(summary, 1500))}</p></section>'
            )
    trend_list = ''.join(
        f'<li>{e(t["topic"])} <small>({e(t["traffic"] or "")}; {e(t["news"])})</small></li>' for t in topics
    )
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Digest {today:%Y-%m-%d}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#222}}
table{{border-collapse:collapse;width:100%;font-size:.9rem}}
td,th{{border:1px solid #ddd;padding:.4rem;vertical-align:top}}
.sub{{color:#777;font-size:.85rem}}pre{{white-space:pre-wrap;background:#f5f5f5;padding:1rem;border-radius:6px}}
section{{border-top:1px solid #eee;padding:.5rem 0}}details{{margin:1rem 0}}</style>
<h1>Listening digest — {today:%Y-%m-%d}</h1>
<p class="sub">Run <code>{e(run_dir.name)}</code> · {len(picks)} suggestions, {len(summarized)} summarized ·
sources: YouTube recommended + subscriptions, Google Trends {e(geo)} → YouTube search via {e(geo)} exit IP.</p>
<details><summary>Scope of interest (derived from history + local summaries)</summary><pre>{e(profile)}</pre></details>
<details><summary>Trending topics in {e(geo)} today ({len(topics)})</summary><ul>{trend_list}</ul></details>
<h2>Summarized today</h2>
{''.join(summarized) or '<p class="sub">none</p>'}
<h2>All suggestions, by priority</h2>
<table><tr><th>#</th><th>Video</th><th>Why</th><th></th></tr>{''.join(rows)}</table>
</html>"""
    out = run_dir / 'digest.html'
    out.write_text(page)
    return out


# ------------------------------------------------------------------------ main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog='vsum-recommend', description='Simplest recommender: profile, fresh candidates, rank, summarize, digest.'
    )
    ap.add_argument('--out', type=Path, default=Path('out'))
    ap.add_argument('--run', type=Path, help='resume this run dir (default: new out/agents/<date>-<hex>)')
    ap.add_argument('--days', type=int, default=7, help='freshness window (default 7)')
    ap.add_argument('--geo', default='BY', help='Google Trends region (default BY)')
    ap.add_argument(
        '--proxy',
        default=os.environ.get('VSUM_PROXY'),
        help='socks5h://… proxy for region search (default: $VSUM_PROXY)',
    )
    ap.add_argument('--rec', type=int, default=60, help='items from :ytrec (default 60)')
    ap.add_argument('--subs', type=int, default=30, help='items from :ytsubs (default 30)')
    ap.add_argument('--per-topic', type=int, default=6, help='search results per trend topic (default 6)')
    ap.add_argument(
        '--summarize', type=int, default=5, help='how many top picks to run through the pipeline (0 = none)'
    )
    ap.add_argument('--whisper-device', default='cuda')
    ap.add_argument('--whisper-model', default='large-v3-turbo')
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', datefmt='%H:%M:%S'
    )

    today = datetime.now(UTC)
    run_dir = args.run or args.out / 'agents' / f'{today:%Y-%m-%d}-{secrets.token_hex(2)}'
    run_dir.mkdir(parents=True, exist_ok=True)
    log.info('run dir: %s', run_dir)

    hist = _cached(run_dir, 'history.json', history)
    library = _cached(run_dir, 'library.json', lambda: local_library(args.out))
    profile = build_profile(run_dir, hist, library)
    exclude = {h['id'] for h in hist} | {x['id'] for x in library}

    personal = personal_candidates(run_dir, exclude, args.days, today, args.rec, args.subs)
    topics, region = region_candidates(run_dir, args.geo, args.proxy, exclude, args.days, today, args.per_topic)
    log.info('candidates: %d personal, %d %s', len(personal), len(region), args.geo)

    picks = rank(run_dir, profile, personal, region, args.geo, args.summarize)
    if args.summarize:
        summarize_picks(
            run_dir,
            picks,
            args.summarize,
            out_root=args.out,
            profile=profile,
            whisper_device=args.whisper_device,
            whisper_model=args.whisper_model,
        )
    for p in picks:
        write_curator(run_dir, p)
    digest = write_digest(run_dir, today, profile, topics, picks, args.geo)
    print(digest)
    return 0


if __name__ == '__main__':
    sys.exit(main())
