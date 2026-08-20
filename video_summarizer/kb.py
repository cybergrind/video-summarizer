"""Knowledge base: a derived, rebuildable markdown vault under out/kb/ (Obsidian-style [[wikilinks]]).

Everything is re-derived from out/feedback/events.jsonl + per-video meta.json / curator.json /
claims.json + out/agents/<run>/picks.json. The only hand-written file is kb/rules.md, which the
rebuild never touches (it is created with a comment header if absent).

    uv run vsum-kb rebuild [--out out]
    uv run vsum-kb show videos/<id>
    uv run vsum-kb context --for rank|assess --topics a,b [--budget-chars N]
"""

import argparse
import json
import logging
import os
import re
import shutil
from collections import deque
from pathlib import Path

from video_summarizer.feedback import State, effective_state, load_events, ordered_events


log = logging.getLogger(__name__)

KB_DIR = 'kb'
RULES_HEADER = (
    '<!-- Hand-written hard rules; prepended verbatim to every rank/assess prompt.\n'
    '     vsum-kb rebuild never touches this file. One rule per line, e.g.\n'
    '     - never recommend crypto price predictions -->\n'
)
GENERATED = '<!-- generated -->'
LIKED_MIN = 7
DISLIKED_MAX = 4
PROFILE_SECTIONS = ('Want more', 'Done with', 'Formats', 'Channels', 'Level', 'Languages')
LINK_RE = re.compile(r'\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]')


def slugify(text: str) -> str:
    """Lowercase, keep unicode letters/digits, collapse everything else to single hyphens."""
    out = ''.join(ch if ch.isalnum() else '-' for ch in text.lower())
    return re.sub(r'-+', '-', out).strip('-') or 'untitled'


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError, OSError:
        return {}
    return data if isinstance(data, dict) else {}


def _iso_date(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    if re.fullmatch(r'\d{8}', raw):
        return f'{raw[:4]}-{raw[4:6]}-{raw[6:]}'
    return raw[:10] if re.match(r'\d{4}-\d{2}-\d{2}', raw) else None


def _mmss(seconds: float) -> str:
    s = int(seconds)
    return f'{s // 60}:{s % 60:02d}'


def _q(text: str) -> str:
    return '"' + text.replace('\n', ' ').replace('"', "'").strip() + '"'


# --- sources -----------------------------------------------------------------------------------


def load_videos(out_root: Path) -> dict[str, dict]:
    """id -> {title, url, channel, topics, published, claims, references} from every meta.json
    (skipping kb/ itself). Topics: curator.json `topic`, else picks.json `topic`."""
    pick_topics: dict[str, str] = {}
    for picks in (out_root / 'agents').glob('*/picks.json'):
        try:
            rows = json.loads(picks.read_text())
        except json.JSONDecodeError, OSError:
            continue
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get('id'), str) and isinstance(row.get('topic'), str):
                pick_topics[row['id']] = row['topic']

    videos: dict[str, dict] = {}
    for meta_path in sorted(out_root.glob('**/meta.json')):
        if KB_DIR in meta_path.relative_to(out_root).parts:
            continue
        meta = _read_json(meta_path)
        vid = meta.get('id')
        if not isinstance(vid, str) or not vid:
            continue
        d = meta_path.parent
        curator = _read_json(d / 'curator.json')
        claims = _read_json(d / 'claims.json')
        # `topic` is the ranker's canonical slug (curator.json, else picks.json); Trends query strings never count.
        raw_topics = (curator.get('topic'), pick_topics.get(vid))
        topics = [t for t in raw_topics if isinstance(t, str) and t.strip()]
        channel = curator.get('channel') or meta.get('channel')
        videos[vid] = {
            'id': vid,
            'title': meta.get('title') or vid,
            'url': meta.get('url'),
            'channel': channel if isinstance(channel, str) and channel.strip() else None,
            'topics': sorted({slugify(t) for t in topics}),
            'topic_names': dict(sorted((slugify(t), t) for t in topics)),
            'published': _iso_date(curator.get('upload_date') or meta.get('upload_date')),
            'claims': [c for c in claims.get('claims', []) if isinstance(c, dict) and c.get('text')],
            'references': [r for r in claims.get('references', []) if isinstance(r, dict) and r.get('text')],
            'has_summary': (d / 'summary.html').is_file(),
        }
    return videos


def reactions(events: list[dict]) -> dict[str, State]:
    """video id -> effective State (feedback.effective_state): exposure queued < started <
    finished|skipped|disputed, rating, notes, tags. Unknown types are ignored."""
    return effective_state(events)


