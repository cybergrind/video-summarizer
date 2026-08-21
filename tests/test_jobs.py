import json
import os
import socket
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from video_summarizer import jobs as jobs_mod
from video_summarizer.jobs import JobBusy, Jobs, command, job_lock, next_run


def _wait(pred, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError('timed out')
        time.sleep(0.01)


def test_single_flight_and_queued_at_most_once(tmp_path: Path):
    calls: list[tuple[str, dict]] = []
    release = threading.Event()

    def runner(kind: str, opts: dict, log: Path) -> None:
        calls.append((kind, opts))
        log.write_text('working\n')
        release.wait(3)

    jobs = Jobs(tmp_path, runner=runner)
    first = jobs.submit('curate', {'hours': 2})
    assert first['state'] in ('waiting', 'running')
    _wait(lambda: len(calls) == 1)
    assert jobs.submit('curate')['queued'] is True
    assert jobs.submit('curate', {'hours': 1})['queued'] is True  # coalesces, not a second queue entry
    assert jobs.status()['curate']['queued'] is True
    assert jobs.status()['curate']['state'] == 'running'
    assert jobs.status()['curate']['progress'] == 'working'
    release.set()
    jobs.wait(3)
    assert [c[0] for c in calls] == ['curate', 'curate']
    assert calls[1][1] == {'hours': 1}  # the latest opts win
    status = jobs.status()['curate']
    assert status['state'] == 'done'
    assert status['queued'] is False
    assert status['error'] is None
    on_disk = json.loads((tmp_path / 'jobs' / 'curate.json').read_text())
    assert on_disk['state'] == 'done'
    assert on_disk['started']
    assert on_disk['finished']
    assert (tmp_path / 'jobs' / 'curate.log').read_text() == 'working\n'


def test_kinds_run_independently_and_unknown_kind_rejected(tmp_path: Path):
    started: list[str] = []
    jobs = Jobs(tmp_path, runner=lambda kind, opts, log: started.append(kind))
    jobs.submit('curate')
    jobs.submit('research')
    jobs.wait(3)
    assert sorted(started) == ['curate', 'research']
    with pytest.raises(ValueError, match='unknown job kind'):
        jobs.submit('nope')


def test_failure_recorded(tmp_path: Path):
    def runner(kind: str, opts: dict, log: Path) -> None:
        raise RuntimeError('boom')

    jobs = Jobs(tmp_path, runner=runner)
    jobs.submit('research')
    jobs.wait(3)
    status = jobs.status()['research']
    assert status['state'] == 'failed'
    assert 'boom' in status['error']
    assert json.loads((tmp_path / 'jobs' / 'research.json').read_text())['error'] == status['error']
    # a failed job can be resubmitted
    assert jobs.submit('research')['state'] in ('waiting', 'running')
    jobs.wait(3)


def test_lock_respected_against_cli(tmp_path: Path):
    calls: list[str] = []
    jobs = Jobs(tmp_path, runner=lambda kind, opts, log: calls.append(kind))
    with job_lock(tmp_path, 'curate'):
        # a CLI run holds the lock: the server job waits instead of overlapping
        jobs.submit('curate')
        time.sleep(0.1)
        assert calls == []
        assert jobs.status()['curate']['state'] == 'waiting'
        with pytest.raises(JobBusy), job_lock(tmp_path, 'curate', block=False):
            pass
    jobs.wait(3)
    assert calls == ['curate']
    assert jobs.status()['curate']['state'] == 'done'


def test_on_done_hook_fires_for_success_and_failure(tmp_path: Path):
    seen: list[tuple[str, bool]] = []

    def runner(kind: str, opts: dict, log: Path) -> None:
        if kind == 'research':
            raise RuntimeError('x')

    jobs = Jobs(tmp_path, runner=runner, on_done=lambda kind, ok: seen.append((kind, ok)))
    jobs.submit('curate')
    jobs.submit('research')
    jobs.wait(3)
    assert sorted(seen) == [('curate', True), ('research', False)]


def test_then_chains_next_job_only_on_success(tmp_path: Path):
    calls: list[tuple[str, dict]] = []

    def runner(kind: str, opts: dict, log: Path) -> None:
        calls.append((kind, opts))
        if opts.get('fail'):
            raise RuntimeError('no')

    jobs = Jobs(tmp_path, runner=runner)
    jobs.submit('research', then=('curate', {'hours': 1}))
    jobs.wait(3)
    assert calls == [('research', {}), ('curate', {'hours': 1})]
    calls.clear()
    jobs.submit('research', {'fail': True}, then=('curate', {}))
    jobs.wait(3)
    assert calls == [('research', {'fail': True})]


def test_command_lines():
    assert command('curate', {'hours': 2})[-4:] == ['video_summarizer.recommend', '--out', 'out', '--hours', '2'][-4:]
    cmd = command('curate', {}, out_root=Path('/o'))
    assert cmd[1:] == ['-m', 'video_summarizer.recommend', '--out', '/o']
    cmd = command('research', {'questions': 2}, out_root=Path('/o'))
    assert cmd[1:] == ['-m', 'video_summarizer.research', '--out', '/o', 'run', '--questions', '2']
    assert command('research', {}, out_root=Path('/o'))[1:] == ['-m', 'video_summarizer.research', '--out', '/o', 'run']
    cmd = command('curate', {'fast': True, 'ask': 'rust io_uring', 'hours': None}, out_root=Path('/o'))
    assert cmd[1:] == ['-m', 'video_summarizer.recommend', '--out', '/o', '--fast', '--ask', 'rust io_uring']
    assert command('curate', {'fast': False}, out_root=Path('/o'))[1:] == [
        '-m',
        'video_summarizer.recommend',
        '--out',
        '/o',
    ]


def test_subprocess_runner_logs_output_and_sets_lock_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        jobs_mod,
        'command',
        lambda kind, opts, out_root: ['sh', '-c', 'echo hi; echo "lock=$VSUM_JOB_LOCK_HELD" >&2; exit ${CODE:-0}'],
    )
    run = jobs_mod.subprocess_runner(tmp_path)
    log = tmp_path / 'x.log'
    run('curate', {}, log)
    assert log.read_text() == '$ sh -c echo hi; echo "lock=$VSUM_JOB_LOCK_HELD" >&2; exit ${CODE:-0}\nhi\nlock=curate\n'
    monkeypatch.setenv('CODE', '3')
    with pytest.raises(RuntimeError, match='exit 3'):
        run('curate', {}, log)


