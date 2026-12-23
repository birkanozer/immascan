"""Low-memory mode's job runner (m34): a zygote forked at process start, while the process is still
single-threaded and no native thread pool runs, that forks one child per job. A child shares the
app's imports with the API process copy-on-write instead of importing them again (t01: a fresh pool
worker holds ~103 MB before it works; a forked one passed where it was OOM-killed), and gives back
everything the job loaded when it exits.

The zygote is an `Executor`, so the dispatcher uses it like its process pool: each `submit` sends
the pickled callable, its arguments and the current environment (the `_set_env` hand-off) over a
control socket, with the write end of a fresh pipe for the result. A child that dies before it
writes one leaves the pipe at EOF: `BrokenProcessPool`, which the dispatcher records as
`worker_crashed`. The zygote outlives its children; if it dies itself, `running()` turns None and
the dispatcher falls back to the pool (never forking again from a process that has threads).
"""

import contextlib
import gc
import logging
import os
import pickle
import signal
import sys
import threading
import warnings
from collections.abc import Callable
from concurrent.futures import Executor, Future
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import reduction
from multiprocessing.connection import Connection, Pipe
from pathlib import Path
from typing import Any

from immascan_api import lowmem

log = logging.getLogger(__name__)
REAP_SECONDS = 1.0  # how often an idle zygote collects its exited children


class Zygote(Executor):
    def __init__(self, pid: int, ctrl: Connection) -> None:
        self.pid, self._ctrl, self._lock, self.dead = pid, ctrl, threading.Lock(), False

    def submit[T](self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> Future[T]:
        if kwargs:
            raise TypeError("zygote jobs take positional arguments only")
        # pickle stays inside this process tree: a socket pair to our own fork, as a pool's queue
        raw = pickle.dumps((fn, args, dict(os.environ)))
        future: Future[T] = Future()
        future.set_running_or_notify_cancel()
        # not a daemon: at exit the interpreter joins it, so a stopped container lets the running
        # job finish within its grace period, as a pool does
        threading.Thread(target=self._call, args=(raw, future)).start()
        return future

    def _call(self, raw: bytes, future: Future[Any]) -> None:
        try:
            ok, value = self._run(raw)
        except BaseException as e:  # whatever it is: a future left open blocks the dispatcher
            ok, value = False, e
        if ok:
            future.set_result(value)
        else:
            future.set_exception(value)

    def _run(self, raw: bytes) -> tuple[bool, Any]:
        r, w = Pipe(duplex=False)
        with r:
            try:
                with w, self._lock:  # closed after: the child holds the only write end, so its
                    self._ctrl.send_bytes(raw)  # death is our EOF
                    reduction.send_handle(self._ctrl, w.fileno(), self.pid)
            except (OSError, RuntimeError) as e:  # RuntimeError: no acknowledgement
                self.dead = True
                raise BrokenProcessPool("zygote_lost") from e
            try:
                result: tuple[bool, Any] = r.recv()
            except EOFError as e:
                raise BrokenProcessPool("worker_crashed") from e
            return result

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """Nothing: the zygote lives as long as this process (a dispatcher restarted in the same
        process uses it again); it exits when this process does."""

    def stop(self) -> None:
        """End the zygote (tests): it sees EOF and exits; running children finish on their own."""
        self.dead = True
        self._ctrl.close()
        with contextlib.suppress(ChildProcessError):
            os.waitpid(self.pid, 0)


_current: Zygote | None = None


def running() -> Zygote | None:
    """The zygote while it lives; None before `start` or once it has died."""
    global _current
    z = _current
    if z is not None and not z.dead:
        with contextlib.suppress(ChildProcessError):
            if os.waitpid(z.pid, os.WNOHANG)[0] == 0:
                return z
        z.dead = True
        log.warning("job zygote exited: jobs now run in a process pool")
    _current = None
    return None


def start() -> Zygote:
    """Fork the zygote now. Call it only where `boot` would (single-threaded) or in a test."""
    global _current
    ctrl, theirs = Pipe()  # a socket pair: the handle of each job's result pipe goes across it
    # Before the fork, for both sides: a collection writes to the header of every object it looks
    # at, which would give each process its own copy of the imports (measured: 37 MB)
    gc.collect()
    gc.freeze()
    with warnings.catch_warnings():  # 3.12+ warns about fork with threads; `boot` checks first
        warnings.simplefilter("ignore", DeprecationWarning)
        pid = os.fork()
    if pid == 0:
        ctrl.close()
        _serve(theirs)  # never returns
    theirs.close()
    _current = Zygote(pid, ctrl)
    return _current


def boot() -> None:
    """At process start (the API's lifespan, the worker's `serve`), before anything opens a
    thread: in low-memory mode, fork the zygote. With a thread already running (OpenBLAS pools
    when OPENBLAS_NUM_THREADS is not 1, a test client) a fork could copy a held lock, so the
    pool runs jobs instead."""
    if not lowmem.active() or running() is not None:
        return
    if (threads := len(os.listdir("/proc/self/task"))) > 1:
        log.warning("low-memory mode: %d threads at start, jobs run in a process pool", threads)
        return
    start()
    # a warning, as uvicorn shows nothing lower of ours; scripts/pi_bench.py looks for this line
    log.warning("low-memory mode: jobs run in children of a zygote")


def _serve(ctrl: Connection) -> None:
    """The zygote: wait for jobs, fork a child for each, collect exited children; exit when the
    parent's end closes."""
    status = 0
    try:
        signal.set_wakeup_fd(-1)  # asyncio's, from the parent's loop
        signal.signal(signal.SIGTERM, signal.SIG_DFL)  # not the server's handler
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C stops the parent, then us by EOF
        while True:
            if ctrl.poll(REAP_SECONDS):
                raw = ctrl.recv_bytes()
                fd = reduction.recv_handle(ctrl)
                try:
                    pid = os.fork()
                except OSError:  # no memory or pids now: this job fails (EOF), the next may run
                    pid = -1
                if pid == 0:
                    ctrl.close()
                    _child(raw, fd)  # never returns
                os.close(fd)
            _reap()
    except EOFError, OSError:  # the parent is gone (or stopped us)
        pass
    except BaseException:
        status = 1
    finally:
        os._exit(status)


def _reap() -> None:
    with contextlib.suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass


def _child(raw: bytes, fd: int) -> None:
    status = 0
    try:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        # under a memory cap the job, not the API, is the one the kernel kills
        with contextlib.suppress(OSError):
            Path("/proc/self/oom_score_adj").write_text("1000")
        from immascan_api.jobs import _set_env

        out = Connection(fd, readable=False)
        fn, args, env = pickle.loads(raw)
        _set_env(env)
        try:
            result: tuple[bool, Any] = (True, fn(*args))
        except BaseException as e:
            result = (False, e)
        try:
            out.send(result)
        except Exception:  # an exception (or a result) that does not pickle
            name = type(result[1]).__name__
            out.send((False, RuntimeError(f"{name}: {result[1]}"[:500])))
    except BaseException:
        status = 1
    finally:
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(Exception):
                stream.flush()
        os._exit(status)
