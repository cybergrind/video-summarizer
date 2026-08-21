"""Pluggable candidate feeds + the stage-1 (code, no LLM) filter for the curator.

A Source is anything with `fetch(ctx) -> list[Candidate]`; every Candidate names the source
it came from so the ranker and the eval harness can weigh sources by later ratings.

Sources here:
  RssSubscriptions  YouTube RSS (no cookies) for channel ids from kb/channels/*.md or :ytsubs
  TrustedChannels   RSS for channels whose vault note says `trust: trusted`
  Related           back-catalog + title search around videos rated >= 8 (yt-dlp, best effort)
  ProfileSearch     YouTube search (this week, newest first) for the profile's top interest areas
  YtRec/YtSubs/Trends  adapters over the existing recommend.py fetchers

rules.md hard-block syntax (one per line, anywhere in the file):
  - never channel: <slug>      slug as in kb/channels/<slug>.md (kb.slugify of the channel name)
  - never topic: <slug>        dropped when the slug occurs in the slugified title or the source tag
"""

import logging
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol
from urllib.parse import quote_plus

from video_summarizer.kb import slugify


log = logging.getLogger(__name__)

RSS_URL = 'https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}'
CHANNEL_VIDEOS_URL = 'https://www.youtube.com/channel/{channel_id}/videos'
WATCH_URL = 'https://www.youtube.com/watch?v={vid}'
# search results, filter "this week", sorted by upload date (the `sp` blob encodes both)
SEARCH_WEEK_URL = 'https://www.youtube.com/results?search_query={query}&sp=CAISAggD'
AREA_RE = re.compile(r'^\s*-\s*\**(?P<area>[^(*\n]+?)\**\s*\(weight\s*(?P<w>\d)\)', re.I | re.M)
FLAT_FMT = '%(id)s\t%(channel)s\t%(channel_id)s\t%(duration)s\t%(title)s'
LIKED_MIN = 8
RULE_RE = re.compile(r'^\s*-\s*never\s+(channel|topic)\s*:\s*(\S.*?)\s*$', re.I | re.M)
NS = {
    'a': 'http://www.w3.org/2005/Atom',
    'yt': 'http://www.youtube.com/xml/schemas/2015',
    'media': 'http://search.yahoo.com/mrss/',
}


@dataclass
class Candidate:
    id: str
    title: str
    channel: str | None = None
    channel_id: str | None = None
    url: str = ''
    published: str | None = None  # YYYY-MM-DD
    published_at: str | None = None  # full ISO-8601 UTC timestamp when the source has one (RSS <published>)
    duration: int | None = None  # seconds; None = unknown (probed later)
    source: str = ''  # comma-joined after dedupe, e.g. "rss:theo,ytsubs"
    evidence: str | None = None
    lang: str | None = None

    def __post_init__(self) -> None:
        if not self.url:
            self.url = WATCH_URL.format(vid=self.id)

    @property
    def sources(self) -> list[str]:
        return [s for s in self.source.split(',') if s]

    def row(self) -> dict:
        """The dict shape recommend.py passes around (`sources` list instead of `source`)."""
        return {
            'id': self.id,
            'title': self.title,
            'channel': self.channel,
            'channel_id': self.channel_id,
            'url': self.url,
            'duration': self.duration,
            'published': self.published,
            'published_at': self.published_at,
            'sources': self.sources,
            'evidence': self.evidence,
        }


@dataclass
class Context:
    """What sources need: the vault, a yt-dlp line runner and an HTTP fetcher (both injectable)."""

    vault: Path
    yt: Callable[[list[str]], list[str]]  # args -> stdout lines (recommend._yt, cookies on, never a proxy)
    http: Callable[[str], bytes]
    per_channel: int = 15
    per_seed: int = 10
    ytsubs: list[Candidate] | None = field(default=None, repr=False)  # cached :ytsubs listing


class Source(Protocol):
    name: str

    def fetch(self, ctx: Context) -> list[Candidate]: ...


# --- helpers -----------------------------------------------------------------------------------


def frontmatter(path: Path) -> dict[str, str]:
    """Flat `key: value` frontmatter of a vault note (values kept as strings; lists as `[a, b]`)."""
    try:
        text = path.read_text()
    except OSError:
        return {}
    if not text.startswith('---'):
        return {}
    out: dict[str, str] = {}
    for line in text.split('\n', 1)[1].split('\n'):
        if line.strip() == '---':
            break
        key, sep, value = line.partition(':')
        if sep:
            out[key.strip()] = value.strip().strip('"')
    return out