def asks(events: list[dict]) -> list[dict]:
    """ask events -> [{id, date, slug, text, video, status}]; a later ask_done/ask_reopen event
    (field `ask` = ask event id) flips the status."""
    rows: dict[str, dict] = {}
    for e in ordered_events(events):
        if e['type'] == 'ask' and isinstance(e.get('text'), str) and e['text'].strip() and isinstance(e.get('id'), str):
            date = e['ts'][:10]
            rows[e['id']] = {
                'id': e['id'],
                'date': date,
                'slug': f'{date}-{slugify(e["text"])[:60].strip("-")}',
                'text': e['text'].strip(),
                'video': e.get('video') or None,
                'audio_path': e.get('audio_path') if isinstance(e.get('audio_path'), str) else None,
                'status': 'open',
                'results': [],
            }
        elif e['type'] in ('ask_done', 'ask_reopen') and e.get('ask') in rows:
            rows[e['ask']]['status'] = 'done' if e['type'] == 'ask_done' else 'reopened'
    return sorted(rows.values(), key=lambda r: (r['date'], r['slug']))


# --- rendering ---------------------------------------------------------------------------------


def _fm(pairs: list[tuple[str, object]]) -> str:
    lines = ['---']
    for key, value in pairs:
        if value is None or value == [] or value == '':
            continue
        if isinstance(value, list):
            lines.append(f'{key}: [{", ".join(str(v) for v in value)}]')
        elif isinstance(value, str) and (':' in value or value.startswith(('"', '[', '-', '#'))):
            lines.append(f'{key}: {json.dumps(value, ensure_ascii=False)}')
        else:
            lines.append(f'{key}: {value}')
    lines.append('---')
    return '\n'.join(lines) + '\n'


def render_video(video: dict, reaction: State | None) -> str:
    r = reaction or State()
    kinds = {c.get('kind') for c in video['claims']}
    claims_kind = None
    if kinds:
        claims_kind = 'news' if kinds <= {'news'} else 'evergreen'  # any evergreen claim keeps the note alive
    fm = _fm(
        [
            ('id', video['id']),
            ('title', video['title']),
            ('channel', slugify(video['channel']) if video['channel'] else None),
            ('topics', video['topics']),
            ('published', video['published']),
            ('exposure', r.exposure),
            ('disputed', 'true' if r.disputed else None),
            ('rating', r.rating),
            ('claims_kind', claims_kind),
            ('url', video['url']),
        ]
    )
    head = []
    if video['channel']:
        head.append(f'Channel: [[channels/{slugify(video["channel"])}]]')
    if video['topics']:
        head.append('Topics: ' + ', '.join(f'[[topics/{t}]]' for t in video['topics']))
    body = [f'# {video["title"]}', '']
    if head:
        body += [' · '.join(head), '']
    for n in r.notes:
        if n['kind'] == 'audio_note' and n['position_s'] is not None:
            label = f'**Audio note @ {_mmss(n["position_s"])}:**'
        elif n['kind'] == 'audio_note':
            label = '**Audio note:**'
        elif n['position_s'] is not None:
            label = f'**Your note @ {_mmss(n["position_s"])}:**'
        else:
            label = '**Your note:**'
        body.append(f'{label} {_q(n["text"])}')
    if r.notes:
        body.append('')
    body.append('## Key claims')
    if video['claims']:
        body += [f'- {c["text"]}' + (' _(news)_' if c.get('kind') == 'news' else '') for c in video['claims']]
    else:
        body.append('_no claims extracted yet_')
    if video['references']:
        body += ['', '## References']
        for ref in video['references']:
            kind = ref.get('kind') or 'ref'
            text = f'[{ref["text"]}]({ref["url"]})' if ref.get('url') else ref['text']
            body.append(f'- {kind}: {text}')
    return fm + '\n'.join(body) + '\n'


def _examples(vids: list[dict], rx: dict[str, State]) -> tuple[list[str], list[str], list[str]]:
    liked, disliked, seen = [], [], []
    for v in vids:
        r = rx.get(v['id'])
        rating = r.rating if r else None
        line = f'- [[videos/{v["id"]}]]' + (f' ({rating})' if rating is not None else '') + f' — {v["title"]}'
        if rating is not None and rating >= LIKED_MIN:
            liked.append(line)
        elif rating is not None and rating <= DISLIKED_MAX:
            disliked.append(line)
        elif r and r.exposure in ('finished', 'skipped'):
            seen.append(line)
    return liked, disliked, seen


