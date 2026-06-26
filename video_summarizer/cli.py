"""Command-line entry point: parse args and orchestrate the pipeline."""

import argparse
import sys
from pathlib import Path

from video_summarizer import __version__
from video_summarizer.download import DEFAULT_COOKIES_FROM_BROWSER, download_audio
from video_summarizer.summarize import DEFAULT_AGENT_CMD, summarize
from video_summarizer.transcribe import DEFAULT_WHISPER_CMD, transcribe


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='vsum',
        description='Download a video, transcribe it, and produce a structured HTML summary.',
    )
    parser.add_argument('url', help='video URL (anything yt-dlp accepts)')
    parser.add_argument('--out', type=Path, default=Path('out'), help='output root (default: ./out)')
    parser.add_argument(
        '--whisper-model',
        default='small',
        help='whisper model: tiny|base|small|medium|large (default: small)',
    )
    parser.add_argument(
        '--whisper-cmd',
        default=DEFAULT_WHISPER_CMD,
        help=f'whisper CLI to invoke (default: {DEFAULT_WHISPER_CMD!r})',
    )
    parser.add_argument(
        '--whisper-device',
        default='auto',
        help='whisper device: auto|cpu|cuda (default: auto)',
    )
    parser.add_argument(
        '--cookies-from-browser',
        default=DEFAULT_COOKIES_FROM_BROWSER,
        help=f'yt-dlp cookies spec BROWSER[+KEYRING][:PROFILE_PATH] (default: {DEFAULT_COOKIES_FROM_BROWSER!r})',
    )
    parser.add_argument(
        '--agent-cmd',
        default=DEFAULT_AGENT_CMD,
        help=f'custom summarizer command; transcript on stdin, HTML on stdout (default: {DEFAULT_AGENT_CMD!r})',
    )
    parser.add_argument('--transcript-only', action='store_true', help='stop after transcription (no summary)')
    parser.add_argument('--force', action='store_true', help='ignore cached artifacts and re-run every stage')
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    audio = download_audio(args.url, args.out, cookies_from_browser=args.cookies_from_browser, force=args.force)
    run_dir = audio.parent
    transcript = transcribe(
        audio,
        run_dir,
        model=args.whisper_model,
        whisper_cmd=args.whisper_cmd,
        device=args.whisper_device,
        force=args.force,
    )

    if args.transcript_only:
        print(transcript)
        return 0

    summary = summarize(transcript, run_dir, agent_cmd=args.agent_cmd, force=args.force)
    print(summary)
    return 0


if __name__ == '__main__':
    sys.exit(main())
