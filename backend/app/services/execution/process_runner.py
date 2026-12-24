"""Run one command as a child process with a timeout, live output capture and a hard kill.

Used directly for the restricted host runner and, for Docker, to drive the ``docker run`` CLI.

On Windows the child starts *suspended*, is placed in a Job Object and only then resumed, so it and
every process it spawns are bound by the job's limits from their first instruction:

* memory limit for the whole process tree (``JobMemoryLimit``),
* maximum number of live processes (``ActiveProcessLimit``, stops fork bombs),
* ``KILL_ON_JOB_CLOSE``: if the backend dies, the whole tree dies with it,
* timeout / cancel terminate the whole job (``TerminateJobObject``), not just the first process.

Elsewhere the child gets its own session and ``RLIMIT_DATA``/``RLIMIT_NPROC`` limits; kill uses the
process group. The child never inherits a console window or stdin (``DEVNULL``).
"""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"
FLUSH_SECONDS = 0.5
POLL_SECONDS = 0.1
KILL_WAIT_SECONDS = 10.0


@dataclass
class ProcessSpec:
    argv: list[str]
    cwd: Path
    env: dict[str, str]
    timeout: float
    memory_mb: int | None = None
    max_processes: int | None = None
    log_path: Path | None = None
    log_max_bytes: int = 5_000_000
    log_append: bool = False  # several steps (e.g. install) share one log file
    output_max_chars: int = 100_000
    # Extra clean-up on timeout/cancel (e.g. ``docker kill <name>``); the process tree is killed anyway.
    on_kill: Callable[[], None] | None = None
    # Stop the command when the whole server has less than this much memory left (MB). Project code runs on
    # the same machine as the app itself: without this, a big build (e.g. ``next build``) uses up the memory
    # and the hosting service restarts everything. None: no check.
    server_reserve_mb: int | None = None
    lower_priority: bool = False  # posix: run at a lower CPU priority, so the app itself stays responsive


@dataclass
class ProcessResult:
    status: str  # succeeded | failed | timeout | cancelled | error
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool = False
    peak_memory_mb: float | None = None
    limits: dict[str, object] = field(default_factory=dict)
    error: str | None = None


MEMORY_MESSAGE = ("This project needs more memory than this server has. It was stopped before the server ran out "
                  "of memory, so nothing else was affected.")
MEMORY_CHECK_SECONDS = 1.0


def _read_int(path: str) -> int | None:
    try:
        text = Path(path).read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def _stat_value(path: str, key: str) -> int:
    try:
        for line in Path(path).read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == key and value.strip().isdigit():
                return int(value)
    except OSError:
        pass
    return 0


def server_memory() -> tuple[int, int] | None:
    """(limit, in use) in bytes for this whole server or container, or None when it cannot be read.

    Uses the container's memory limit (cgroup v2, then v1), else the machine's memory. File cache that the
    kernel can drop at once (inactive_file) is not counted as in use."""
    if IS_WINDOWS:
        return None
    limit = _read_int("/sys/fs/cgroup/memory.max")
    current = _read_int("/sys/fs/cgroup/memory.current")
    if limit and current is not None:
        return limit, max(0, current - _stat_value("/sys/fs/cgroup/memory.stat", "inactive_file"))
    limit = _read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    current = _read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if limit and current is not None and limit < (1 << 60):
        return limit, max(0, current - _stat_value("/sys/fs/cgroup/memory/memory.stat", "total_inactive_file"))
    total = _stat_value("/proc/meminfo", "MemTotal:")  # kB
    available = _stat_value("/proc/meminfo", "MemAvailable:")
    if total and available:
        return total * 1024, (total - available) * 1024
    return None


def _out_of_memory(reserve_mb: int, reader: Callable[[], tuple[int, int] | None]) -> bool:
    reading = reader()
    if reading is None:
        return False
    limit, used = reading
    return limit - used < reserve_mb * 1024 * 1024


class _Tail:
    """Keeps the start and the end of a stream when it is longer than ``limit`` characters."""

    def __init__(self, limit: int):
        self.head_limit = limit // 5
        self.tail_limit = limit - self.head_limit
        self.head: list[str] = []
        self.head_size = 0
        self.tail: deque[str] = deque()
        self.tail_size = 0
        self.dropped = 0

    def add(self, text: str) -> None:
        if self.head_size < self.head_limit:
            self.head.append(text)
            self.head_size += len(text)
            return
        self.tail.append(text)
        self.tail_size += len(text)
        while self.tail_size > self.tail_limit and len(self.tail) > 1:
            removed = self.tail.popleft()
            self.tail_size -= len(removed)
            self.dropped += len(removed)

    def text(self) -> str:
        middle = f"\n... [{self.dropped} characters omitted] ...\n" if self.dropped else ""
        return "".join(self.head) + middle + "".join(self.tail)


