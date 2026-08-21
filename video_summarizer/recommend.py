"""Simplest recommender: profile the user from YouTube history + local summaries,
collect fresh (<= N days) candidates from the personalised feeds, Belarus trends,
RSS/trusted channels, this week's YouTube search for the profile's interest areas and research
notes, drop what the listener already saw (stage 1, `sources.prefilter`), rank the rest with
claude in parallel batches over the vault context (stage 2), pick an hours budget with an explore
slot spread over channels / topics / source families / durations, summarize the picks, write a digest.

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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from video_summarizer import kb, sources
from video_summarizer.download import DEFAULT_COOKIES_FROM_BROWSER, _base_args, download_audio, iso_utc
from video_summarizer.feedback import history_lines, load_events
from video_summarizer.jobs import JobBusy, job_lock
from video_summarizer.kb import KB_DIR, slugify
from video_summarizer.pipeline import process
from video_summarizer.research import RESEARCH_DIR, disputed, exposure_ids
from video_summarizer.summarize import DEFAULT_AGENT_CMD


log = logging.getLogger(__name__)

FLAT_FMT = '%(id)s\t%(channel)s\t%(duration)s\t%(view_count)s\t%(title)s'
PROBE_FMT = (
    '%(id)s\t%(upload_date)s\t%(view_count)s\t%(duration)s\t%(channel)s\t%(title)s'
    '\t%(timestamp)s\t%(release_timestamp)s\t%(language)s'
)
DEFAULT_LANGS = 'en,ru'
FRESH_HOURS = 48  # the picker's `fresh_share` floor counts items published within this window
TRENDS_RSS = 'https://trends.google.com/trending/rss?geo={geo}'
PROMPTS = Path(__file__).parent / 'recommend_prompts'

# Controlled vocabulary for the ranker's / assessor's `reason_tags` (unknown tags are dropped).
REASON_TAGS = (
    'matches-profile',
    'trusted-channel',
    'asked',
    'research-agreed',
    'explore',
    'off-profile',
    'significant-news',
    'likely-clickbait',
    'second-hand',
    'below-level',
)
ASSESS_TAGS = (*REASON_TAGS, 'deeper-than-title', 'padded', 'visual-only')
EXPLORE_TAGS = frozenset({'explore', 'off-profile'})
MAX_TOPIC_WORDS = 5
SEED_TOPIC_WORDS = 3
SEED_STOPWORDS = frozenset(['a', 'an', 'as', 'the', 'of', 'for', 'in', 'on', 'to', 'vs', 'with'])
DEFAULT_BATCH = 30
FAST_CAP = 30  # --fast: at most one rank batch of candidates
FAST_AREAS = 2  # --fast: the ask text plus this many top profile areas are searched
UNKNOWN_DURATION_S = 20 * 60
OVERLAP_VIDEOS = 5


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


PROBE_CHUNK = 20


def probe(ids: list[str], workers: int = 6, chunk: int = PROBE_CHUNK) -> dict[str, dict]:
    """Full metadata (upload_date, exact views...) for ids — ~4 s/id, so `workers` parallel yt-dlp
    calls of `chunk` ids each (small chunks and --ignore-errors, so one broken id costs one id)."""
    ids = list(dict.fromkeys(ids))
    chunks = [ids[i : i + chunk] for i in range(0, len(ids), max(1, chunk))]

    def one(part: list[str]) -> list[str]:
        # full URLs: a bare id starting with '-' would be parsed as an option and fail the whole call
        urls = [f'https://www.youtube.com/watch?v={v}' for v in part]
        return _yt(['--ignore-errors', '--skip-download', '--print', PROBE_FMT, *urls], timeout=60 * max(4, len(part)))

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for lines in pool.map(one, chunks):
            for line in lines:
                parts = line.split('\t', 8)
                if len(parts) not in (8, 9):
                    continue
                vid, date, views, duration, channel, title, ts, release_ts = parts[:8]
                lang = parts[8] if len(parts) == 9 else 'NA'
                out[vid] = {
                    'id': vid,
                    'upload_date': None if date == 'NA' else date,
                    'published_at': iso_utc(ts) or iso_utc(release_ts),
                    'view_count': _num(views),
                    'duration': _num(duration),
                    'channel': None if channel == 'NA' else channel,
                    'title': title,
                    'url': f'https://www.youtube.com/watch?v={vid}',
                    'lang': None if lang in ('NA', '') else lang,
                }
    if len(out) < len(ids):
        log.warning('probe: %d of %d ids returned no metadata', len(ids) - len(out), len(ids))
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


def _claude_file(prompt: str, target: Path, timeout: int = 600, agent_cmd: str | None = None) -> str:
    """Ask claude -p (or `agent_cmd`, same stdin contract) to write `target`; return its content."""
    target.unlink(missing_ok=True)
    stdin = f'{prompt}\nTarget file: {target.resolve()}\n'
    cmd = shlex.split(agent_cmd or DEFAULT_AGENT_CMD)
    res = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, check=False)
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


# ------------------------------------------------- feeds + research (sources.py / research.py)
def _http(url: str) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def research_candidates(out_root: Path, days: int, today: datetime) -> list[dict]:
    """Rows from kb/research/<date>-<slug>.json written in the last `days`, tagged
    research:<agent>, with the agents' `why` + evidence links as `evidence` and asks as `reason`."""
    cutoff = (today - timedelta(days=days)).strftime('%Y-%m-%d')
    rows = []
    for path in sorted((out_root / KB_DIR / RESEARCH_DIR).glob('*.json')):
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError, OSError:
            continue
        if not isinstance(data, dict) or (data.get('date') or '') < cutoff:
            continue
        for c in data.get('candidates', []):
            ev = c.get('why') or ''
            if c.get('evidence_urls'):
                ev += ' (' + ', '.join(c['evidence_urls'][:3]) + ')'
            row = {
                'id': c['id'],
                'title': c.get('title') or c['id'],
                'channel': None,
                'duration': None,
                'url': c.get('url') or f'https://www.youtube.com/watch?v={c["id"]}',
                'sources': [f'research:{a}' for a in c.get('agents', [])] or ['research'],
                'evidence': f'{ev} [[{RESEARCH_DIR}/{path.stem}]]',
            }
            if data.get('reason'):
                row['reason_tag'] = data['reason']
            rows.append(row)
    return rows