def _trend(vids: list[dict], rx: dict[str, State]) -> tuple[str, str | None, str | None]:
    """(trend, last_consumed, level). Trend from the two most recent ratings; level is a coarse
    placeholder until prose generation exists."""
    rated = sorted(
        ((rx[v['id']].rated_at, rx[v['id']].rating) for v in vids if v['id'] in rx and rx[v['id']].rating),
    )
    consumed = [rx[v['id']].last_ts[:10] for v in vids if v['id'] in rx and rx[v['id']].exposure != 'queued']
    last = max(consumed) if consumed else None
    if len(rated) >= 2:
        trend = 'rising' if rated[-1][1] > rated[-2][1] else 'fading' if rated[-1][1] < rated[-2][1] else 'steady'
    else:
        trend = 'steady'
    avg = sum(r for _, r in rated) / len(rated) if rated else None
    level = None if avg is None else 'advanced' if avg >= 8 else 'intermediate' if avg >= 5 else 'beginner'
    return trend, last, level


def _by_rating(vids: list[dict], rx: dict[str, State]) -> list[dict]:
    def key(v: dict) -> tuple[int, str, str]:
        r = rx.get(v['id'])
        return (-(r.rating or 0) if r else 0, -(len(r.notes) if r else 0) and 0, v['id'])

    return sorted(vids, key=key)


def render_topic(slug: str, name: str, vids: list[dict], rx: dict[str, State], open_asks: list[dict]) -> str:
    vids = _by_rating(vids, rx)
    liked, disliked, seen = _examples(vids, rx)
    trend, last, level = _trend(vids, rx)
    fm = _fm([('slug', slug), ('name', name), ('level', level), ('trend', trend), ('last_consumed', last)])
    body = [f'# {name}', '', f'{len(vids)} video(s) · {GENERATED}', '']
    body += ['## Liked', *(liked or ['- _none yet_']), '']
    body += ['## Disliked', *(disliked or ['- _none yet_']), '']
    if seen:
        body += ['## Seen without rating', *seen, '']
    if open_asks:
        body += ['## Open asks', *(f'- [[asks/{a["slug"]}]]' for a in open_asks), '']
    return fm + '\n'.join(body).rstrip('\n') + '\n'


def render_channel(slug: str, name: str, vids: list[dict], rx: dict[str, State]) -> str:
    vids = _by_rating(vids, rx)
    liked, disliked, seen = _examples(vids, rx)
    ratings = [rx[v['id']].rating for v in vids if v['id'] in rx and rx[v['id']].rating is not None]
    trust = None
    if ratings:
        avg = sum(ratings) / len(ratings)
        trust = 'trusted' if avg >= LIKED_MIN else 'distrusted' if avg <= DISLIKED_MAX else 'neutral'
    topics = sorted({t for v in vids for t in v['topics']})
    fm = _fm([('slug', slug), ('name', name), ('trust', trust), ('ratings', len(ratings)), ('videos', len(vids))])
    body = [f'# {name}', '', f'{len(vids)} video(s) · {GENERATED}', '']
    if topics:
        body += ['Topics: ' + ', '.join(f'[[topics/{t}]]' for t in topics), '']
    body += ['## Good', *(liked or ['- _none yet_']), '']
    body += ['## Bad', *(disliked or ['- _none yet_']), '']
    if seen:
        body += ['## Seen without rating', *seen, '']
    return fm + '\n'.join(body).rstrip('\n') + '\n'


def render_ask(ask: dict) -> str:
    fm = _fm([('id', ask['id']), ('date', ask['date']), ('status', ask['status']), ('video', ask['video'])])
    body = [f'# {ask["text"]}', '']
    if ask['video']:
        body += [f'Asked from [[videos/{ask["video"]}]]', '']
    if ask.get('audio_path'):
        body += [f'Recorded as audio: [{Path(ask["audio_path"]).name}](../../{ask["audio_path"]})', '']
    body += ['## Results', *(ask['results'] or ['- _none yet_'])]
    return fm + '\n'.join(body) + '\n'


