"""Background jobs inside the web app: `curate` (vsum-recommend), `research` (vsum-research) and
`reconcile` (vsum-kb reconcile, best effort).

One job at a time per kind; a submit while the kind is running queues exactly one follow-up run
(latest opts win), like the kb rebuild debounce. Each kind has a file lock `out/jobs/<kind>.lock`
shared with the CLI entry points, so a manual run and the server never overlap; the server waits
for the lock, the CLI refuses to start (`JobBusy`). Status lives in `out/jobs/<kind>.json`, the
job's output in `out/jobs/<kind>.log`. Jobs run the CLI as a subprocess (crashes stay isolated).
"""

import contextlib
import fcntl
import json
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from video_summarizer.sources import frontmatter
from video_summarizer.summarize import looks_like_html


log = logging.getLogger(__name__)

JOB_KINDS = ('curate', 'research', 'reconcile')
JOBS_DIR = Path('jobs')
LOCK_HELD_ENV = 'VSUM_JOB_LOCK_HELD'  # set for the subprocess: the server already holds its lock
MODULES = {
    'curate': 'video_summarizer.recommend',
    'research': 'video_summarizer.research',
    'reconcile': 'video_summarizer.kb',
}
SUBCOMMAND = {'research': 'run', 'reconcile': 'reconcile'}

# (kind, opts, log path) -> None; raises on failure.
Runner = Callable[[str, dict, Path], None]
# Follow-up jobs submitted in order after a success: one (kind, opts) or a chain of them.
Then = tuple[str, dict] | list[tuple[str, dict]] | None


class JobBusy(RuntimeError):
    """Another run of this kind holds the lock."""


@contextlib.contextmanager
def job_lock(out_root: Path, kind: str, block: bool = True) -> Iterator[None]:
    """Exclusive lock on out/jobs/<kind>.lock. Non-blocking mode raises JobBusy. A no-op when
    LOCK_HELD_ENV names this kind (the parent server process holds it for us)."""
    if os.environ.get(LOCK_HELD_ENV) == kind:
        yield
        return
    lock = out_root / JOBS_DIR / f'{kind}.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise JobBusy(f'another {kind} run is in progress ({lock})') from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def command(kind: str, opts: dict, out_root: Path = Path('out')) -> list[str]:
    """CLI line for a job (the venv's python -m, so it also works in the container without `uv`)."""
    cmd = [sys.executable, '-m', MODULES[kind], '--out', str(out_root)]
    if kind in SUBCOMMAND:
        cmd.append(SUBCOMMAND[kind])
    for key, value in opts.items():
        flag = f'--{key.replace("_", "-")}'
        if isinstance(value, bool):
            if value:
                cmd.append(flag)  # store_true flags take no value
        elif value is not None:
            cmd += [flag, f'{value:g}' if isinstance(value, float) else str(value)]
    return cmd


def subprocess_runner(out_root: Path) -> Runner:
    """Default runner: the CLI as a subprocess, stdout+stderr appended to the job log."""

    def run(kind: str, opts: dict, log_path: Path) -> None:
        cmd = command(kind, opts, out_root)
        env = {**os.environ, LOCK_HELD_ENV: kind}
        with log_path.open('w') as fh:
            fh.write(f'$ {" ".join(cmd)}\n')
            fh.flush()
            code = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT, env=env, stdin=subprocess.DEVNULL)
        if code != 0:
            raise RuntimeError(f'{kind} failed (exit {code}); see {log_path}')

    return run


