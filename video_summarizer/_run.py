"""Tiny subprocess helper shared by the pipeline stages."""

import subprocess


def run(
    cmd: list[str],
    env: dict[str, str] | None = None,
    stdin: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess, turning a missing binary, failure, or timeout into a
    clear error. `timeout` is in seconds; the process is killed if it overruns."""
    try:
        return subprocess.run(cmd, check=True, text=True, capture_output=True, env=env, input=stdin, timeout=timeout)
    except FileNotFoundError as exc:
        raise RuntimeError(f'{cmd[0]!r} not found on PATH — is it installed?') from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'{cmd[0]} timed out after {timeout:g}s') from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f'{cmd[0]} failed (exit {exc.returncode}):\n{exc.stderr.strip()}') from exc