def _na(value: str) -> str | None:
    return None if value in ('', 'NA') else value


def flat(ctx: Context, url: str, n: int, source: str) -> list[Candidate]:
    """yt-dlp flat listing of a playlist/search/feed URL as Candidates (best effort, empty on failure)."""
    try:
        lines = ctx.yt(['--flat-playlist', '-I', f'1:{n}', '--print', FLAT_FMT, url])
    except Exception:
        log.exception('flat listing failed for %s', url)
        return []
    out = []
    for line in lines:
        parts = line.split('\t', 4)
        if len(parts) != 5:
            continue
        vid, channel, channel_id, duration, title = parts
        try:
            dur = int(float(duration))
        except ValueError:
            dur = None
        out.append(
            Candidate(
                id=vid, title=title, channel=_na(channel), channel_id=_na(channel_id), duration=dur, source=source
            )
        )
    return out


def parse_rss(xml: bytes, source: str) -> list[Candidate]:
    root = ET.fromstring(xml)
    out = []
    for entry in root.findall('a:entry', NS):
        vid = entry.findtext('yt:videoId', default='', namespaces=NS)
        if not vid:
            continue
        link = entry.find('a:link', NS)
        published = entry.findtext('a:published', default='', namespaces=NS) or ''
        out.append(
            Candidate(
                id=vid,
                title=entry.findtext('a:title', default=vid, namespaces=NS),
                channel=_na(entry.findtext('a:author/a:name', default='', namespaces=NS)),
                channel_id=_na(entry.findtext('yt:channelId', default='', namespaces=NS)),
                url=(link.get('href') if link is not None else None) or WATCH_URL.format(vid=vid),
                published=published[:10] or None,
                published_at=published or None,
                source=source,
            )
        )
    return out


def _rss(ctx: Context, channel_id: str, source: str) -> list[Candidate]:
    try:
        return parse_rss(ctx.http(RSS_URL.format(channel_id=channel_id)), source)
    except Exception as exc:
        log.warning('rss failed for %s: %s', channel_id, exc)
        return []


def _ytsubs(ctx: Context) -> list[Candidate]:
    if ctx.ytsubs is None:
        ctx.ytsubs = flat(ctx, ':ytsubs', 200, 'ytsubs')
    return ctx.ytsubs


def vault_channels(vault: Path) -> dict[str, dict[str, str]]:
    """slug -> frontmatter of kb/channels/*.md."""
    return {p.stem: frontmatter(p) for p in sorted((vault / 'channels').glob('*.md'))}


def channel_ids(ctx: Context, slugs: list[str] | None = None) -> dict[str, str]:
    """slug -> channel id. From the vault frontmatter (`channel_id`) when present, else by matching
    the channel name against the :ytsubs listing. With slugs=None: every subscribed channel."""
    known = {slug: fm['channel_id'] for slug, fm in vault_channels(ctx.vault).items() if fm.get('channel_id')}
    if slugs is not None and all(s in known for s in slugs):
        return {s: known[s] for s in slugs}
    for c in _ytsubs(ctx):
        if c.channel and c.channel_id:
            known.setdefault(slugify(c.channel), c.channel_id)
    if slugs is None:
        return known
    return {s: known[s] for s in slugs if s in known}


# --- sources -----------------------------------------------------------------------------------


class RssSubscriptions:
    name = 'rss'

    def fetch(self, ctx: Context) -> list[Candidate]:
        out = []
        for slug, cid in channel_ids(ctx).items():
            out += _rss(ctx, cid, f'rss:{slug}')[: ctx.per_channel]
        return out


class TrustedChannels:
    name = 'trusted'

    def fetch(self, ctx: Context) -> list[Candidate]:
        trusted = [slug for slug, fm in vault_channels(ctx.vault).items() if fm.get('trust') == 'trusted']
        out = []
        for slug, cid in channel_ids(ctx, trusted).items():
            out += _rss(ctx, cid, f'trusted:{slug}')[: ctx.per_channel]
        return out


def liked_videos(vault: Path, min_rating: int = LIKED_MIN) -> list[dict[str, str]]:
    rows = []
    for p in sorted((vault / 'videos').glob('*.md')):
        fm = frontmatter(p)
        try:
            rating = int(fm.get('rating', ''))
        except ValueError:
            continue
        if rating >= min_rating:
            rows.append({'id': p.stem, **fm})
    return rows


