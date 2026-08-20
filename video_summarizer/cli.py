"""Command-line entry point: parse args and orchestrate the pipeline."""

import argparse
import logging
import sys
from pathlib import Path

from video_summarizer import __version__
from video_summarizer.download import DEFAULT_COOKIES_FROM_BROWSER
from video_summarizer.pipeline import process
from video_summarizer.summarize import DEFAULT_AGENT_CMD, DEFAULT_AGENT_TIMEOUT
from video_summarizer.transcribe import DEFAULT_WHISPER_CMD


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='vsum',
        description='Download a video, transcribe it, and produce a structured HTML summary.',
    )
    parser.add_argument('url', help='video URL (anything yt-dlp accepts)')
    parser.add_argument('--out', type=Path, default=Path('out'), help='output root (default: ./out)')
    parser.add_argument(
        '--whisper-model',
        default='large-v3-turbo',
        help='whisper model: tiny|base|small|medium|large (default: large-v3-turbo)',
    )
    parser.add_argument(
        '--whisper-cmd',
        default=DEFAULT_WHISPER_CMD,
        help=f'whisper CLI to invoke (default: {DEFAULT_WHISPER_CMD!r})',
    )
    parser.add_argument(
        '--whisper-device',
        default='cuda',
        help='whisper device: auto|cpu|cuda (default: cuda)',
    )
    parser.add_argument(
        '--cookies-from-browser',
        default=DEFAULT_COOKIES_FROM_BROWSER,
        help=f'yt-dlp cookies spec BROWSER[+KEYRING][:PROFILE_PATH] (default: {DEFAULT_COOKIES_FROM_BROWSER!r})',
    )
    parser.add_argument(
        '--agent-cmd',
        default=DEFAULT_AGENT_CMD,
        help='custom summarizer command; prompt + transcript on stdin, writes the target file '
        f'or prints HTML to stdout (default: {DEFAULT_AGENT_CMD!r})',
    )
    parser.add_argument(
        '--agent-timeout',
        type=float,
        default=DEFAULT_AGENT_TIMEOUT,
        help=f'seconds before the summarizer is killed (default: {DEFAULT_AGENT_TIMEOUT})',
    )
    parser.add_argument('--transcript-only', action='store_true', help='stop after transcription (no summary)')
    parser.add_argument('--force', action='store_true', help='ignore cached artifacts and re-run every stage')
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', datefmt='%H:%M:%S'
    )

    artifact = process(
        args.url,
        args.out,
        cookies_from_browser=args.cookies_from_browser,
        whisper_model=args.whisper_model,
        whisper_cmd=args.whisper_cmd,
        whisper_device=args.whisper_device,
        agent_cmd=args.agent_cmd,
        agent_timeout=args.agent_timeout,
        transcript_only=args.transcript_only,
        force=args.force,
    )
    print(artifact)
    return 0


if __name__ == '__main__':
    sys.exit(main())
