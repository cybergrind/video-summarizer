"""Download stage: wrap yt-dlp to extract audio, authenticating via browser cookies."""

import json
import logging
import re
from pathlib import Path

from video_summarizer._run import run


log = logging.getLogger(__name__)

AUDIO_FORMAT = 'mp3'
AUDIO_NAME = f'audio.{AUDIO_FORMAT}'
META_NAME = 'meta.json'
SLUG_MAX = 40
_NON_WORD = re.compile(r'[^\w]+')

# Default Brave user-data dir on Linux; yt-dlp reads cookies from its Default profile.
DEFAULT_BRAVE_DIR = Path.home() / '.config' / 'BraveSoftware' / 'Brave-Browser'
# yt-dlp --cookies-from-browser spec: BROWSER[+KEYRING][:PROFILE_PATH].
DEFAULT_COOKIES_FROM_BROWSER = f'brave+gnomekeyring:{DEFAULT_BRAVE_DIR}'


def _base_args(cookies_from_browser: str) -> list[str]:
    """yt-dlp args common to every invocation: no playlist, cookies, and the EJS
    remote solver YouTube currently needs to pass its JS ('n') challenge.

    Runs yt-dlp through `uvx yt-dlp@latest` rather than pinning it as a project
    dependency: YouTube breaks old yt-dlp releases within weeks (403s on media
    downloads), so every invocation resolves the newest release. secretstorage
    is needed to read cookies from the GNOME keyring."""
    return [
        'uvx',
        '--with',
        'secretstorage',
        'yt-dlp@latest',
        '--no-playlist',
        '--cookies-from-browser',
        cookies_from_browser,
        '--remote-components',
        'ejs:github',
    ]


def _probe(url: str, cookies_from_browser: str) -> tuple[str, str]:
    """Return (video_id, title) from yt-dlp metadata, without downloading."""
    cmd = [*_base_args(cookies_from_browser), '--skip-download', '--print', '%(id)s\t%(title)s', url]
    out = run(cmd).stdout.strip()
    video_id, _, title = out.partition('\t')
    return video_id, title or video_id


def slugify(title: str, limit: int = SLUG_MAX) -> str:
    """Short, filesystem-friendly form of a title: lowercase, runs of anything
    that isn't a letter/digit (Unicode-aware) become '-', cut to `limit` chars."""
    slug = _NON_WORD.sub('-', title.lower()).strip('-')
    return slug[:limit].rstrip('-')


def run_dir_for(out_root: Path, video_id: str, title: str) -> Path:
    """out_root/<video_id>-<slug>. Reuses an existing out_root/<video_id> or
    out_root/<video_id>-* so earlier runs (and cached artifacts) are found."""
    for existing in (out_root / video_id, *sorted(out_root.glob(f'{video_id}-*'))):
        if existing.is_dir():
            return existing
    slug = slugify(title)
    return out_root / (f'{video_id}-{slug}' if slug else video_id)


def download_audio(
    url: str,
    out_root: Path,
    cookies_from_browser: str = DEFAULT_COOKIES_FROM_BROWSER,
    force: bool = False,
) -> Path:
    """Download `url`'s audio into out_root/<video-id>-<title-slug>/ and return the audio path.

    Uses yt-dlp with cookies from the browser, per the yt-dlp
    `--cookies-from-browser` spec (default: brave via the GNOME keyring). Skips
    work if the audio already exists, unless `force` is set. Accepts any URL
    yt-dlp accepts. Records the video title in meta.json for the web UI.
    """
    log.info('Resolving %s', url)
    video_id, title = _probe(url, cookies_from_browser)
    run_dir = run_dir_for(out_root, video_id, title)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / META_NAME).write_text(json.dumps({'id': video_id, 'title': title, 'url': url}, ensure_ascii=False))
    audio = run_dir / AUDIO_NAME

    if audio.exists() and not force:
        log.info('Audio cached: %s', audio)
        return audio

    log.info('Downloading audio for %r', title)
    cmd = [
        *_base_args(cookies_from_browser),
        '-x',
        '--audio-format',
        AUDIO_FORMAT,
        '-o',
        str(run_dir / 'audio.%(ext)s'),
    ]
    if force:
        cmd.append('--force-overwrites')
    cmd.append(url)
    run(cmd)

    if not audio.exists():
        raise RuntimeError(f'yt-dlp finished but {audio} is missing')
    log.info('Downloaded %s', audio)
    return audio