class Related:
    """Backfill around liked videos: the channel's back-catalog (when its id is known) and a title
    search (yt-dlp has no related-videos extractor, so this is the best cheap approximation)."""

    name = 'related'

    def fetch(self, ctx: Context) -> list[Candidate]:
        out = []
        for v in liked_videos(ctx.vault):
            seed = v['id']
            cids = channel_ids(ctx, [v['channel']]) if v.get('channel') else {}
            for slug, cid in cids.items():
                rows = flat(ctx, CHANNEL_VIDEOS_URL.format(channel_id=cid), ctx.per_seed, f'backcatalog:{slug}')
                out += [replace(c, evidence=f'same channel as liked [[videos/{seed}]]') for c in rows]
            title = v.get('title')
            if title:
                rows = flat(ctx, f'ytsearch{ctx.per_seed}:{title}', ctx.per_seed, f'related:{seed}')
                out += [replace(c, evidence=f'title search around liked [[videos/{seed}]]') for c in rows]
        return [c for c in out if c.id not in {v['id'] for v in liked_videos(ctx.vault)}]


def profile_areas(profile_md: str, n: int = 6) -> list[str]:
    """The `- <area> (weight N): ...` bullets of a history-derived profile, heaviest first, at most n.
    `a / b` alternatives keep only the first; nothing parsable -> []."""
    text = profile_md or ''
    if (m := re.search(r'interest areas.*?$', text, re.I | re.M)) is not None:  # the section only, when headed
        text = text[m.end() :].split('\n## ', 1)[0]
    found = [(int(m['w']), m['area'].split('/')[0].strip(' -:')) for m in AREA_RE.finditer(text)]
    found.sort(key=lambda t: -t[0])
    out: list[str] = []
    for _, area in found:
        if area and area not in out:
            out.append(area)
    return out[:n]


class ProfileSearch:
    """Fresh videos around the profile's interest areas from channels the feeds do not show:
    one YouTube search per area, restricted to this week and sorted newest first."""

    name = 'search'

    def __init__(self, areas: list[str], per_area: int = 8) -> None:
        self.areas, self.per_area = areas, per_area

    def fetch(self, ctx: Context) -> list[Candidate]:
        out = []
        for area in self.areas:
            url = SEARCH_WEEK_URL.format(query=quote_plus(area))
            rows = flat(ctx, url, self.per_area, f'search:{slugify(area)}')
            out += [replace(c, evidence=f'this week on YouTube for profile area "{area}"') for c in rows]
        return out


class YtRec:
    name = 'ytrec'

    def __init__(self, n: int = 60) -> None:
        self.n = n

    def fetch(self, ctx: Context) -> list[Candidate]:
        return flat(ctx, ':ytrec', self.n, 'ytrec')


class YtSubs:
    name = 'ytsubs'

    def __init__(self, n: int = 30) -> None:
        self.n = n

    def fetch(self, ctx: Context) -> list[Candidate]:
        return _ytsubs(ctx)[: self.n]


class Trends:
    """Google Trends topics searched on YouTube. `search` is recommend._flat-like with the region
    proxy already bound (the only place a proxy is ever used); defaults to no proxy."""

    name = 'trends'

    def __init__(self, topics: list[dict], search: Callable[[str, int, str], list[dict]], per_topic: int = 6) -> None:
        self.topics, self.search, self.per_topic = topics, search, per_topic

    def fetch(self, ctx: Context) -> list[Candidate]:
        out = []
        for t in self.topics:
            source = f'trend:{t["topic"]}'
            try:
                rows = self.search(f'ytsearch{self.per_topic}:{t["topic"]}', self.per_topic, source)
            except Exception:
                log.exception('trend search failed for %s', t['topic'])
                continue
            for r in rows:
                out.append(
                    Candidate(
                        id=r['id'],
                        title=r['title'],
                        channel=r.get('channel'),
                        duration=r.get('duration'),
                        source=source,
                        evidence=f'trending: {t.get("news") or t["topic"]}',
                    )
                )
        return out


def collect(sources: list[Source], ctx: Context) -> list[Candidate]:
    """Run every source; one failing source never loses the others."""
    out: list[Candidate] = []
    for s in sources:
        try:
            rows = s.fetch(ctx)
        except Exception:
            log.exception('source %s failed', s.name)
            continue
        log.info('source %s: %d candidates', s.name, len(rows))
        out += rows
    return out