def extra_candidates(
    run_dir: Path,
    out_root: Path,
    exclude: set[str],
    days: int,
    today: datetime,
    profile: str = '',
    search_areas: int = 6,
    langs: set[str] | None = None,
) -> list[dict]:
    """RSS subscriptions + trusted channels + back-catalog/related of liked videos + this week's
    YouTube search for the profile's top `search_areas` interest areas + research notes, through
    the stage-1 prefilter, probed like the personal feeds. RSS/search rows must be fresh (`days`);
    research/backfill rows are kept regardless of age (asks ignore age)."""

    def make() -> list[dict]:
        vault = out_root / KB_DIR
        ctx = sources.Context(vault=vault, yt=_yt, http=_http)
        rules = (vault / 'rules.md').read_text() if (vault / 'rules.md').is_file() else ''
        allow = disputed(out_root)
        exposure = (exclude | exposure_ids(out_root)) - allow
        areas = sources.profile_areas(profile, search_areas)
        feeds = sources.collect(
            [sources.RssSubscriptions(), sources.TrustedChannels(), sources.Related(), sources.ProfileSearch(areas)],
            ctx,
        )
        cutoff = (today - timedelta(days=days)).strftime('%Y-%m-%d')
        rows = [
            c.row()
            for c in sources.prefilter(feeds, vault, exposure, rules, set(), langs=langs, allow=allow)
            if not c.published or c.published >= cutoff
        ]
        seen = {r['id'] for r in rows}
        rows += [r for r in research_candidates(out_root, 30, today) if r['id'] not in exposure and r['id'] not in seen]
        meta = _cached(run_dir, 'probe_extra.json', lambda: probe([r['id'] for r in rows]))
        out = []
        for row in rows:
            m = meta.get(row['id']) or {}
            merged = {**row, **{k: v for k, v in m.items() if v is not None}}
            if merged.get('duration') and merged['duration'] < 120:
                continue
            out.append(merged)
        out.sort(key=lambda r: (len(r['sources']), r.get('upload_date') or ''), reverse=True)
        return out

    return _cached(run_dir, 'candidates_extra.json', make)