# ---------------------------------------------------------------------------------- Windows job object
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _JOB_EXTENDED_LIMIT_INFORMATION = 9
    _LIMIT_ACTIVE_PROCESS = 0x00000008
    _LIMIT_JOB_MEMORY = 0x00000200
    _LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
    _LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _CREATE_SUSPENDED = 0x00000004
    _CREATE_NO_WINDOW = 0x08000000
    _CREATE_NEW_PROCESS_GROUP = 0x00000200

    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                                                    wintypes.LPVOID]
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

    class _JobObject:
        def __init__(self, memory_mb: int | None, max_processes: int | None):
            self.handle = _kernel32.CreateJobObjectW(None, None)
            if not self.handle:
                raise OSError(ctypes.get_last_error(), "CreateJobObject failed")
            info = _ExtendedLimits()
            # Normal priority on purpose: below-normal starved children for seconds while the machine was
            # busy (e.g. Docker starting), turning quick commands into timeouts.
            flags = _LIMIT_KILL_ON_JOB_CLOSE | _LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            if memory_mb:
                flags |= _LIMIT_JOB_MEMORY
                info.JobMemoryLimit = memory_mb * 1024 * 1024
            if max_processes:
                flags |= _LIMIT_ACTIVE_PROCESS
                info.BasicLimitInformation.ActiveProcessLimit = max_processes
            info.BasicLimitInformation.LimitFlags = flags
            if not _kernel32.SetInformationJobObject(self.handle, _JOB_EXTENDED_LIMIT_INFORMATION,
                                                     ctypes.byref(info), ctypes.sizeof(info)):
                error = ctypes.get_last_error()
                self.close()
                raise OSError(error, "SetInformationJobObject failed")

        def assign(self, process_handle: int) -> None:
            if not _kernel32.AssignProcessToJobObject(self.handle, process_handle):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")

        def peak_memory_mb(self) -> float | None:
            info = _ExtendedLimits()
            if _kernel32.QueryInformationJobObject(self.handle, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                                   ctypes.sizeof(info), None):
                return round(info.PeakJobMemoryUsed / (1024 * 1024), 1)
            return None

        def terminate(self) -> None:
            if self.handle:
                _kernel32.TerminateJobObject(self.handle, 1)

        def close(self) -> None:
            if self.handle:
                _kernel32.CloseHandle(self.handle)
                self.handle = None


def _posix_limits(memory_mb: int | None, max_processes: int | None, lower_priority: bool = False) -> Callable[[], None]:
    def apply() -> None:  # runs in the child before exec
        import resource

        if lower_priority:
            try:
                os.nice(10)
            except OSError:
                pass

        if memory_mb:  # RLIMIT_DATA, not RLIMIT_AS: Node.js reserves far more address space than it uses, and
            limit = memory_mb * 1024 * 1024  # aborts at start-up under RLIMIT_AS (npm could never run on Linux)
            resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
        if max_processes and hasattr(resource, "RLIMIT_NPROC"):
            resource.setrlimit(resource.RLIMIT_NPROC, (max_processes, max_processes))
    return apply


# ---------------------------------------------------------------------------------- runner
def _reader(stream, name: str, sink: queue.Queue) -> None:  # noqa: ANN001
    try:
        for raw in iter(stream.readline, b""):
            sink.put((name, raw.decode("utf-8", errors="replace").replace("\r\n", "\n")))
    except (OSError, ValueError):
        pass
    finally:
        sink.put((name, None))


