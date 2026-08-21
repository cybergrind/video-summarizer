from dataclasses import dataclass
from pathlib import Path

from video_summarizer.download import run_dir_for, slugify


def test_slugify_is_short_lowercase_and_unicode_aware():
    assert slugify('Fishbowl Wives / Kissing Scene — Sakura!') == 'fishbowl-wives-kissing-scene-sakura'
    assert slugify('Как это работает: часть 2') == 'как-это-работает-часть-2'
    assert len(slugify('word ' * 30)) <= 40
    assert not slugify('word-' * 20).endswith('-')
    assert slugify('!!!') == ''


def test_run_dir_for_uses_id_and_slug(tmp_path: Path):
    assert run_dir_for(tmp_path, 'abc', 'My Title') == tmp_path / 'abc-my-title'
    assert run_dir_for(tmp_path, 'abc', '???') == tmp_path / 'abc'


def test_run_dir_for_reuses_existing_dirs(tmp_path: Path):
    (tmp_path / 'abc').mkdir()
    assert run_dir_for(tmp_path, 'abc', 'My Title') == tmp_path / 'abc'
    (tmp_path / 'xyz-old-title').mkdir()
    assert run_dir_for(tmp_path, 'xyz', 'New Title') == tmp_path / 'xyz-old-title'


def _fake_run(stdout: str):
    @dataclass
    class Done:
        stdout: str

    def run(cmd, **_):
        run.cmd = cmd
        return Done(stdout)

    return run


def test_probe_captures_upload_date_and_channel(monkeypatch):
    from video_summarizer import download

    fake = _fake_run('vid1\tA title\t20260801\tSome Channel\n')
    monkeypatch.setattr(download, 'run', fake)
    video_id, title, upload_date, channel, published_at = download._probe('https://x/y', 'brave')
    assert (video_id, title, upload_date, channel, published_at) == (
        'vid1',
        'A title',
        '20260801',
        'Some Channel',
        None,
    )
    assert '%(id)s\t%(title)s\t%(upload_date)s\t%(channel)s\t%(timestamp)s' in fake.cmd


def test_probe_maps_na_to_none_and_unpacks_as_two(monkeypatch):
    from video_summarizer import download

    monkeypatch.setattr(download, 'run', _fake_run('vid1\tT\tNA\tNA\n'))
    video_id, title, *rest = download._probe('u', 'b')
    assert (video_id, title) == ('vid1', 'T')
    assert rest == [None, None, None]


def test_download_audio_persists_upload_date_and_channel(tmp_path: Path, monkeypatch):
    import json

    from video_summarizer import download

    monkeypatch.setattr(download, '_probe', lambda url, c: ('vid1', 'T', '20260801', 'Ch', None))
    monkeypatch.setattr(download, 'run', lambda cmd, **_: (tmp_path / 'vid1-t' / 'audio.mp3').write_bytes(b'x'))
    download.download_audio('https://x/y', tmp_path)
    meta = json.loads((tmp_path / 'vid1-t' / 'meta.json').read_text())
    assert meta == {
        'id': 'vid1',
        'title': 'T',
        'url': 'https://x/y',
        'upload_date': '20260801',
        'channel': 'Ch',
        'published_at': None,
    }


def test_download_audio_persists_null_upload_date(tmp_path: Path, monkeypatch):
    import json

    from video_summarizer import download

    monkeypatch.setattr(download, '_probe', lambda url, c: ('vid1', 'T', None, None, None))
    (tmp_path / 'vid1-t').mkdir()
    (tmp_path / 'vid1-t' / 'audio.mp3').write_bytes(b'x')  # cached -> no yt-dlp call
    download.download_audio('https://x/y', tmp_path)
    meta = json.loads((tmp_path / 'vid1-t' / 'meta.json').read_text())
    assert meta['upload_date'] is None
    assert meta['channel'] is None


def test_download_audio_never_uses_a_proxy(tmp_path: Path, monkeypatch):
    """Audio is always fetched directly: an explicit empty --proxy makes yt-dlp
    ignore HTTP(S)_PROXY/ALL_PROXY from the environment."""
    from video_summarizer import download

    seen: list[list[str]] = []

    def fake_run(cmd, **_):
        seen.append(list(cmd))
        (tmp_path / 'vid1-t' / 'audio.mp3').write_bytes(b'x')

    monkeypatch.setenv('HTTPS_PROXY', 'socks5h://should-not-be-used:1080')
    monkeypatch.setattr(download, '_probe', lambda url, c: ('vid1', 'T', None, None, None))
    monkeypatch.setattr(download, 'run', fake_run)
    download.download_audio('https://x/y', tmp_path)
    cmd = seen[0]
    assert cmd[cmd.index('--proxy') + 1] == ''
    assert 'should-not-be-used' not in ' '.join(cmd)


def test_probe_captures_timestamp_as_published_at(monkeypatch):
    from video_summarizer import download

    fake = _fake_run('vid1\tA title\t20260801\tSome Channel\t1754042400\n')
    monkeypatch.setattr(download, 'run', fake)
    assert download._probe('https://x/y', 'brave')[2:] == ('20260801', 'Some Channel', '2025-08-01T10:00:00+00:00')
    assert '%(timestamp)s' in fake.cmd[-2]
    monkeypatch.setattr(download, 'run', _fake_run('vid1\tT\t20260801\tCh\tNA\n'))
    assert download._probe('u', 'b')[4] is None


def test_download_audio_persists_published_at(tmp_path: Path, monkeypatch):
    import json

    from video_summarizer import download

    monkeypatch.setattr(download, '_probe', lambda url, c: ('vid1', 'T', '20260801', 'Ch', '2025-08-01T10:00:00+00:00'))
    (tmp_path / 'vid1-t').mkdir()
    (tmp_path / 'vid1-t' / 'audio.mp3').write_bytes(b'x')
    download.download_audio('https://x/y', tmp_path)
    meta = json.loads((tmp_path / 'vid1-t' / 'meta.json').read_text())
    assert meta['upload_date'] == '20260801'
    assert meta['published_at'] == '2025-08-01T10:00:00+00:00'
