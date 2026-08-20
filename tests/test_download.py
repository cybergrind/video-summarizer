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