def published_instant(r: dict) -> datetime | None:
    """Best publication instant of a candidate row: `published_at` (ISO), else `upload_date`
    (YYYYMMDD) / `published` (YYYY-MM-DD) at 00:00 UTC; None when nothing is known."""
    raw = r.get('published_at')
    if isinstance(raw, str) and raw:
        try:
            dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    day = str(r.get('upload_date') or r.get('published') or '').replace('-', '')[:8]
    if len(day) == 8 and day.isdigit():
        try:
            return datetime.strptime(day, '%Y%m%d').replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def age_label(r: dict, now: datetime) -> str:
    """'5h ago' / '3d ago' for the ranker's candidate line; '?' when the publication time is unknown."""
    then = published_instant(r)
    if then is None:
        return '?'
    hours = max(0, int((now - then).total_seconds() // 3600))
    return f'{hours}h ago' if hours < 24 else f'{hours // 24}d ago'


def _fmt_row(r: dict, now: datetime | None = None, stats: dict[str, dict[str, int]] | None = None) -> str:
    """One candidate line for the ranker; `stats` (channel slug -> kb.channel_stats) appends the
    channel's finished/skipped history when the vault knows the channel."""
    mins = (r.get('duration') or 0) // 60
    now = now or datetime.now(UTC)
    st = (stats or {}).get(kb.slugify(str(r['channel']))) if r.get('channel') else None
    return (
        f'- id={r["id"]} | {r.get("published_at") or r.get("upload_date")} | {age_label(r, now)} | {mins} min | '
        f'{r.get("view_count")} views | '
        f'{r.get("channel")} | {r["title"]} | src={",".join(r["sources"])}'
        + (f' | evidence={r["evidence"]}' if r.get('evidence') else '')
        + (
            f' | channel-stats: finished {st["finished"]}, skipped {st["skipped"]} (early {st["early_skips"]})'
            if st
            else ''
        )
    )


def parse_langs(raw: str | None) -> set[str] | None:
    """`--langs` value -> set of lowercase primary subtags (`en-US` -> `en`); None (= no
    language filter) for an empty string."""
    langs = {sources.primary_lang(part) for part in (raw or '').split(',') if part.strip()}
    return langs or None


def topic_slug(raw: object, known: list[str]) -> str | None:
    """Canonical kebab topic slug: strips wikilink/`topics/` wrapping, kb.slugify, at most
    MAX_TOPIC_WORDS words; an existing vault slug is reused verbatim when it matches."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith('[[') and text.endswith(']]'):
        text = text[2:-2]
    text = text.split('|', 1)[0].removeprefix('topics/').strip()
    slug = slugify(text) if text.strip(' -') else ''
    if not slug or slug == 'untitled':
        return None
    slug = '-'.join(slug.split('-')[:MAX_TOPIC_WORDS])
    return next((k for k in known if slug == k), slug)


def _links(raw: object) -> list[str]:
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str) and item.strip():
            found = kb.links_in(item) if '[[' in item else [item.strip().removesuffix('.md')]
            out += [t for t in found if t and t not in out]
    return out


def _tags(raw: object, allowed: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for t in raw if isinstance(raw, list) else []:
        if isinstance(t, str) and t.strip().lower() in allowed and t.strip().lower() not in out:
            out.append(t.strip().lower())
    return out


def normalize_pick(raw: object, known_topics: list[str]) -> dict | None:
    """One ranker row -> {id, priority, reason, topic, reason_tags, links, explore}; None when unusable."""
    if not isinstance(raw, dict) or not isinstance(raw.get('id'), str) or not raw['id'].strip():
        return None
    try:
        priority = int(raw.get('priority'))  # type: ignore[arg-type]
    except TypeError, ValueError:
        return None
    tags = _tags(raw.get('reason_tags'), REASON_TAGS)
    return {
        'id': raw['id'].strip(),
        'priority': priority,
        'reason': str(raw.get('reason') or '').strip(),
        'topic': topic_slug(raw.get('topic'), known_topics),
        'reason_tags': tags,
        'links': _links(raw.get('links')),
        'explore': bool(EXPLORE_TAGS & set(tags)),
    }


def _batches(rows: list[dict], size: int) -> list[list[dict]]:
    if not rows:
        return []
    n = -(-len(rows) // max(1, size))
    return [rows[i::n] for i in range(n)]


RANK_WORKERS = 4


def _rank_batch(
    run_dir: Path, i: int, batch: list[dict], prompt: str, agent_cmd: str | None, retries: int = 1
) -> Path | None:
    """One ranking call -> rank_<i>.json; a timeout/missing output is retried `retries` times, then the
    batch is skipped (logged; a resumed run re-asks for it)."""
    out = run_dir / f'rank_{i}.json'
    for attempt in range(retries + 1):
        try:
            _claude_file(prompt, out, agent_cmd=agent_cmd)
            return out
        except (subprocess.TimeoutExpired, RuntimeError) as exc:
            log.warning('ranker batch %d attempt %d failed: %s', i, attempt + 1, str(exc)[:200])
    log.error('ranker batch %d skipped (%d candidates not ranked this run)', i, len(batch))
    return None


def rank(
    run_dir: Path,
    context_text: str,
    candidates: list[dict],
    geo: str,
    *,
    known_topics: list[str] | None = None,
    batch_size: int = DEFAULT_BATCH,
    agent_cmd: str | None = None,
    workers: int = RANK_WORKERS,
    now: datetime | None = None,
    channel_stats: dict[str, dict[str, int]] | None = None,
    langs: set[str] | None = None,
) -> list[dict]:
    """Stage 2: claude ranks the (stage-1 filtered) candidates over the vault context, in batches
    of `batch_size` (`workers` in parallel; a batch whose call fails twice is skipped, not fatal);
    per-batch priorities are merged (priority, then batch order) and renumbered.
    Cached as picks.json; batch outputs as rank_<i>.json."""
    target = run_dir / 'picks.json'
    known = list(known_topics or [])
    if not target.is_file():
        batches = _batches(candidates, batch_size)
        template = (PROMPTS / 'rank.md').read_text()

        def prompt_for(batch: list[dict]) -> str:
            return template.format(
                context=context_text or '(empty knowledge base)',
                candidates='\n'.join(_fmt_row(r, now, channel_stats) for r in batch) or '(none)',
                geo=geo,
                langs=', '.join(sorted(langs)) if langs else 'any',
                topics=', '.join(known) or '(none yet — create sparingly)',
                tags=', '.join(REASON_TAGS),
            )

        todo = [(i, b) for i, b in enumerate(batches) if not (run_dir / f'rank_{i}.json').is_file()]
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(lambda ib: _rank_batch(run_dir, ib[0], ib[1], prompt_for(ib[1]), agent_cmd), todo))
        merged: list[tuple[int, int, dict]] = []
        for i, batch in enumerate(batches):
            out = run_dir / f'rank_{i}.json'
            if not out.is_file():
                continue
            rows = json.loads(out.read_text())
            ids = {r['id'] for r in batch}
            for raw in rows if isinstance(rows, list) else []:
                pick = normalize_pick(raw, known)
                if pick is None or pick['id'] not in ids:
                    log.warning('ranker batch %d: dropped row %r', i, str(raw)[:80])
                    continue
                if pick['topic'] and pick['topic'] not in known:
                    known.append(pick['topic'])
                merged.append((pick['priority'], i, pick))
        merged.sort(key=lambda t: (t[0], t[1]))
        picks = [{**pick, 'priority': n} for n, (_, _, pick) in enumerate(merged, 1)]
        if missing := [i for i in range(len(batches)) if not (run_dir / f'rank_{i}.json').is_file()]:
            log.warning('ranking incomplete (batches %s skipped); delete %s to rank them on resume', missing, target)
        target.write_text(json.dumps(picks, ensure_ascii=False, indent=1))
    picks = json.loads(target.read_text())
    by_id = {r['id']: r for r in candidates}
    valid = [{**by_id[p['id']], **p} for p in picks if p.get('id') in by_id]
    if len(valid) != len(picks):
        log.warning('ranker returned %d unknown ids (dropped)', len(picks) - len(valid))
    return valid


def seed_topics(out_root: Path, profile: str) -> list[str]:
    """Topic slugs every ranking batch is told to reuse: the vault's topic notes plus the profile's
    interest areas (slugified), so parallel batches do not each invent their own spelling."""
    known = sorted(p.stem for p in (out_root / KB_DIR / 'topics').glob('*.md'))
    for area in sources.profile_areas(profile, n=12):
        head = re.split(r'\s*[/&:,(]\s*|\s+and\s+', area, maxsplit=1)[0]  # "AI bubble & AI industry" -> "AI bubble"
        slug = topic_slug(head, known)
        if not slug:
            continue
        words = [w for w in slug.split('-') if w not in SEED_STOPWORDS] or slug.split('-')
        if (slug := '-'.join(words[:SEED_TOPIC_WORDS])) not in known:
            known.append(slug)
    return known


def stage1(
    rows: list[dict], out_root: Path, exclude: set[str], max_s: int | None = None, langs: set[str] | None = None
) -> list[dict]:
    """Stage 1 (code, no LLM): `sources.prefilter` over the merged candidate rows — exposure from
    events + vault + local artifacts + `exclude` (YT history/library), rules.md, duration bounds,
    and (`langs`) the probe's language: a candidate whose known language is outside the set is dropped.
    A currently disputed video (feedback.effective_state) overrides every exclusion and stays
    rankable. Extra row keys survive."""
    vault = out_root / KB_DIR
    rules = (vault / 'rules.md').read_text() if (vault / 'rules.md').is_file() else ''
    allow = disputed(out_root)
    exposure = (set(exclude) | exposure_ids(out_root)) - allow
    cands = [
        sources.Candidate(
            id=r['id'],
            title=r.get('title') or r['id'],
            channel=r.get('channel'),
            url=r.get('url') or '',
            duration=r.get('duration'),
            source=','.join(r.get('sources') or []),
            evidence=r.get('evidence'),
            lang=r.get('lang'),
        )
        for r in rows
    ]
    reasons: Counter[str] = Counter()
    kept = {
        c.id
        for c in sources.prefilter(
            cands, vault, exposure, rules, set(), max_s=max_s, langs=langs, allow=allow, reasons=reasons
        )
    }
    out = [r for r in rows if r['id'] in kept]
    log.info('stage 1: %d of %d candidates kept; drops: %s', len(out), len(rows), dict(reasons))
    return out


def _bucket_keys(row: dict) -> tuple[str, list[str]]:
    """(topic bucket, source buckets) a row counts towards; sources use their tag prefix
    (`rss:x` -> `rss`, `research:claude` -> `research`, `trend-BY:y` -> `trend-BY`)."""
    topic = str(row.get('topic') or '')
    sources_ = sorted({str(src).split(':', 1)[0] for src in row.get('sources') or []}) or ['']
    return topic, sources_


def pick(
    ranked: list[dict],
    hours: float = 5.0,
    explore: float = 0.15,
    default_s: int = UNKNOWN_DURATION_S,
    max_per_channel: int | None = 2,
    long_share: float = 0.4,
    fresh_share: float = 0.5,
    now: datetime | None = None,
    channel_caps: dict[str, int] | None = None,
) -> list[dict]:
    """Fill an hours budget with `explore` of it reserved for explore/off-profile picks (unused
    reserve flows back) and at most `max_per_channel` items per channel (None/0 = no cap; a
    `channel_caps` entry (slug -> n, from kb.channel_caps) lowers it for a channel the listener keeps
    skipping, but never raises it).
    Diversity: each pass takes the best-priority candidate that still fits from the least
    represented topic / source family / duration-bin bucket, so a queue is not three videos from
    one feed on one topic, nor five hour-long podcasts; items longer than an hour may together take
    at most `long_share` of the budget (so one 2-hour talk cannot eat half the queue); when only
    one bucket is left this is plain best-by-priority first fit. Freshness: at least `fresh_share`
    of the main (non-explore) budget is filled first from items published within FRESH_HOURS (when
    that many exist; otherwise whatever fresh items there are), and equal priorities break
    newest-first. Returns every row, in priority order, with `summarize` (chosen) and `explore` set."""
    budget = hours * 3600
    reserve = budget * max(0.0, min(1.0, explore))
    now = now or datetime.now(UTC)

    caps = channel_caps or {}

    def cap_for(r: dict) -> int | None:
        own = caps.get(kb.slugify(str(r['channel'])))
        return min(max_per_channel, own) if max_per_channel and own else (own or max_per_channel)

    def _recency(r: dict) -> float:  # newer first: negative seconds since publication, unknown last
        then = published_instant(r)
        return -(then.timestamp()) if then else float('inf')

    rows = sorted(({**r, 'summarize': False} for r in ranked), key=lambda r: (*_prio(r), _recency(r)))
    for r in rows:
        r['explore'] = bool(r.get('explore')) or bool(EXPLORE_TAGS & set(r.get('reason_tags') or []))
    by_channel: Counter[str] = Counter()
    by_topic: Counter[str] = Counter()
    by_source: Counter[str] = Counter()
    by_bin: Counter[str] = Counter()
    long_left = budget * max(0.0, min(1.0, long_share))

    def represented(r: dict) -> int:
        topic, srcs = _bucket_keys(r)
        return (
            by_topic[topic] + min(by_source[src] for src in srcs) + by_bin[duration_bin(r.get('duration'), default_s)]
        )

    def choose(r: dict) -> None:
        r['summarize'] = True
        topic, srcs = _bucket_keys(r)
        by_topic[topic] += 1
        by_bin[duration_bin(r.get('duration'), default_s)] += 1
        if _is_long(r):
            nonlocal long_left
            long_left -= r.get('duration') or default_s
        for src in srcs:
            by_source[src] += 1
        if r.get('channel'):
            by_channel[str(r['channel'])] += 1

    def fill(pool: list[dict], limit: float) -> float:
        while True:
            fits = [
                r
                for r in pool
                if not r['summarize']
                and (r.get('duration') or default_s) <= limit
                and (not _is_long(r) or (r.get('duration') or default_s) <= long_left)
                and not (r.get('channel') and (cap := cap_for(r)) and by_channel[str(r['channel'])] >= cap)
            ]
            if not fits:
                return limit
            best = min(fits, key=lambda r: (represented(r), _prio(r)))  # pool is priority-sorted: stable
            choose(best)
            limit -= best.get('duration') or default_s

    def _is_long(r: dict) -> bool:
        return duration_bin(r.get('duration'), default_s) == DURATION_BINS[-1][1]

    main = [r for r in rows if not r['explore']]
    fresh_floor = (budget - reserve) * max(0.0, min(1.0, fresh_share))
    fresh = [r for r in main if (then := published_instant(r)) and now - then <= timedelta(hours=FRESH_HOURS)]
    left = fill(fresh, fresh_floor) + (budget - reserve - fresh_floor)
    left = fill(main, left)
    left = fill([r for r in rows if r['explore']], reserve + left)
    fill(main, left)
    log.info('picked %d of %d; diversity: %s', sum(r['summarize'] for r in rows), len(rows), diversity_line(rows))
    return rows


def diversity(picks: list[dict]) -> dict[str, int]:
    """Distinct channels / topics / source families among the chosen (`summarize`) picks."""
    chosen = [p for p in picks if p.get('summarize')]
    return {
        'channels': len({str(p['channel']) for p in chosen if p.get('channel')}),
        'topics': len({_bucket_keys(p)[0] for p in chosen if _bucket_keys(p)[0]}),
        'sources': len({src for p in chosen for src in _bucket_keys(p)[1] if src}),
    }


def diversity_line(picks: list[dict]) -> str:
    d = diversity(picks)
    return f'{d["channels"]} channels, {d["topics"]} topics, {d["sources"]} sources'


DURATION_BINS = ((15, '<15'), (30, '15-30'), (60, '30-60'), (10**9, '60+'))


def duration_bin(seconds: int | None, default_s: int = UNKNOWN_DURATION_S) -> str:
    """Upper bounds inclusive: exactly 60 min is still `30-60`; `60+` means longer than an hour."""
    mins = (seconds or default_s) / 60
    return next(label for top, label in DURATION_BINS if mins <= top)


def variety(picks: list[dict], default_s: int = UNKNOWN_DURATION_S) -> dict:
    """Measurable spread of the chosen (`summarize`) picks: count, minutes, the `diversity` counts,
    the biggest share one channel / topic / source family takes, the duration mix and how many
    picks each source family contributed (a pick from `ytrec,rss:x` counts for both)."""
    chosen = [p for p in picks if p.get('summarize')]
    channels: Counter[str] = Counter(str(p['channel']) for p in chosen if p.get('channel'))
    topics: Counter[str] = Counter(_bucket_keys(p)[0] for p in chosen if _bucket_keys(p)[0])
    families: Counter[str] = Counter(src for p in chosen for src in _bucket_keys(p)[1] if src)
    n = len(chosen)
    share = lambda c: round(max(c.values()) / n, 2) if c and n else 0.0  # noqa: E731
    return {
        'picks': n,
        'minutes': sum((p.get('duration') or default_s) for p in chosen) // 60,
        **diversity(picks),
        'max_channel_share': share(channels),
        'max_topic_share': share(topics),
        'max_source_share': share(families),
        'durations': {
            label: sum(duration_bin(p.get('duration'), default_s) == label for p in chosen)
            for _, label in DURATION_BINS
        },
        'by_source': dict(families.most_common()),
    }


CURATOR_KEYS = (
    'channel',
    'view_count',
    'upload_date',
    'published_at',
    'duration',
    'reason',
    'reason_tag',
    'priority',
    'sources',
    'trend',
    'evidence',
    'topic',
    'reason_tags',
    'explore',
    'links',
)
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


def disputed_overlaps(out_root: Path, events: list[dict] | None = None) -> set[str]:
    """Wikilink targets a `dispute` event has vouched for: the disputed video itself plus every
    overlap its own assessment named. A later skip resting only on these is not honoured."""
    events = load_events(out_root) if events is None else events
    disputed = {e['video'] for e in events if e.get('type') == 'dispute' and isinstance(e.get('video'), str)}
    out: set[str] = set()
    for vid in disputed:
        out.add(f'videos/{vid}')
        for d in (*out_root.glob(f'agents/*/{vid}'), *out_root.glob(f'agents/*/{vid}-*')):
            assessed = kb._read_json(d / 'curator.json').get('assessed')
            if isinstance(assessed, dict):
                out.update(t for t in assessed.get('overlaps') or [] if isinstance(t, str))
    return out


def overlap_claims(
    library: dict[str, dict], topic: str | None, exclude: str, channel: str | None = None, k: int = OVERLAP_VIDEOS
) -> str:
    """Key claims of up to k other local videos (`kb.load_videos`) sharing the topic (then the
    channel, then the most recent ones), each under its wikilink, for the assess prompt."""
    videos = [v for v in library.values() if v['id'] != exclude and v['claims']]
    videos.sort(key=lambda v: v['published'] or '', reverse=True)
    same_topic = [v for v in videos if topic and topic in v['topics']]
    same_channel = [v for v in videos if channel and v['channel'] == channel and v not in same_topic]
    rest = [v for v in videos if v not in same_topic and v not in same_channel]
    blocks = []
    for v in (same_topic + same_channel + rest)[:k]:
        lines = [f'[[videos/{v["id"]}]] — {v["title"]}', *(f'  - {c["text"]}' for c in v['claims'][:6])]
        blocks.append('\n'.join(lines))
    return '\n'.join(blocks)


def assess_pick(run_dir: Path, pick: dict, profile: str, out_root: Path, agent_cmd: str | None = None) -> dict | None:
    """Second look once summary.html exists: one small claude step over the vault context, the TL;DR,
    the claims of overlapping local videos and recent feedback -> {verdict, priority, reason,
    reason_tags, overlaps, ts}, stored in curator.json as `assessed`. A skip resting only on
    disputed overlaps becomes keep. Cached once present; never raises."""
    summary = _summary_for(run_dir, pick['id'])
    if summary is None:
        return None
    curator_path = summary.parent / 'curator.json'
    curator = json.loads(curator_path.read_text()) if curator_path.is_file() else {}
    if curator.get('assessed'):
        return curator['assessed']
    try:
        events = load_events(out_root)
        disputed = disputed_overlaps(out_root, events)
        library = kb.load_videos(out_root)
        topic = pick.get('topic')
        prompt = (
            (PROMPTS / 'assess.md')
            .read_text()
            .format(
                context=kb.context(out_root, 'assess', [topic] if topic else None) or '(empty knowledge base)',
                profile=profile or '(none)',
                title=pick.get('title') or pick['id'],
                channel=pick.get('channel') or '?',
                topic=topic or '?',
                sources=','.join(pick.get('sources') or []) or '?',
                evidence=pick.get('evidence') or '-',
                priority=pick.get('priority'),
                reason=pick.get('reason') or '',
                reason_tags=', '.join(pick.get('reason_tags') or []) or '-',
                tldr=tldr_of(summary, 1500) or '(empty summary)',
                overlaps=overlap_claims(library, topic, pick['id'], pick.get('channel')) or '(none)',
                disputed='\n'.join(f'- [[{t}]]' for t in sorted(disputed)) or '(none)',
                history='\n'.join(history_lines(events, _titles(out_root))) or '(none yet)',
                tags=', '.join(ASSESS_TAGS),
            )
        )
        raw = json.loads(_claude_file(prompt, summary.parent / 'assess.json', timeout=300, agent_cmd=agent_cmd))
        verdict = raw.get('verdict')
        if verdict not in VERDICTS:
            raise ValueError(f'bad verdict {verdict!r}')
        priority = raw.get('priority')
        if not isinstance(priority, int):
            priority = pick.get('priority')
        reason = str(raw.get('reason') or '')
        overlaps = [t for t in _links(raw.get('overlaps')) if t.removeprefix('videos/') in library]
        if verdict == 'skip' and (f'videos/{pick["id"]}' in disputed or (overlaps and set(overlaps) <= disputed)):
            verdict, priority = 'keep', pick.get('priority')
            reason = f'{reason} (skip not applied: overlap disputed earlier)'.strip()
        assessed = {
            'verdict': verdict,
            'priority': priority,
            'reason': reason,
            'reason_tags': _tags(raw.get('reason_tags'), ASSESS_TAGS),
            'overlaps': overlaps,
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


PICK_KEYS = ('id', 'priority', 'reason', 'topic', 'reason_tags', 'links', 'explore', 'summarize')


def save_picks(run_dir: Path, picks: list[dict]) -> None:
    """picks.json: the ranker's rows plus the picker's `explore`/`summarize` (candidate metadata stays
    in the candidates_*.json caches)."""
    rows = [{k: p.get(k) for k in PICK_KEYS if k in p} for p in picks]
    (run_dir / 'picks.json').write_text(json.dumps(rows, ensure_ascii=False, indent=1))


def summarize_picks(
    run_dir: Path,
    picks: list[dict],
    n: int,
    *,
    out_root: Path | None = None,
    profile: str = '',
    agent_cmd: str | None = None,
    **opts: object,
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
        assess_pick(run_dir, p, profile, out_root, agent_cmd=agent_cmd)


# ---------------------------------------------------------------------- digest
def _summary_for(run_dir: Path, vid: str) -> Path | None:
    for cand in (run_dir / vid, *run_dir.glob(f'{vid}-*')):
        if (cand / 'summary.html').is_file():
            return cand / 'summary.html'
    return None


def _tag_html(p: dict) -> str:
    e = html.escape
    bits = [f'<span class="tag">{e(t)}</span>' for t in p.get('reason_tags') or []]
    if p.get('explore'):
        bits.append('<span class="tag explore">explore</span>')
    return ' '.join(bits)


def write_digest(
    run_dir: Path,
    today: datetime,
    profile: str,
    topics: list[dict],
    picks: list[dict],
    geo: str,
    proposed_rules: list[str] | None = None,
) -> Path:
    e = html.escape
    rows = []
    for p in picks:
        summary = _summary_for(run_dir, p['id'])
        link = f'<a href="{e(summary.relative_to(run_dir).as_posix())}">summary</a> · ' if summary else ''
        mins = (p.get('duration') or 0) // 60
        links = ' '.join(f'<code>[[{e(t)}]]</code>' for t in p.get('links') or [])
        rows.append(
            f'<tr><td>{p["priority"]}</td><td><a href="{e(p["url"])}">{e(p["title"])}</a><br>'
            f'<small>{e(p.get("channel") or "")} · {p.get("upload_date")} · {mins} min · {p.get("view_count")} views · '
            f'{e(",".join(p["sources"]))}</small></td>'
            f'<td>{e(p.get("topic") or "")}<br>{_tag_html(p)}</td>'
            f'<td>{e(p.get("reason", ""))}{"<br><small>" + links + "</small>" if links else ""}</td>'
            f'<td>{link}<a href="{e(p["url"])}">▶</a></td></tr>'
        )
    summarized = []
    for p in picks:
        summary = _summary_for(run_dir, p['id'])
        if summary:
            rel = e(summary.relative_to(run_dir).as_posix())
            summarized.append(
                f'<section><h3>{e(p["title"])}</h3>'
                f'<p class="sub">{e(p.get("channel") or "")} · {p.get("upload_date")} · {e(p.get("topic") or "")} '
                f'{_tag_html(p)} · <a href="{rel}">full summary</a> · <a href="{e(p["url"])}">video</a></p>'
                f'<p>{e(tldr_of(summary, 1500))}</p></section>'
            )
    asked = [
        p for p in picks if 'asked' in (p.get('reason_tags') or []) or str(p.get('reason_tag', '')).startswith('ask:')
    ]
    asks_html = ''.join(
        f'<li><a href="{e(p["url"])}">{e(p["title"])}</a> <small>{e(p.get("reason_tag") or "")}</small></li>'
        for p in asked
    )
    trend_list = ''.join(
        f'<li>{e(t["topic"])} <small>({e(t["traffic"] or "")}; {e(t["news"])})</small></li>' for t in topics
    )
    rules_html = ''.join(f'<li><code>{e(r).replace(chr(10), "<br>")}</code></li>' for r in proposed_rules or [])
    chosen = sum(1 for p in picks if p.get('summarize'))
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Digest {today:%Y-%m-%d}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#222}}
table{{border-collapse:collapse;width:100%;font-size:.9rem}}
td,th{{border:1px solid #ddd;padding:.4rem;vertical-align:top}}
.sub{{color:#777;font-size:.85rem}}pre{{white-space:pre-wrap;background:#f5f5f5;padding:1rem;border-radius:6px}}
.tag{{display:inline-block;font-size:.75rem;padding:0 .4em;border-radius:.6em;background:#eef;color:#336;margin:1px}}
.tag.explore{{background:#ffe9c7;color:#7a4b00}}
section{{border-top:1px solid #eee;padding:.5rem 0}}details{{margin:1rem 0}}</style>
<h1>Listening digest — {today:%Y-%m-%d}</h1>
<p class="sub">Run <code>{e(run_dir.name)}</code> · {len(picks)} suggestions, {chosen} in today's budget,
{len(summarized)} summarized · sources: YouTube recommended + subscriptions, RSS/trusted channels, research notes,
Google Trends {e(geo)}.</p>
<p class="sub">Diversity of today's budget: {e(diversity_line(picks))}.</p>
<details><summary>Scope of interest (derived from history + local summaries)</summary><pre>{e(profile)}</pre></details>
<details><summary>Trending topics in {e(geo)} today ({len(topics)})</summary><ul>{trend_list}</ul></details>
{'<h2>From your asks</h2><ul>' + asks_html + '</ul>' if asks_html else ''}
<h2>Summarized today</h2>
{''.join(summarized) or '<p class="sub">none</p>'}
<h2>All suggestions, by priority</h2>
<table><tr><th>#</th><th>Video</th><th>Topic · tags</th><th>Why</th><th></th></tr>{''.join(rows)}</table>
<h2>Proposed rules</h2>
<p class="sub">Learned from your tags and ratings; never applied automatically — copy a line into
<code>out/kb/rules.md</code> to confirm.</p>
{'<ul>' + rules_html + '</ul>' if rules_html else '<p class="sub">none yet</p>'}
</html>"""
    out = run_dir / 'digest.html'
    out.write_text(page)
    return out


def fast_candidates(
    run_dir: Path,
    out_root: Path,
    exclude: set[str],
    today: datetime,
    profile: str,
    ask: str,
    langs: set[str] | None = None,
) -> list[dict]:
    """The ask fast lane: a this-week YouTube search for the ask text and the profile's top
    FAST_AREAS areas plus the research notes, prefiltered, probed and capped at FAST_CAP (one rank
    batch). No personal feeds, no region trends, no RSS/trusted/related — minutes, not an hour."""

    def make() -> list[dict]:
        vault = out_root / KB_DIR
        ctx = sources.Context(vault=vault, yt=_yt, http=_http)
        rules = (vault / 'rules.md').read_text() if (vault / 'rules.md').is_file() else ''
        allow = disputed(out_root)
        exposure = (exclude | exposure_ids(out_root)) - allow
        areas = [ask.strip(), *(a for a in sources.profile_areas(profile, FAST_AREAS) if a != ask.strip())]
        found = sources.collect([sources.ProfileSearch(areas)], ctx)
        # research rows first (they answer asks), then the searches fill up to the cap
        rows = [r for r in research_candidates(out_root, 30, today) if r['id'] not in exposure]
        seen = {r['id'] for r in rows}
        rows += [
            c.row()
            for c in sources.prefilter(found, vault, exposure, rules, set(), langs=langs, allow=allow)
            if c.id not in seen
        ]
        rows = rows[:FAST_CAP]
        meta = _cached(run_dir, 'probe_fast.json', lambda: probe([r['id'] for r in rows]))
        out = []
        for row in rows:
            m = meta.get(row['id']) or {}
            merged = {**row, **{k: v for k, v in m.items() if v is not None}}
            if merged.get('duration') and merged['duration'] < 120:
                continue
            out.append(merged)
        return out

    return _cached(run_dir, 'candidates_fast.json', make)


# ------------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog='vsum-recommend', description='Simplest recommender: profile, fresh candidates, rank, summarize, digest.'
    )
    ap.add_argument('--out', type=Path, default=Path('out'))
    ap.add_argument('--run', type=Path, help='resume this run dir (default: new out/agents/<date>-<hex>)')
    ap.add_argument(
        '--fast',
        action='store_true',
        help=f'ask fast lane: search the --ask text + top profile areas and research notes only, {FAST_CAP} '
        'candidates, no summaries, run dir <date>-<hex>-ask',
    )
    ap.add_argument('--ask', default=None, metavar='TEXT', help='the ask text the fast lane searches for')
    ap.add_argument('--days', type=int, default=7, help='freshness window (default 7)')
    ap.add_argument('--geo', default='BY', help='Google Trends region (default BY)')
    ap.add_argument(
        '--proxy',
        default=os.environ.get('VSUM_PROXY'),
        help='socks5h://… proxy for region search (default: $VSUM_PROXY)',
    )
    ap.add_argument('--rec', type=int, default=100, help='items from :ytrec (default 100)')
    ap.add_argument('--subs', type=int, default=60, help='items from :ytsubs (default 60)')
    ap.add_argument('--per-topic', type=int, default=6, help='search results per trend topic (default 6)')
    ap.add_argument(
        '--search-areas',
        type=int,
        default=6,
        help='profile interest areas searched on YouTube (this week, newest first; default 6, 0 = off)',
    )
    ap.add_argument(
        '--summarize',
        type=int,
        default=None,
        help='cap on picks run through the pipeline (default: everything inside the hours budget; 0 = none)',
    )
    ap.add_argument('--hours', type=float, default=5.0, help='listening budget the picker fills (default 5.0)')
    ap.add_argument('--explore', type=float, default=0.15, help='share of the budget for explore picks (0.15)')
    ap.add_argument(
        '--fresh-share',
        type=float,
        default=0.5,
        help=f'floor share of the budget filled first from items under {FRESH_HOURS} h old (0.5; 0 = off)',
    )
    ap.add_argument(
        '--max-per-channel',
        type=int,
        default=2,
        help='cap on picks from one channel in the budget (default 2, 0 = off)',
    )
    ap.add_argument('--max-minutes', type=int, default=240, help='stage-1 upper duration bound (default 240)')
    ap.add_argument(
        '--langs',
        default=DEFAULT_LANGS,
        help=f'comma-separated languages kept at stage 1 and told to the ranker (default {DEFAULT_LANGS}; empty = off)',
    )
    ap.add_argument('--batch', type=int, default=DEFAULT_BATCH, help='candidates per ranking call (default 30)')
    ap.add_argument('--agent-cmd', default=None, help='command replacing `claude -p` for rank/assess (stdin prompt)')
    ap.add_argument('--whisper-device', default='cuda')
    ap.add_argument('--whisper-model', default='large-v3-turbo')
    return ap


def main(argv: list[str] | None = None) -> int:
    """CLI entry: one curate run at a time (lock shared with the web app's job runner)."""
    out = Path('out')
    for i, arg in enumerate(argv if argv is not None else sys.argv[1:]):
        if arg == '--out':
            out = Path((argv if argv is not None else sys.argv[1:])[i + 1])
        elif arg.startswith('--out='):
            out = Path(arg.split('=', 1)[1])
    try:
        with job_lock(out, 'curate', block=False):
            return _main(argv)
    except JobBusy as exc:
        print(exc, file=sys.stderr)
        return 2


def _main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', datefmt='%H:%M:%S'
    )

    if args.fast and not args.ask:
        build_parser().error('--fast needs --ask TEXT')
    today = datetime.now(UTC)
    suffix = '-ask' if args.fast else ''
    run_dir = args.run or args.out / 'agents' / f'{today:%Y-%m-%d}-{secrets.token_hex(2)}{suffix}'
    run_dir.mkdir(parents=True, exist_ok=True)
    log.info('run dir: %s', run_dir)

    hist = _cached(run_dir, 'history.json', history)
    library = _cached(run_dir, 'library.json', lambda: local_library(args.out))
    profile = build_profile(run_dir, hist, library)
    exclude = {h['id'] for h in hist} | {x['id'] for x in library}
    langs = parse_langs(args.langs)

    if args.fast:
        topics: list[dict] = []
        fast = fast_candidates(run_dir, args.out, exclude, today, profile, args.ask, langs)
        log.info('fast lane for %r: %d candidates', args.ask, len(fast))
        cands = stage1(_merge(fast), args.out, exclude, max_s=args.max_minutes * 60, langs=langs)[:FAST_CAP]
        args.summarize = 0
    else:
        personal = personal_candidates(run_dir, exclude, args.days, today, args.rec, args.subs)
        topics, region = region_candidates(run_dir, args.geo, args.proxy, exclude, args.days, today, args.per_topic)
        try:
            extra = extra_candidates(run_dir, args.out, exclude, args.days, today, profile, args.search_areas, langs)
        except Exception:
            log.exception('feeds/research candidates failed (continuing without them)')
            extra = []
        log.info('candidates: %d personal, %d feeds/research, %d %s', len(personal), len(extra), len(region), args.geo)
        cands = stage1(_merge(personal + extra + region), args.out, exclude, max_s=args.max_minutes * 60, langs=langs)

    known_topics = seed_topics(args.out, profile)
    context_text = kb.context(args.out, 'rank', known_topics) + f'\n## Listener profile (YouTube history)\n{profile}\n'
    ranked = rank(
        run_dir,
        context_text,
        cands,
        args.geo,
        known_topics=known_topics,
        batch_size=args.batch,
        agent_cmd=args.agent_cmd,
        now=today,
        channel_stats=kb.channel_stats_from_vault(args.out),
        langs=langs,
    )
    picks = pick(
        ranked,
        args.hours,
        args.explore,
        max_per_channel=args.max_per_channel,
        fresh_share=args.fresh_share,
        now=today,
        channel_caps=kb.channel_caps(args.out),
    )
    save_picks(run_dir, picks)
    if args.summarize != 0:
        summarize_picks(
            run_dir,
            picks,
            args.summarize or len(picks),
            out_root=args.out,
            profile=profile,
            agent_cmd=args.agent_cmd,
            whisper_device=args.whisper_device,
            whisper_model=args.whisper_model,
        )
    for p in picks:
        write_curator(run_dir, p)
    from video_summarizer import evaluate

    digest = write_digest(
        run_dir,
        today,
        profile,
        topics,
        picks,
        args.geo,
        proposed_rules=evaluate.propose_rules(evaluate.load_rows(args.out)),
    )
    print(digest)
    return 0


if __name__ == '__main__':
    sys.exit(main())
