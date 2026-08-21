from pathlib import Path

import pytest

from video_summarizer import sources
from video_summarizer.sources import Candidate, Context


RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
 <yt:channelId>UCabc</yt:channelId>
 <title>Theo - t3.gg</title>
 <entry>
  <id>yt:video:vid1</id>
  <yt:videoId>vid1</yt:videoId>
  <yt:channelId>UCabc</yt:channelId>
  <title>First video</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=vid1"/>
  <author><name>Theo - t3.gg</name></author>
  <published>2026-08-19T10:00:00+00:00</published>
 </entry>
 <entry>
  <yt:videoId>vid2</yt:videoId>
  <yt:channelId>UCabc</yt:channelId>
  <title>Second video</title>
  <author><name>Theo - t3.gg</name></author>
  <published>2026-08-18T10:00:00+00:00</published>
 </entry>
</feed>"""


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / 'kb'
    for sub in ('videos', 'channels', 'topics'):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    (vault / 'channels' / 'theo-t3-gg.md').write_text(
        '---\nslug: theo-t3-gg\nname: Theo - t3.gg\ntrust: trusted\n---\n'
    )
    (vault / 'channels' / 'meh.md').write_text('---\nslug: meh\nname: Meh\ntrust: neutral\nchannel_id: UCmeh\n---\n')
    (vault / 'videos' / 'liked1.md').write_text(
        '---\nid: liked1\ntitle: Great talk\nchannel: theo-t3-gg\nexposure: finished\nrating: 9\n---\n'
    )
    (vault / 'videos' / 'seen1.md').write_text('---\nid: seen1\ntitle: Seen\nexposure: skipped\n---\n')
    (vault / 'videos' / 'queued1.md').write_text('---\nid: queued1\ntitle: Q\nexposure: queued\n---\n')
    return vault


def _ctx(tmp_path: Path, yt_lines: dict[str, list[str]] | None = None, http: dict[str, bytes] | None = None) -> Context:
    yt_lines = yt_lines or {}
    http = http or {}
    calls: list[list[str]] = []

    def yt(args: list[str]) -> list[str]:
        calls.append(args)
        return yt_lines.get(args[-1], [])

    def fetch(url: str) -> bytes:
        if url not in http:
            raise OSError(f'no fixture for {url}')
        return http[url]

    ctx = Context(vault=_vault(tmp_path), yt=yt, http=fetch)
    ctx.calls = calls  # type: ignore[attr-defined]
    return ctx


def test_parse_rss():
    rows = sources.parse_rss(RSS, 'rss:theo')
    assert [c.id for c in rows] == ['vid1', 'vid2']
    assert rows[0].title == 'First video'
    assert rows[0].channel == 'Theo - t3.gg'
    assert rows[0].channel_id == 'UCabc'
    assert rows[0].published == '2026-08-19'
    assert rows[0].url == 'https://www.youtube.com/watch?v=vid1'
    assert rows[1].url == 'https://www.youtube.com/watch?v=vid2'  # no <link>: synthesized
    assert rows[0].source == 'rss:theo'
    assert rows[0].duration is None


def test_rss_subscriptions_uses_vault_ids_then_ytsubs(tmp_path: Path):
    ctx = _ctx(
        tmp_path,
        yt_lines={':ytsubs': ['s1\tTheo - t3.gg\tUCabc\t600\tSub video', 's2\tOther\tUCoth\tNA\tX']},
        http={sources.RSS_URL.format(channel_id=cid): RSS for cid in ('UCabc', 'UCmeh', 'UCoth')},
    )
    rows = sources.RssSubscriptions().fetch(ctx)
    assert sorted({c.source for c in rows}) == ['rss:meh', 'rss:other', 'rss:theo-t3-gg']
    assert ctx.calls[0][-1] == ':ytsubs'  # vault had only one id, so :ytsubs was consulted once
    assert len(ctx.calls) == 1


def test_trusted_channels_only_trusted(tmp_path: Path):
    ctx = _ctx(
        tmp_path,
        yt_lines={':ytsubs': ['s1\tTheo - t3.gg\tUCabc\t600\tSub video']},
        http={sources.RSS_URL.format(channel_id='UCabc'): RSS},
    )
    rows = sources.TrustedChannels().fetch(ctx)
    assert {c.source for c in rows} == {'trusted:theo-t3-gg'}
    assert sources.TrustedChannels().fetch(_ctx(tmp_path)) == []  # id unknown, no ytsubs -> nothing, no crash


def test_related_backcatalog_and_search(tmp_path: Path):
    ctx = _ctx(
        tmp_path,
        yt_lines={
            ':ytsubs': ['s1\tTheo - t3.gg\tUCabc\t600\tSub video'],
            sources.CHANNEL_VIDEOS_URL.format(channel_id='UCabc'): ['bc1\tTheo - t3.gg\tUCabc\t900\tOld one'],
            'ytsearch10:Great talk': ['rel1\tSomeone\tUCx\t1200\tGreat talk 2', 'liked1\tTheo\tUCabc\t1\tself'],
        },
    )
    rows = sources.Related().fetch(ctx)
    by_id = {c.id: c for c in rows}
    assert set(by_id) == {'bc1', 'rel1'}  # the seed itself is excluded
    assert by_id['bc1'].source == 'backcatalog:theo-t3-gg'
    assert '[[videos/liked1]]' in by_id['bc1'].evidence
    assert by_id['rel1'].source == 'related:liked1'
    assert by_id['rel1'].duration == 1200


def test_adapters_and_collect_survive_failures(tmp_path: Path):
    ctx = _ctx(tmp_path, yt_lines={':ytrec': ['r1\tCh\tUC1\t300\tRec'], ':ytsubs': ['s1\tCh\tUC1\t300\tSub']})

    class Boom:
        name = 'boom'

        def fetch(self, ctx):
            raise RuntimeError('down')

    def search(query: str, n: int, source: str) -> list[dict]:
        return [{'id': 't1', 'title': 'Trend vid', 'channel': 'News', 'duration': 400}]

    trends = sources.Trends([{'topic': 'elections', 'news': 'vote count'}], search)
    rows = sources.collect([sources.YtRec(), Boom(), sources.YtSubs(), trends], ctx)
    assert [(c.id, c.source) for c in rows] == [('r1', 'ytrec'), ('s1', 'ytsubs'), ('t1', 'trend:elections')]
    assert rows[2].evidence == 'trending: vote count'


def test_parse_rules():
    rules = '<!-- header -->\n- never recommend crypto\n- never channel: Max Katz\n- Never topic: crypto-prices\n'
    assert sources.parse_rules(rules) == {'channel': {'max-katz'}, 'topic': {'crypto-prices'}}
    assert sources.parse_rules('') == {'channel': set(), 'topic': set()}


def test_prefilter_rules(tmp_path: Path):
    vault = _vault(tmp_path)
    cands = [
        Candidate('seen1', 'vault says skipped', source='rss:a'),
        Candidate('liked1', 'vault says rated', source='rss:a'),
        Candidate('queued1', 'vault queued, still a candidate', source='rss:a', duration=600),
        Candidate('hist1', 'in yt history', source='rss:a'),
        Candidate('q1', 'already queued', source='rss:a'),
        Candidate('short', 'too short', source='rss:a', duration=60),
        Candidate('long', 'too long', source='rss:a', duration=10_000),
        Candidate('unknown-dur', 'no duration known', source='rss:a'),
        Candidate('de', 'german', source='rss:a', lang='de'),
        Candidate('bad-ch', 'from blocked channel', channel='Max Katz', source='rss:b'),
        Candidate('bad-topic', 'Crypto prices will moon', source='rss:b'),
        Candidate('bad-topic-src', 'Innocent title', source='trend:crypto prices'),
        Candidate('ok', 'Fine video', channel='Good', source='rss:a', duration=900, lang='en'),
    ]
    rules = '- never channel: max-katz\n- never topic: crypto-prices\n'
    kept = sources.prefilter(cands, vault, {'hist1'}, rules, {'q1'}, min_s=120, max_s=7200, langs={'en', 'ru'})
    assert [c.id for c in kept] == ['queued1', 'unknown-dur', 'ok']


def test_prefilter_dedupes_merging_sources(tmp_path: Path):
    cands = [
        Candidate('x', 'X', source='rss:a', duration=None, evidence='from rss'),
        Candidate('x', 'X', source='ytsubs', duration=500, channel='Ch'),
        Candidate('x', 'X', source='related:seed', evidence='title search'),
        Candidate('y', 'Y', source='ytrec'),
    ]
    kept = sources.prefilter(cands, None, set(), '', set())
    assert [c.id for c in kept] == ['x', 'y']
    x = kept[0]
    assert x.source == 'related:seed,rss:a,ytsubs'
    assert x.sources == ['related:seed', 'rss:a', 'ytsubs']
    assert x.duration == 500
    assert x.channel == 'Ch'
    assert x.evidence == 'from rss | title search'
    assert x.row()['sources'] == ['related:seed', 'rss:a', 'ytsubs']
    assert x.row()['url'] == 'https://www.youtube.com/watch?v=x'


@pytest.mark.parametrize(
    ('text', 'expected'),
    [('---\na: 1\nb: "x: y"\nc: [p, q]\n---\nbody', {'a': '1', 'b': 'x: y', 'c': '[p, q]'}), ('no fm', {})],
)
def test_frontmatter(tmp_path: Path, text: str, expected: dict):
    p = tmp_path / 'n.md'
    p.write_text(text)
    assert sources.frontmatter(p) == expected


def test_parse_rules_ignores_trailing_comments():
    rules = '- never channel: spam  # tag clickbait x3 (a, b, c)\n# just a comment\n- never topic: crypto # why\n'
    assert sources.parse_rules(rules) == {'channel': {'spam'}, 'topic': {'crypto'}}


def test_prefilter_counts_drop_reasons(tmp_path: Path):
    from collections import Counter

    vault = _vault(tmp_path)
    cands = [
        Candidate(id='seen1', title='Seen'),
        Candidate(id='short', title='Short', duration=30),
        Candidate(id='long', title='Long', duration=10_000),
        Candidate(id='fr', title='French', lang='fr'),
        Candidate(id='blocked', title='X', channel='Meh'),
        Candidate(id='topic', title='Crypto pump'),
        Candidate(id='ok', title='Fine', source='ytrec'),
        Candidate(id='ok', title='Fine', source='rss:a'),
    ]
    reasons: Counter[str] = Counter()
    kept = sources.prefilter(
        cands,
        vault,
        set(),
        '- never channel: meh\n- never topic: crypto',
        set(),
        max_s=7200,
        langs={'en'},
        reasons=reasons,
    )
    assert [c.id for c in kept] == ['ok']
    assert reasons == {
        'exposed': 1,
        'too-short': 1,
        'too-long': 1,
        'lang': 1,
        'rule-channel': 1,
        'rule-topic': 1,
        'duplicate': 1,
        'kept': 1,
    }


PROFILE = """# Profile
## Interest areas
- AI bubble / AI business skepticism (weight 5): financing loops.
- **GregTech: New Horizons** (weight 5): AE2 channels.
- Markets, macro & finance (weight 4): bonds.
- Generative image tooling (weight 1): ComfyUI.
## Preferred channels
- Foo (weight 9)
"""


def test_profile_areas_parses_weighted_bullets_heaviest_first():
    assert sources.profile_areas(PROFILE) == [
        'AI bubble',
        'GregTech: New Horizons',
        'Markets, macro & finance',
        'Generative image tooling',
    ]
    assert sources.profile_areas(PROFILE, n=2) == ['AI bubble', 'GregTech: New Horizons']
    assert sources.profile_areas('no bullets here') == []


def test_profile_search_queries_this_week_per_area(tmp_path: Path):
    url = sources.SEARCH_WEEK_URL.format(query='AI+bubble')
    ctx = _ctx(tmp_path, yt_lines={url: ['v1\tNew Channel\tUCnew\t1800\tAI bubble talk']})
    rows = sources.ProfileSearch(['AI bubble', 'GregTech']).fetch(ctx)
    assert [(c.id, c.source, c.channel_id) for c in rows] == [('v1', 'search:ai-bubble', 'UCnew')]
    assert 'AI bubble' in (rows[0].evidence or '')
    assert [c[-1] for c in ctx.calls] == [url, sources.SEARCH_WEEK_URL.format(query='GregTech')]
    assert all('sp=CAISAggD' in c[-1] for c in ctx.calls)


def test_parse_rss_keeps_full_published_timestamp():
    rows = sources.parse_rss(RSS, 'rss:theo')
    assert rows[0].published == '2026-08-19'
    assert rows[0].published_at == '2026-08-19T10:00:00+00:00'
    assert rows[0].row()['published_at'] == '2026-08-19T10:00:00+00:00'


def test_dedupe_fills_published_at_from_the_other_source():
    a = sources.Candidate(id='v', title='t', source='ytsubs')
    b = sources.Candidate(
        id='v', title='t', source='rss:x', published='2026-08-19', published_at='2026-08-19T10:00:00+00:00'
    )
    merged = sources.dedupe([a, b])
    assert merged[0].published_at == '2026-08-19T10:00:00+00:00'
    assert merged[0].published == '2026-08-19'


def test_prefilter_keeps_regional_language_tags():
    cands = [
        Candidate(id='us', title='US', lang='en-US'),
        Candidate(id='gb', title='GB', lang='EN_GB'),
        Candidate(id='ru', title='RU', lang='ru-RU'),
        Candidate(id='hi', title='HI', lang='hi-IN'),
    ]
    kept = sources.prefilter(cands, None, set(), '', set(), langs={'en', 'ru'})
    assert [c.id for c in kept] == ['us', 'gb', 'ru']


def test_primary_lang():
    assert sources.primary_lang('en-US') == 'en'
    assert sources.primary_lang('RU_ru') == 'ru'
    assert sources.primary_lang(' hi ') == 'hi'