# --- stage-1 filter ----------------------------------------------------------------------------


def parse_rules(rules: str) -> dict[str, set[str]]:
    """`- never channel: <slug>` / `- never topic: <slug>` lines of rules.md -> {'channel': {...}, 'topic': {...}}.
    `# ...` comments (whole-line or trailing, as emitted by evaluate.propose_rules) are ignored."""
    out: dict[str, set[str]] = {'channel': set(), 'topic': set()}
    for kind, value in RULE_RE.findall(re.sub(r'#.*', '', rules or '')):
        out[kind.lower()].add(slugify(value))
    return out


def vault_exposure(vault: Path) -> set[str]:
    """Ids whose vault note says exposure is anything but queued, plus rated ones; a note marked
    `disputed: true` (the listener reversed a skip/finish) is never exposure."""
    out = set()
    for p in (vault / 'videos').glob('*.md'):
        fm = frontmatter(p)
        if str(fm.get('disputed')).lower() == 'true':
            continue
        if fm.get('exposure') not in (None, 'queued') or fm.get('rating'):
            out.add(p.stem)
    return out


def dedupe(cands: list[Candidate]) -> list[Candidate]:
    """One Candidate per id; source tags and evidence accumulate, missing fields fill in."""
    by_id: dict[str, Candidate] = {}
    for c in cands:
        cur = by_id.get(c.id)
        if cur is None:
            by_id[c.id] = replace(c)
            continue
        cur.source = ','.join(sorted({*cur.sources, *c.sources}))
        if c.evidence and c.evidence not in (cur.evidence or ''):
            cur.evidence = f'{cur.evidence} | {c.evidence}' if cur.evidence else c.evidence
        for name in ('channel', 'channel_id', 'published', 'published_at', 'duration', 'lang'):
            if getattr(cur, name) is None and getattr(c, name) is not None:
                setattr(cur, name, getattr(c, name))
    return list(by_id.values())


def _haystack(c: Candidate) -> str:
    return f'-{slugify(c.title)}-' + ''.join(f'-{slugify(s)}-' for s in c.sources)


def primary_lang(tag: str) -> str:
    """BCP-47 tag -> lowercase primary subtag (`en-US` / `en_GB` -> `en`)."""
    return re.split(r'[-_]', tag.strip().lower(), maxsplit=1)[0]


def prefilter(
    cands: list[Candidate],
    vault: Path | None,
    exposure: set[str],
    rules: str,
    queued: set[str],
    min_s: int | None = 120,
    max_s: int | None = None,
    langs: set[str] | None = None,
    allow: set[str] | None = None,
    reasons: Counter[str] | None = None,
) -> list[Candidate]:
    """Stage 1: drop exposed/queued ids, out-of-bounds durations (unknown durations pass), known
    language mismatches, rules.md-blocked channels/topics; then dedupe keeping every source tag.
    `allow` (disputed ids) overrides every exposure source, including the vault's notes.
    `reasons` (optional Counter) receives why rows were dropped: exposed / too-short / too-long /
    lang / rule-channel / rule-topic / duplicate, plus `kept`."""
    blocked = parse_rules(rules)
    exposed = set(exposure) | set(queued)
    if vault is not None:
        exposed |= vault_exposure(vault)
    exposed -= allow or set()
    reasons = Counter() if reasons is None else reasons
    kept = []
    for c in cands:
        if c.id in exposed:
            reasons['exposed'] += 1
        elif c.duration is not None and min_s and c.duration < min_s:
            reasons['too-short'] += 1
        elif c.duration is not None and max_s and c.duration > max_s:
            reasons['too-long'] += 1
        elif langs and c.lang and primary_lang(c.lang) not in langs:
            reasons['lang'] += 1
        elif c.channel and slugify(c.channel) in blocked['channel']:
            reasons['rule-channel'] += 1
        elif any(
            f'-{t}-' in f'-{slugify(c.title)}-' + ''.join(f'-{slugify(s)}-' for s in c.sources)
            for t in blocked['topic']
        ):
            reasons['rule-topic'] += 1
        else:
            kept.append(c)
    out = dedupe(kept)
    reasons['duplicate'] += len(kept) - len(out)
    reasons['kept'] += len(out)
    return out