def counts(out_root: Path, kind: str) -> dict:
    """Cheap numbers for the status: curate -> latest run dir with picks/summarized; research ->
    open asks and notes written today; reconcile -> aliases in effect and the last run."""
    if kind == 'reconcile':
        try:
            overlay = json.loads((out_root / 'kb' / 'reconcile.json').read_text())
        except json.JSONDecodeError, OSError:
            return {}
        if not isinstance(overlay, dict):
            return {}
        aliases = overlay.get('aliases') if isinstance(overlay.get('aliases'), dict) else {}
        return {'aliases': len(aliases), 'last': overlay.get('updated')}
    if kind == 'curate':
        agents = out_root / 'agents'
        runs = sorted((d for d in agents.iterdir() if d.is_dir()), key=lambda d: d.name) if agents.is_dir() else []
        if not runs:
            return {}
        run = runs[-1]
        try:
            picks = len(json.loads((run / 'picks.json').read_text()))
        except json.JSONDecodeError, OSError, TypeError:
            picks = 0
        summarized = sum(
            1
            for d in run.iterdir()
            if d.is_dir()
            and (d / 'summary.html').is_file()
            and looks_like_html((d / 'summary.html').read_text(errors='ignore'))
        )
        return {'run': run.name, 'picks': picks, 'summarized': summarized}
    vault = out_root / 'kb'
    if not vault.is_dir():
        return {}
    today = datetime.now(UTC).date().isoformat()
    open_asks = sum(1 for p in (vault / 'asks').glob('*.md') if frontmatter(p).get('status') != 'done')
    notes = sum(1 for p in (vault / 'research').glob(f'{today}-*.md'))
    return {'open_asks': open_asks, 'notes': notes}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def _tail(path: Path) -> str:
    try:
        with path.open('rb') as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 4096))
            lines = [ln for ln in fh.read().decode(errors='ignore').splitlines() if ln.strip()]
        return lines[-1].strip() if lines else ''
    except OSError:
        return ''


class Jobs:
    """Single-flight job manager for JOB_KINDS (see module docstring)."""

    def __init__(
        self, out_root: Path, runner: Runner | None = None, on_done: Callable[[str, bool], object] | None = None
    ) -> None:
        """`on_done(kind, ok)` fires after every run (the web app rebuilds the vault there)."""
        self.out_root = out_root
        self.runner = runner or subprocess_runner(out_root)
        self.on_done = on_done
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}
        self._queued: dict[str, tuple[dict, list[tuple[str, dict]]] | None] = {}
        self._status: dict[str, dict] = {
            k: {'kind': k, 'state': 'idle', 'started': None, 'finished': None, 'error': None, 'queued': False}
            for k in JOB_KINDS
        }
        for k in JOB_KINDS:
            saved = self._read(k)
            if saved.get('state') in ('done', 'failed'):
                self._status[k].update({x: saved.get(x) for x in ('state', 'started', 'finished', 'error', 'opts')})

    # -- public ----------------------------------------------------------------------------------

    def submit(self, kind: str, opts: dict | None = None, then: Then = None) -> dict:
        """Start `kind` now, or queue one follow-up run if it is already running. `then` is a
        (kind, opts) job, or a chain of them, submitted in order after this one succeeds."""
        if kind not in JOB_KINDS:
            raise ValueError(f'unknown job kind {kind!r}')
        opts = dict(opts or {})
        then = [then] if isinstance(then, tuple) else list(then or [])
        with self._lock:
            thread = self._threads.get(kind)
            if thread is not None and thread.is_alive():
                self._queued[kind] = (opts, then)
                self._status[kind]['queued'] = True
                self._write(kind)
                thread = None
            else:
                thread = self._start(kind, opts, then)
        return self.status()[kind]

    def _start(self, kind: str, opts: dict, then: list[tuple[str, dict]]) -> threading.Thread:
        """Spawn the worker thread (caller holds self._lock)."""
        self._status[kind].update(
            {'state': 'waiting', 'started': _now(), 'finished': None, 'error': None, 'opts': opts, 'queued': False}
        )
        self._write(kind)
        thread = threading.Thread(target=self._work, args=(kind, opts, then), daemon=True, name=f'job-{kind}')
        self._threads[kind] = thread
        thread.start()
        return thread

    def status(self) -> dict[str, dict]:
        with self._lock:
            snapshot = {k: dict(v) for k, v in self._status.items()}
        for kind, st in snapshot.items():
            st['progress'] = _tail(self._path(kind, 'log')) if st['state'] in ('running', 'done', 'failed') else ''
            try:
                st['counts'] = counts(self.out_root, kind)
            except OSError:
                st['counts'] = {}
        return snapshot

    def wait(self, timeout: float | None = None) -> None:
        """Block until every job (and its queued follow-ups / chained jobs) finished. Tests."""
        deadline = None if timeout is None else datetime.now(UTC) + timedelta(seconds=timeout)
        while True:
            with self._lock:
                alive = [t for t in self._threads.values() if t.is_alive()]
            if not alive:
                return
            remaining = None if deadline is None else max(0.0, (deadline - datetime.now(UTC)).total_seconds())
            alive[0].join(remaining)
            if deadline is not None and datetime.now(UTC) >= deadline:
                return

    # -- internals -------------------------------------------------------------------------------

    def _path(self, kind: str, ext: str) -> Path:
        return self.out_root / JOBS_DIR / f'{kind}.{ext}'

    def _read(self, kind: str) -> dict:
        try:
            data = json.loads(self._path(kind, 'json').read_text())
        except json.JSONDecodeError, OSError:
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, kind: str) -> None:
        """Persist the in-memory status (caller holds self._lock)."""
        path = self._path(kind, 'json')
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(self._status[kind], ensure_ascii=False, indent=1))
        tmp.replace(path)

    def _set(self, kind: str, **fields: object) -> None:
        with self._lock:
            self._status[kind].update(fields)
            self._write(kind)

    def _work(self, kind: str, opts: dict, then: list[tuple[str, dict]]) -> None:
        while True:
            ok = self._run_once(kind, opts)
            if self.on_done is not None:
                try:
                    self.on_done(kind, ok)
                except Exception:
                    log.exception('on_done hook failed')
            if ok and then:
                self.submit(then[0][0], then[0][1], then=then[1:])
            with self._lock:
                queued = self._queued.pop(kind, None)
                if queued is None:
                    return
                opts, then = queued
                self._status[kind].update(
                    {
                        'state': 'waiting',
                        'started': _now(),
                        'finished': None,
                        'error': None,
                        'opts': opts,
                        'queued': False,
                    }
                )
                self._write(kind)

    def _run_once(self, kind: str, opts: dict) -> bool:
        log_path = self._path(kind, 'log')
        try:
            with job_lock(self.out_root, kind):
                self._set(kind, state='running', started=_now())
                log.info('%s job started %s', kind, opts)
                self.runner(kind, opts, log_path)
        except Exception as exc:
            log.exception('%s job failed', kind)
            self._set(kind, state='failed', finished=_now(), error=str(exc))
            return False
        self._set(kind, state='done', finished=_now(), error=None)
        log.info('%s job done', kind)
        return True


