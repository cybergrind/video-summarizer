"""Transcribe stage: wrap whisper to produce a timestamped transcript."""

import json
import logging
import os
from pathlib import Path

from video_summarizer._run import run


log = logging.getLogger(__name__)

# faster-whisper CLI; shares OpenAI-whisper's flags and emits JSON with timestamps.
DEFAULT_WHISPER_CMD = 'whisper-ctranslate2'

TRANSCRIPT_JSON = 'transcript.json'
TRANSCRIPT_TXT = 'transcript.txt'


def _timestamp(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def _gpu_env() -> dict[str, str] | None:
    """Put the bundled CUDA wheels (nvidia-cublas-cu12 / nvidia-cudnn-cu12) on
    LD_LIBRARY_PATH so ctranslate2 can load libcublas/libcudnn. Returns None if
    they aren't installed (then we rely on system CUDA libs being on the path)."""
    dirs = []
    for module in ('nvidia.cublas.lib', 'nvidia.cudnn.lib'):
        try:
            dirs.extend(__import__(module, fromlist=['']).__path__)
        except ImportError:
            continue
    if not dirs:
        return None
    env = dict(os.environ)
    env['LD_LIBRARY_PATH'] = os.pathsep.join([*dirs, env.get('LD_LIBRARY_PATH', '')])
    return env


def transcribe(
    audio: Path,
    run_dir: Path,
    model: str = 'large-v3-turbo',
    whisper_cmd: str = DEFAULT_WHISPER_CMD,
    device: str = 'cuda',
    force: bool = False,
) -> Path:
    """Transcribe `audio` with whisper into run_dir/transcript.{json,txt}.

    Returns the path to transcript.txt (timestamped, human-readable). Persists a
    normalized transcript.json (segments: start, end, text) alongside it. Skips
    work if the transcript already exists, unless `force` is set.
    """
    transcript_txt = run_dir / TRANSCRIPT_TXT
    transcript_json = run_dir / TRANSCRIPT_JSON
    if transcript_txt.exists() and transcript_json.exists() and not force:
        log.info('Transcript cached: %s', transcript_txt)
        return transcript_txt

    log.info('Transcribing %s (model=%s, device=%s)', audio.name, model, device)
    # whisper writes <stem>.json into --output_dir; for audio.mp3 that's audio.json.
    cmd = [
        *whisper_cmd.split(),
        str(audio),
        '--model',
        model,
        '--device',
        device,
        '--output_format',
        'json',
        '--output_dir',
        str(run_dir),
    ]
    try:
        run(cmd, env=None if device == 'cpu' else _gpu_env())
    except RuntimeError as exc:
        if device == 'cpu':
            raise
        # Typically CUDA out of memory (desktop apps holding VRAM) or CUDA init
        # failure. Fall back to the CPU rather than failing the whole job.
        log.warning('whisper failed on %s (%s); retrying on cpu', device, str(exc).strip().splitlines()[-1])
        cmd[cmd.index('--device') + 1] = 'cpu'
        run(cmd)

    # whisper-ctranslate2 can exit 0 even when CUDA init fails, leaving no output.
    raw_json = run_dir / f'{audio.stem}.json'
    if not raw_json.exists():
        raise RuntimeError(
            f'whisper produced no output ({raw_json} missing). '
            f'On GPU this usually means CUDA libs failed to load — try --whisper-device cpu.'
        )
    raw = json.loads(raw_json.read_text())
    segments = [
        {'start': seg['start'], 'end': seg['end'], 'text': seg['text'].strip()} for seg in raw.get('segments', [])
    ]
    transcript_json.write_text(json.dumps(segments, ensure_ascii=False, indent=2))
    transcript_txt.write_text(''.join(f'[{_timestamp(seg["start"])}] {seg["text"]}\n' for seg in segments))
    log.info('Transcribed %d segments → %s', len(segments), transcript_txt)
    return transcript_txt
