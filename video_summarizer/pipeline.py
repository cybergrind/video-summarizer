"""Orchestrate the three stages: download -> transcribe -> summarize."""

import logging
from pathlib import Path

from video_summarizer.claims import extract_claims_safe
from video_summarizer.download import DEFAULT_COOKIES_FROM_BROWSER, download_audio
from video_summarizer.segments import extract_segments_safe
from video_summarizer.summarize import DEFAULT_AGENT_CMD, DEFAULT_AGENT_TIMEOUT, summarize
from video_summarizer.transcribe import DEFAULT_WHISPER_CMD, transcribe


log = logging.getLogger(__name__)


def process(
    url: str,
    out_root: Path,
    *,
    cookies_from_browser: str = DEFAULT_COOKIES_FROM_BROWSER,
    whisper_model: str = 'large-v3-turbo',
    whisper_cmd: str = DEFAULT_WHISPER_CMD,
    whisper_device: str = 'cuda',
    agent_cmd: str = DEFAULT_AGENT_CMD,
    agent_timeout: float = DEFAULT_AGENT_TIMEOUT,
    transcript_only: bool = False,
    force: bool = False,
) -> Path:
    """Run the full pipeline for `url`, returning the final artifact path
    (transcript.txt when transcript_only, else summary.html)."""
    log.info('Pipeline start: %s', url)
    audio = download_audio(url, out_root, cookies_from_browser=cookies_from_browser, force=force)
    run_dir = audio.parent
    # SponsorBlock lookup is cheap: mark ads before the slow stages; never fails the run.
    extract_segments_safe(run_dir, llm=False, force=force)
    transcript = transcribe(
        audio, run_dir, model=whisper_model, whisper_cmd=whisper_cmd, device=whisper_device, force=force
    )
    # LLM fallback for videos SponsorBlock does not know, now that timestamps exist.
    extract_segments_safe(run_dir, llm=True, agent_cmd=agent_cmd)
    if transcript_only:
        log.info('Pipeline done (transcript only): %s', transcript)
        return transcript
    summary = summarize(transcript, run_dir, agent_cmd=agent_cmd, force=force, timeout=agent_timeout)
    # Side product for the knowledge base; never fails the run.
    extract_claims_safe(run_dir, agent_cmd=agent_cmd, force=force)
    log.info('Pipeline done: %s', summary)
    return summary