# --- schedule --------------------------------------------------------------------------------------


def next_run(now: datetime, at: str | None, every: float | None) -> datetime | None:
    """Earliest of: the next daily `at` (HH:MM, local), `every` hours from now. None when neither."""
    slots = []
    if at:
        try:
            hh, mm = (int(x) for x in at.split(':'))
            slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        except ValueError as exc:
            raise ValueError(f'--curate-at must be HH:MM, got {at!r}') from exc
        slots.append(slot if slot > now else slot + timedelta(days=1))
    if every:
        slots.append(now + timedelta(hours=every))
    return min(slots) if slots else None


def schedule(
    jobs: Jobs,
    at: str | None,
    every: float | None,
    opts: dict | None = None,
    tick: float = 60,
    now: Callable[[], datetime] = datetime.now,
) -> threading.Thread:
    """Daemon thread submitting reconcile (best effort, exits 0 even when the agent fails) and then
    curate at every slot from next_run (no-op when neither is set)."""
    due = next_run(now(), at, every)

    def loop() -> None:
        nonlocal due
        while due is not None:
            if now() >= due:
                log.info('scheduled reconcile+curate due (%s)', due)
                jobs.submit('reconcile', then=[('curate', dict(opts or {}))])
                due = next_run(now(), at, every)
            threading.Event().wait(tick)

    thread = threading.Thread(target=loop, daemon=True, name='curate-schedule')
    if due is not None:
        log.info('next scheduled curate: %s', due)
        thread.start()
    return thread