def test_counts_from_latest_run_and_vault(tmp_path: Path):
    run = tmp_path / 'agents' / '2026-08-20-ab'
    (run / 'a').mkdir(parents=True)
    (run / 'b').mkdir()
    (run / 'picks.json').write_text('[{"id":"a"},{"id":"b"}]')
    (run / 'a' / 'summary.html').write_text('<!DOCTYPE html><html><body>ok</body></html>')
    (tmp_path / 'agents' / '2026-08-19-zz').mkdir()
    asks = tmp_path / 'kb' / 'asks'
    asks.mkdir(parents=True)
    (asks / 'x.md').write_text('---\nid: 1\nstatus: open\n---\n# x\n')
    (asks / 'y.md').write_text('---\nid: 2\nstatus: done\n---\n# y\n')
    (tmp_path / 'kb' / 'research').mkdir()
    today = datetime.now(UTC).date().isoformat()  # `notes` counts notes written today (UTC)
    (tmp_path / 'kb' / 'research' / f'{today}-x.md').write_text('# n\n')
    (tmp_path / 'kb' / 'research' / '2020-01-01-old.md').write_text('# old\n')
    assert jobs_mod.counts(tmp_path, 'curate') == {'run': '2026-08-20-ab', 'picks': 2, 'summarized': 1}
    assert jobs_mod.counts(tmp_path, 'research') == {'open_asks': 1, 'notes': 1}
    assert jobs_mod.counts(tmp_path / 'nothing', 'curate') == {}


def test_next_run_daily_and_every():
    now = datetime(2026, 8, 21, 10, 0)
    assert next_run(now, at='11:30', every=None) == datetime(2026, 8, 21, 11, 30)
    assert next_run(now, at='09:00', every=None) == datetime(2026, 8, 22, 9, 0)
    assert next_run(now, at=None, every=6) == datetime(2026, 8, 21, 16, 0)
    assert next_run(now, at='12:00', every=1) == datetime(2026, 8, 21, 11, 0)
    assert next_run(now, at=None, every=None) is None
    with pytest.raises(ValueError, match='HH:MM'):
        next_run(now, at='25:99', every=None)


def test_schedule_submits_curate_when_due(tmp_path: Path):
    calls: list[str] = []
    jobs = Jobs(tmp_path, runner=lambda kind, opts, log: calls.append(kind))
    clock = [datetime(2026, 8, 21, 10, 0)]
    thread = jobs_mod.schedule(jobs, at=None, every=1, tick=0.01, now=lambda: clock[0])
    time.sleep(0.05)
    assert calls == []
    clock[0] = datetime(2026, 8, 21, 11, 0, 1)
    _wait(lambda: calls == ['reconcile', 'curate'])
    time.sleep(0.05)
    assert calls == ['reconcile', 'curate']  # reconcile first, then curate; not re-fired until the next slot
    assert thread.daemon