def render_profile(topics: dict[str, dict], channels: dict[str, dict], rx: dict[str, State]) -> str:
    """Deterministic skeleton synthesized from rating evidence; an LLM-prose pass can refine it later."""

    def stats(vids: list[dict]) -> tuple[float | None, int, int]:
        ratings = [rx[v['id']].rating for v in vids if v['id'] in rx and rx[v['id']].rating is not None]
        seen = sum(1 for v in vids if v['id'] in rx and rx[v['id']].exposure != 'queued')
        return (sum(ratings) / len(ratings) if ratings else None, len(ratings), seen)

    want, done, level_lines = [], [], []
    for slug, t in sorted(topics.items(), key=lambda kv: (-(stats(kv[1]['videos'])[0] or 0), kv[0])):
        avg, n, _ = stats(t['videos'])
        trend, _, level = _trend(t['videos'], rx)
        if avg is None:
            continue
        if avg >= LIKED_MIN:
            want.append(f'- [[topics/{slug}]] (level: {level}, {trend}; avg {avg:.1f} over {n})')
        elif avg <= DISLIKED_MAX:
            done.append(f'- [[topics/{slug}]] — avg {avg:.1f} over {n} rating(s)')
        level_lines.append(f'- {slug}: {level}')
    trusted, distrusted = [], []
    for slug, c in sorted(channels.items(), key=lambda kv: (-(stats(kv[1]['videos'])[0] or 0), kv[0])):
        avg, n, _ = stats(c['videos'])
        if avg is None:
            continue
        if avg >= LIKED_MIN:
            trusted.append(f'[[channels/{slug}]] ({avg:.1f}/{n})')
        elif avg <= DISLIKED_MAX:
            distrusted.append(f'[[channels/{slug}]] ({avg:.1f}/{n})')
    finished = sum(1 for r in rx.values() if r.exposure == 'finished')
    skipped = sum(1 for r in rx.values() if r.exposure == 'skipped')
    sections = {
        'Want more': want or ['- _no topic rated ≥7 yet_'],
        'Done with': done or ['- _no topic rated ≤4 yet_'],
        'Formats': [f'- finished {finished}, skipped {skipped} (no format preference derived yet; see rules.md)'],
        'Channels': [
            '- trusted: ' + (', '.join(trusted) or '_none yet_'),
            '- distrusted: ' + (', '.join(distrusted) or '_none yet_'),
        ],
        'Level': level_lines or ['- _unknown_'],
        'Languages': ['- en, ru; others via translation'],
    }
    body = ['# Profile', '', GENERATED, '']
    for name in PROFILE_SECTIONS:
        body += [f'## {name}', *sections[name], '']
    return '\n'.join(body).rstrip('\n') + '\n'


# --- rebuild -----------------------------------------------------------------------------------


GENERATED_SUBTREES = ('videos', 'topics', 'channels', 'asks')
GENERATED_FILES = ('profile.md',)


def rebuild(out_root: Path) -> dict[str, int]:
    """Regenerate out/kb/ from events + per-video artifacts. Idempotent; never touches rules.md or
    research/. Atomic: everything is rendered into a sibling out/kb.tmp-<pid>/ first, then each
    generated subtree (videos/ topics/ channels/ asks/) and profile.md is swapped in by rename; an
    exception before the swap leaves the live vault untouched."""
    kb = out_root / KB_DIR
    kb.mkdir(parents=True, exist_ok=True)
    rules = kb / 'rules.md'
    if not rules.exists():
        rules.write_text(RULES_HEADER)

    try:
        events = load_events(out_root)
    except (json.JSONDecodeError, OSError) as exc:
        log.warning('events.jsonl unreadable (%s); rebuilding from artifacts only', exc)
        events = []
    videos = load_videos(out_root)
    rx = reactions(events)
    ask_rows = asks(events)

    topics: dict[str, dict] = {}
    channels: dict[str, dict] = {}
    for v in videos.values():
        for slug in v['topics']:
            topics.setdefault(slug, {'name': v['topic_names'][slug], 'videos': []})['videos'].append(v)
        if v['channel']:
            channels.setdefault(slugify(v['channel']), {'name': v['channel'], 'videos': []})['videos'].append(v)

    open_asks = [a for a in ask_rows if a['status'] != 'done']
    files: dict[str, str] = {'profile.md': render_profile(topics, channels, rx)}
    for vid, v in videos.items():
        files[f'videos/{vid}.md'] = render_video(v, rx.get(vid))
    for slug, t in topics.items():
        related = [a for a in open_asks if slug in slugify(a['text'])]
        files[f'topics/{slug}.md'] = render_topic(slug, t['name'], t['videos'], rx, related)
    for slug, c in channels.items():
        files[f'channels/{slug}.md'] = render_channel(slug, c['name'], c['videos'], rx)
    for a in ask_rows:
        files[f'asks/{a["slug"]}.md'] = render_ask(a)

    _swap_in(kb, out_root / f'{KB_DIR}.tmp-{os.getpid()}', files)
    return {
        'videos': len(videos),
        'topics': len(topics),
        'channels': len(channels),
        'asks': len(ask_rows),
        'events': len(events),
    }


