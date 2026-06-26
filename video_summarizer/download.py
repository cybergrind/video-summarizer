"""Download stage: wrap yt-dlp to extract audio, authenticating via browser cookies."""

from pathlib import Path

from video_summarizer._run import run


AUDIO_FORMAT = 'mp3'
AUDIO_NAME = f'audio.{AUDIO_FORMAT}'

# Default Brave user-data dir on Linux; yt-dlp reads cookies from its Default profile.
DEFAULT_BRAVE_DIR = Path.home() / '.config' / 'BraveSoftware' / 'Brave-Browser'
# yt-dlp --cookies-from-browser spec: BROWSER[+KEYRING][:PROFILE_PATH].
DEFAULT_COOKIES_FROM_BROWSER = f'brave+gnomekeyring:{DEFAULT_BRAVE_DIR}'


def _base_args(cookies_from_browser: str) -> list[str]:
    """yt-dlp args common to every invocation: no playlist, cookies, and the EJS
    remote solver YouTube currently needs to pass its JS ('n') challenge."""
    return [
        'yt-dlp',
        '--no-playlist',
        '--cookies-from-browser',
        cookies_from_browser,
        '--remote-components',
        'ejs:github',
    ]


def _video_id(url: str, cookies_from_browser: str) -> str:
    cmd = [*_base_args(cookies_from_browser), '--skip-download', '--print', 'id', url]
    return run(cmd).stdout.strip()


def download_audio(
    url: str,
    out_root: Path,
    cookies_from_browser: str = DEFAULT_COOKIES_FROM_BROWSER,
    force: bool = False,
) -> Path:
    """Download `url`'s audio into out_root/<video-id>/ and return the audio path.

    Uses yt-dlp with cookies from the browser, per the yt-dlp
    `--cookies-from-browser` spec (default: brave via the GNOME keyring). Skips
    work if the audio already exists, unless `force` is set. Accepts any URL
    yt-dlp accepts.
    """
    run_dir = out_root / _video_id(url, cookies_from_browser)
    run_dir.mkdir(parents=True, exist_ok=True)
    audio = run_dir / AUDIO_NAME

    if audio.exists() and not force:
        return audio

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
    return audio