def test_reconcile_kind_and_then_chain():
    assert 'reconcile' in jobs_mod.JOB_KINDS
    assert command('reconcile', {}, out_root=Path('/o'))[1:] == [
        '-m',
        'video_summarizer.kb',
        '--out',
        '/o',
        'reconcile',
    ]
    assert command('reconcile', {'agent': 'claude'}, out_root=Path('/o'))[-2:] == ['--agent', 'claude']


def test_then_accepts_a_list_chain(tmp_path: Path):
    calls: list[tuple[str, dict]] = []

    def runner(kind: str, opts: dict, log: Path) -> None:
        calls.append((kind, opts))
        if opts.get('fail'):
            raise RuntimeError('no')

    jobs = Jobs(tmp_path, runner=runner)
    jobs.submit('research', {'questions': 1}, then=[('reconcile', {}), ('curate', {'hours': 1})])
    jobs.wait(3)
    assert calls == [('research', {'questions': 1}), ('reconcile', {}), ('curate', {'hours': 1})]
    calls.clear()
    jobs.submit('research', then=[('reconcile', {'fail': True}), ('curate', {})])
    jobs.wait(3)
    assert calls == [('research', {}), ('reconcile', {'fail': True})]


def test_lock_file_carries_pid_and_started(tmp_path: Path):
    lock = tmp_path / 'jobs' / 'curate.lock'
    with job_lock(tmp_path, 'curate'):
        info = json.loads(lock.read_text())
        assert info['pid'] == os.getpid()
        assert info['host'] == socket.gethostname()
        assert datetime.fromisoformat(info['started']).tzinfo is not None
    assert lock.exists()
    assert lock.read_text() == ''  # truncated on release: a sentinel, the flock is the mutex


def test_runner_times_out_and_marks_failed(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(jobs_mod, 'MAX_AGE', {**jobs_mod.MAX_AGE, 'curate': 0.3})
    monkeypatch.setattr(jobs_mod, 'command', lambda kind, opts, out_root: ['sh', '-c', 'echo $$; sleep 5'])
    jobs = Jobs(tmp_path, runner=jobs_mod.subprocess_runner(tmp_path))
    t0 = time.monotonic()
    jobs.submit('curate')
    jobs.wait(5)
    assert time.monotonic() - t0 < 4
    status = jobs.status()['curate']
    assert status['state'] == 'failed'
    assert 'timed out after 0.3 s' in status['error']
    # the process group is gone and the lock is released
    pid = int((tmp_path / 'jobs' / 'curate.log').read_text().splitlines()[1])
    _wait(lambda: not _alive(pid))
    with job_lock(tmp_path, 'curate', block=False):
        pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)  # a zombie child counts as dead once reaped
    except ChildProcessError:
        return True


def test_status_reports_stale_when_pid_dead(tmp_path: Path, monkeypatch):
    release = threading.Event()
    jobs = Jobs(tmp_path, runner=lambda kind, opts, log: release.wait(3))
    jobs.submit('curate')
    _wait(lambda: jobs.status()['curate']['state'] == 'running')
    st = jobs.status()['curate']
    assert st['stale'] is False
    assert st['max_age_s'] == 90 * 60
    lock = tmp_path / 'jobs' / 'curate.lock'
    info = json.loads(lock.read_text())
    dead = subprocess.run(['sh', '-c', 'echo $$'], capture_output=True, text=True, check=True).stdout.strip()
    lock.write_text(json.dumps({**info, 'pid': int(dead)}))
    assert jobs.status()['curate']['stale'] is True
    lock.write_text(json.dumps(info))
    assert jobs.status()['curate']['stale'] is False
    monkeypatch.setattr(jobs_mod, 'MAX_AGE', {**jobs_mod.MAX_AGE, 'curate': 0})
    assert jobs.status()['curate']['stale'] is True  # older than the kind's max age
    release.set()
    jobs.wait(3)
    assert jobs.status()['curate']['stale'] is False  # only a running job can be stale
    assert jobs.status()['research']['stale'] is False


def test_running_status_becomes_failed_on_startup(tmp_path: Path):
    path = tmp_path / 'jobs' / 'research.json'
    path.parent.mkdir()
    path.write_text(json.dumps({'kind': 'research', 'state': 'running', 'started': '2026-08-21T10:00:00+00:00'}))
    st = Jobs(tmp_path).status()['research']
    assert st['state'] == 'failed'
    assert st['error'] == 'server restarted'
    assert st['started'] == '2026-08-21T10:00:00+00:00'
    assert st['finished']
    assert json.loads(path.read_text())['state'] == 'failed'