def _swap_in(kb: Path, tmp: Path, files: dict[str, str]) -> None:
    """Write `files` under `tmp`, then rename each generated subtree/file into `kb` (the previous
    ones move into tmp/ and are deleted with it). tmp is always removed."""
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        for sub in GENERATED_SUBTREES:
            (tmp / sub).mkdir(parents=True)
        for rel, text in files.items():
            (tmp / rel).write_text(text)
        prev = tmp / 'prev'
        prev.mkdir()
        for name in (*GENERATED_SUBTREES, *GENERATED_FILES):
            if (kb / name).exists():
                os.replace(kb / name, prev / name)
            if (tmp / name).exists():
                os.replace(tmp / name, kb / name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- reading -----------------------------------------------------------------------------------


def _target(link: str) -> str:
    link = link.strip()
    if link.startswith('[[') and link.endswith(']]'):
        link = link[2:-2]
    link = link.split('|', 1)[0].split('#', 1)[0].strip()
    return link.removesuffix('.md')


def show(out_root: Path, link: str) -> str | None:
    """Note text for a wikilink target such as `videos/abc123` or `[[topics/rust-async]]`; None if absent."""
    kb = (out_root / KB_DIR).resolve()
    path = (kb / f'{_target(link)}.md').resolve()
    if kb not in path.parents or not path.is_file():
        return None
    return path.read_text()


def links_in(text: str) -> list[str]:
    seen: list[str] = []
    for m in LINK_RE.finditer(text):
        t = _target(m.group(1))
        if t not in seen:
            seen.append(t)
    return seen


def context(out_root: Path, purpose: str, topics: list[str] | None = None, budget_chars: int = 20_000) -> str:
    """Prompt context: rules.md verbatim (always, even over budget), then profile.md, then the requested
    topic notes, then whatever they link to breadth-first until the budget is spent. `purpose` is
    rank|assess and currently only labels the section header."""
    parts: list[str] = []
    rules = show(out_root, 'rules') or ''
    if rules.strip():
        parts.append(rules.rstrip('\n') + '\n')
    used = sum(len(p) for p in parts)

    queue: deque[str] = deque(['profile', *(f'topics/{slugify(t)}' for t in topics or [])])
    done: set[str] = set()
    while queue:
        target = queue.popleft()
        if target in done or target == 'rules':
            continue
        done.add(target)
        text = show(out_root, target)
        if text is None:
            continue
        block = f'<!-- {purpose}: {target} -->\n{text.rstrip()}\n'
        if used + len(block) > budget_chars:
            continue
        parts.append(block)
        used += len(block)
        queue.extend(t for t in links_in(text) if t not in done)
    return '\n'.join(parts)


# --- CLI ---------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--out', type=Path, default=Path('out'), help='output root holding feedback/, agents/, kb/')
    ap = argparse.ArgumentParser(
        prog='vsum-kb', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, parents=[common]
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('rebuild', help='regenerate out/kb/ (never touches rules.md)', parents=[common])
    p_show = sub.add_parser('show', help='print a note by wikilink target, e.g. videos/abc123', parents=[common])
    p_show.add_argument('link')
    p_ctx = sub.add_parser('context', help='assemble prompt context by following links', parents=[common])
    p_ctx.add_argument('--for', dest='purpose', choices=('rank', 'assess'), required=True)
    p_ctx.add_argument('--topics', default='', help='comma-separated topic slugs')
    p_ctx.add_argument('--budget-chars', type=int, default=20_000)
    args = ap.parse_args(argv)

    if args.cmd == 'rebuild':
        counts = rebuild(args.out)
        print(' '.join(f'{k}={v}' for k, v in counts.items()))
        return 0
    if args.cmd == 'show':
        text = show(args.out, args.link)
        if text is None:
            print(f'no note for {args.link!r} under {args.out / KB_DIR}')
            return 1
        print(text, end='')
        return 0
    topics = [t.strip() for t in args.topics.split(',') if t.strip()]
    print(context(args.out, args.purpose, topics, args.budget_chars), end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