def run_process(spec: ProcessSpec, *, cancel: threading.Event | None = None,
                on_output: Callable[[str, str], None] | None = None,
                memory_reader: Callable[[], tuple[int, int] | None] = server_memory) -> ProcessResult:
    """Blocking. ``on_output(stream, text)`` gets batched new output about every half second.

    Never raises for the child's behaviour (non-zero exit, timeout, crash); returns a result instead.
    """
    cancel = cancel or threading.Event()
    stdout, stderr = _Tail(spec.output_max_chars), _Tail(spec.output_max_chars // 2)
    log = None
    log_written = 0
    if spec.log_path is not None:
        spec.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = spec.log_path.open("a" if spec.log_append else "w", encoding="utf-8", errors="replace")
        if spec.log_append:
            log.write(f"\n$ {' '.join(spec.argv)}\n")
    limits: dict[str, object] = {"timeout_seconds": spec.timeout, "memory_mb": spec.memory_mb,
                                 "max_processes": spec.max_processes}
    job = None
    started = time.monotonic()
    try:
        kwargs: dict[str, object] = {}
        if IS_WINDOWS:
            try:
                job = _JobObject(spec.memory_mb, spec.max_processes)
            except OSError as exc:  # pragma: no cover - only if the OS refuses job objects
                logger.warning("Job object unavailable (%s); limits other than the timeout are not enforced", exc)
                limits["job_object_error"] = str(exc)
            kwargs["creationflags"] = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP | (_CREATE_SUSPENDED if job else 0)
        else:
            kwargs["start_new_session"] = True
            kwargs["preexec_fn"] = _posix_limits(spec.memory_mb, spec.max_processes, spec.lower_priority)
        try:
            proc = subprocess.Popen(spec.argv, cwd=spec.cwd, env=spec.env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)  # noqa: S603
        except OSError as exc:
            return ProcessResult("error", None, "", "", int((time.monotonic() - started) * 1000), limits=limits,
                                 error=f"Could not start {Path(spec.argv[0]).name}: {exc.strerror or exc}")
        if job is not None:
            try:
                job.assign(int(proc._handle))  # type: ignore[attr-defined]
            except OSError:
                proc.kill()
                raise
            finally:
                _ntdll.NtResumeProcess(int(proc._handle))  # type: ignore[attr-defined]
        limits["enforced_by"] = "windows-job-object" if job else ("rlimit" if not IS_WINDOWS else "timeout-only")

        sink: queue.Queue = queue.Queue()
        threads = [threading.Thread(target=_reader, args=(proc.stdout, "stdout", sink), daemon=True),
                   threading.Thread(target=_reader, args=(proc.stderr, "stderr", sink), daemon=True)]
        for t in threads:
            t.start()
        open_streams = 2
        pending: dict[str, list[str]] = {"stdout": [], "stderr": []}
        last_flush = time.monotonic()
        last_memory_check = 0.0
        outcome: str | None = None
        stopped_for_memory = False

        def flush() -> None:
            for name in ("stdout", "stderr"):
                if pending[name] and on_output is not None:
                    try:
                        on_output(name, "".join(pending[name]))
                    except Exception:  # noqa: BLE001 - output reporting must never kill the run
                        logger.exception("on_output failed")
                pending[name] = []

        def kill() -> None:
            if spec.on_kill is not None:
                try:
                    spec.on_kill()
                except Exception:  # noqa: BLE001
                    logger.exception("on_kill failed")
            if job is not None:
                job.terminate()
            elif not IS_WINDOWS:
                try:
                    os.killpg(proc.pid, 9)
                except OSError:
                    pass
            if proc.poll() is None:
                proc.kill()

        while open_streams or proc.poll() is None:
            try:
                name, text = sink.get(timeout=POLL_SECONDS)
                if text is None:
                    open_streams -= 1
                else:
                    (stdout if name == "stdout" else stderr).add(text)
                    pending[name].append(text)
                    if log is not None and log_written < spec.log_max_bytes:
                        log.write(text if name == "stdout" else f"[stderr] {text}")
                        log_written += len(text)
            except queue.Empty:
                pass
            now = time.monotonic()
            if now - last_flush >= FLUSH_SECONDS:
                flush()
                last_flush = now
            if outcome is None:
                if cancel.is_set():
                    outcome = "cancelled"
                    kill()
                elif now - started > spec.timeout:
                    outcome = "timeout"
                    kill()
                elif spec.server_reserve_mb and now - last_memory_check >= MEMORY_CHECK_SECONDS:
                    last_memory_check = now
                    if _out_of_memory(spec.server_reserve_mb, memory_reader):
                        outcome, stopped_for_memory = "failed", True
                        limits["stopped_for_memory"] = True
                        logger.warning("Stopped %s: the server was running out of memory", Path(spec.argv[0]).name)
                        kill()
            elif now - started > spec.timeout + KILL_WAIT_SECONDS:
                break  # a grandchild still holds the pipes open after the kill: stop reading
        flush()
        try:
            exit_code = proc.wait(timeout=KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            exit_code = None
        peak = job.peak_memory_mb() if job is not None else None
        status = outcome or ("succeeded" if exit_code == 0 else "failed")
        truncated = bool(stdout.dropped or stderr.dropped or log_written >= spec.log_max_bytes)
        return ProcessResult(status, exit_code, stdout.text(), stderr.text(), int((time.monotonic() - started) * 1000),
                             truncated=truncated, peak_memory_mb=peak, limits=limits,
                             error=MEMORY_MESSAGE if stopped_for_memory else None)
    finally:
        if log is not None:
            log.close()
        if job is not None:
            job.terminate()  # nothing of this run may outlive it (e.g. a server's child processes)
            job.close()