def _fake_proc(root: Path, entries: dict[int, tuple[str, int]]) -> None:
    """/proc look-alike: {pid: (state, ppid)} -> <root>/<pid>/stat (plus non-pid noise)."""
    (root / 'self').mkdir()
    (root / 'meminfo').write_text('x')
    for pid, (state, ppid) in entries.items():
        (root / str(pid)).mkdir()
        (root / str(pid) / 'stat').write_text(f'{pid} (git) {state} {ppid} {ppid} {ppid} 0 -1 4227084 186 0 0 0\n')


def test_orphan_zombies_lists_only_unowned_dead_children(tmp_path: Path):
    _fake_proc(tmp_path, {1: ('S', 0), 40: ('Z', 1), 41: ('Z', 1), 42: ('S', 1), 43: ('Z', 7), 44: ('Z', 1)})
    assert jobs_mod.orphan_zombies(pid=1, keep={44}, proc=tmp_path) == [40, 41]
    assert jobs_mod.orphan_zombies(pid=7, keep=set(), proc=tmp_path) == [43]


def test_reap_orphans_reaps_reparented_grandchild():
    # A grandchild whose parent exited gets reparented to us only when we are pid 1 (or a subreaper);
    # become a subreaper so the test sees the same situation as vsum-web running as the container's pid 1.
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        pytest.skip('prctl(PR_SET_CHILD_SUBREAPER) unavailable')
    try:
        # the subshell exits in the background while its parent exec's away: nobody waits for it
        subprocess.run(['sh', '-c', '(exit 3) & exec sleep 0.2'], check=True)
        _wait(lambda: jobs_mod.orphan_zombies() != [], timeout=5)
        reaped = jobs_mod.reap_orphans()
        assert len(reaped) == 1
        assert jobs_mod.orphan_zombies() == []
    finally:
        libc.prctl(36, 0, 0, 0, 0)


def test_subprocess_runner_tracks_its_child_while_running(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(jobs_mod.MODULES, 'curate', 'this')  # harmless stand-in module (exit 0)
    seen: list[set[int]] = []

    class Spy(subprocess.Popen):
        def wait(self, timeout=None):
            seen.append(set(jobs_mod.tracked_children()))
            return super().wait(timeout)

    monkeypatch.setattr(jobs_mod.subprocess, 'Popen', Spy)
    jobs_mod.subprocess_runner(tmp_path)('curate', {}, tmp_path / 'j.log')
    assert len(seen) == 1
    assert len(seen[0]) == 1  # the child's pid was registered before the wait
    assert jobs_mod.tracked_children() == set()  # and dropped after it was reaped


def test_cancel_kills_running_subprocess_group_and_marks_cancelled(tmp_path: Path, monkeypatch):
    # The job is a shell that spawns a grandchild: both must die with the process group.
    pidfile = tmp_path / 'grandchild.pid'
    monkeypatch.setattr(
        jobs_mod,
        'command',
        lambda kind, opts, out_root: ['sh', '-c', f'sleep 60 & echo $! > {pidfile}; wait'],
    )
    jobs = Jobs(tmp_path)
    with pytest.raises(LookupError):
        jobs.cancel('curate')  # nothing running
    jobs.submit('curate', {'hours': 1})
    _wait(lambda: pidfile.is_file() and pidfile.read_text().strip() != '')
    grandchild = int(pidfile.read_text())
    assert jobs_mod.pid_alive(grandchild)
    status = jobs.cancel('curate')
    assert status['state'] == 'failed'
    jobs.wait(3)
    status = jobs.status()['curate']
    assert status['state'] == 'failed'
    assert status['error'] == 'cancelled'
    assert json.loads((tmp_path / 'jobs' / 'curate.json').read_text())['error'] == 'cancelled'
    _wait(lambda: not jobs_mod.pid_alive(grandchild))
    with pytest.raises(LookupError):
        jobs.cancel('curate')


def test_cancel_drops_queued_follow_up(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(jobs_mod, 'command', lambda kind, opts, out_root: ['sleep', '60'])
    jobs = Jobs(tmp_path)
    jobs.submit('research')
    _wait(lambda: jobs.status()['research']['state'] == 'running')
    assert jobs.submit('research')['queued'] is True
    jobs.cancel('research')
    jobs.wait(3)
    status = jobs.status()['research']
    assert (status['state'], status['error'], status['queued']) == ('failed', 'cancelled', False)
