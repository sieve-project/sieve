"""Bounded subprocesses with explicit ownership, deadlines and durable logs."""

import itertools
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from types import FrameType, TracebackType
from typing import IO, NoReturn, Self
from uuid import uuid4

DEFAULT_TIMEOUTS: dict[str, int | float] = {
    "command": 60,
    "network": 600,
    "compile": 900,
    "build": 2700,
    "cluster": 600,
    "workload": 1800,
    "request": 30,
    "cleanup": 120,
    "terminate": 10,
}
type Settings = tuple[dict[str, int | float], Path]
_settings: ContextVar[Settings | None] = ContextVar(
    "sieve_process_settings", default=None
)
_deadline: ContextVar[float | None] = ContextVar("sieve_process_deadline", default=None)
_counter = itertools.count(1)


def validate_timeouts(overrides: object) -> dict[str, int | float]:
    if not isinstance(overrides, dict):
        raise ValueError("process_timeouts must be a dictionary")
    if not all(isinstance(name, str) for name in overrides):
        raise ValueError("Process timeout names must be strings")
    if unknown := set(overrides) - set(DEFAULT_TIMEOUTS):
        raise ValueError("Unknown process timeout: " + ", ".join(sorted(unknown)))
    validated = DEFAULT_TIMEOUTS.copy()
    for name, value in overrides.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError(f"Process timeout {name} must be a finite positive number")
        validated[name] = value
    return validated


def settings() -> Settings:
    current = _settings.get()
    if current is None:
        from sieve_tool.config import get_common_config

        current = (
            validate_timeouts(get_common_config().process_timeouts),
            Path(tempfile.gettempdir()) / "sieve-commands" / uuid4().hex,
        )
        _settings.set(current)
    return current


def limit(category: str) -> int | float:
    return settings()[0][category]


def remaining(seconds: float) -> float:
    deadline = _deadline.get()
    return (
        min(seconds, max(0, deadline - time.monotonic()))
        if deadline is not None
        else seconds
    )


def request_timeout() -> tuple[float, float]:
    seconds = remaining(limit("request"))
    if seconds <= 0:
        raise ProcessTimeout("Kubernetes request", seconds, None)
    return (min(5, seconds), seconds)


@contextmanager
def execution(
    timeouts: Mapping[str, int | float] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
) -> Iterator[None]:
    inherited, inherited_dir = settings()
    policy = validate_timeouts({**inherited, **(timeouts or {})})
    cleanup_token = _cleanup_end.set(None)
    token = _settings.set(
        (policy, Path(log_dir) if log_dir is not None else inherited_dir)
    )
    try:
        yield
    finally:
        _settings.reset(token)
        _cleanup_end.reset(cleanup_token)


@contextmanager
def deadline(seconds: float, *, fresh: bool = False) -> Iterator[None]:
    end = time.monotonic() + seconds
    inherited = _deadline.get()
    if not fresh and inherited is not None:
        end = min(end, inherited)
    token = _deadline.set(end)
    try:
        yield
    finally:
        _deadline.reset(token)


def bounded[**P, R](category: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def call(*args: P.args, **kwargs: P.kwargs) -> R:
            with deadline(limit(category)):
                return function(*args, **kwargs)

        return call

    return decorate


class Cancelled(KeyboardInterrupt):
    def __init__(self, signum: int) -> None:
        self.signum = signum
        super().__init__(f"Cancelled by signal {signum}")


@contextmanager
def cancellation_signals() -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def cancel(signum: int, frame: FrameType | None) -> NoReturn:
        raise Cancelled(signum)

    try:
        for sig in previous:
            signal.signal(sig, cancel)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


class ProcessError(RuntimeError):
    def __init__(
        self, operation: str, returncode: int | None, log: str | Path | None
    ) -> None:
        self.operation, self.returncode, self.log = operation, returncode, log
        super().__init__(f"{operation} failed (exit {returncode}); logs: {log}")


class ProcessTimeout(ProcessError):
    def __init__(self, operation: str, seconds: float, log: str | Path | None) -> None:
        super().__init__(operation, None, log)
        self.seconds = seconds
        self.args = (f"{operation} exceeded its {seconds:g}s deadline; logs: {log}",)


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str
    duration: float
    log: Path


class ManagedProcess:
    def __init__(
        self,
        argv: Sequence[str | os.PathLike[str]],
        *,
        operation: str,
        category: str = "command",
        timeout: float | None = None,
        cwd: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        output: str | os.PathLike[str] | None = None,
        input: str | bytes | None = None,
    ) -> None:
        if isinstance(argv, (str, bytes)) or not argv:
            raise TypeError("Commands require a nonempty argument list")
        self.operation = operation
        self.timeout = remaining(limit(category) if timeout is None else timeout)
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ProcessTimeout(operation, self.timeout, None)
        self.started = time.monotonic()
        self.closed = False
        self.proc: subprocess.Popen[bytes] | None = None
        _, directory = settings()
        directory.mkdir(parents=True, exist_ok=True)
        self.log = directory / f"{next(_counter):04d}-{uuid4().hex[:8]}"
        self.events = directory / "commands.jsonl"
        self.out_path = (
            Path(output) if output is not None else self.log.with_suffix(".stdout.log")
        )
        self.err_path = self.log.with_suffix(".stderr.log")
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self.out: IO[bytes] | None = None
        self.err: IO[bytes] | None = None
        self.input_file: IO[bytes] | None = None
        try:
            self.out = self.out_path.open("wb")
            self.err = self.err_path.open("wb")
            if input is not None:
                # Kept open for the child's stdin; closed with the logs.
                self.input_file = tempfile.TemporaryFile()  # noqa: SIM115
                self.input_file.write(
                    input.encode() if isinstance(input, str) else input
                )
                self.input_file.seek(0)
            inherited_session = os.environ.get("SIEVE_MANAGED_SESSION")
            self.owns_session = not (
                inherited_session
                and inherited_session.isdigit()
                and int(inherited_session) == os.getsid(0)
            )
            arguments = [os.fspath(arg) for arg in argv]
            if self.owns_session:
                # exec keeps the session leader PID; nested Sieve commands can
                # then create groups without escaping the owned session.
                bootstrap = "import os,sys;os.environ['SIEVE_MANAGED_SESSION']=str(os.getsid(0));os.execvpe(sys.argv[1],sys.argv[1:],os.environ)"
                arguments = [sys.executable, "-c", bootstrap, *arguments]
            self.proc = subprocess.Popen(
                arguments,
                cwd=cwd,
                env={**os.environ, **env} if env is not None else None,
                stdin=self.input_file
                if self.input_file is not None
                else subprocess.DEVNULL,
                stdout=self.out,
                stderr=self.err,
                start_new_session=self.owns_session,
                process_group=None if self.owns_session else 0,
            )
            print(  # noqa: T201  # the user follows long commands by this line
                f"[sieve] {operation}: started (limit {self.timeout:g}s; logs {self.log})",
                flush=True,
            )
            self.event(
                "started",
                timeout_seconds=self.timeout,
                cwd=str(Path(cwd or Path.cwd()).resolve()),
            )
        except BaseException:
            self.close("start_failed")
            raise

    @property
    def running(self) -> subprocess.Popen[bytes]:
        if self.proc is None:
            raise RuntimeError(f"{self.operation} has no process")
        return self.proc

    def event(self, status: str, **fields: object) -> None:
        # Labels, never environment values or full argv (which can carry secrets).
        data = {
            "operation": self.operation,
            "status": status,
            "pid": self.proc.pid if self.proc is not None else None,
            "elapsed_seconds": time.monotonic() - self.started,
            "stdout_log": os.path.relpath(self.out_path, self.events.parent),
            "stderr_log": os.path.relpath(self.err_path, self.events.parent),
            **fields,
        }
        with self.events.open("a") as stream:
            stream.write(json.dumps(data) + "\n")

    def groups(self) -> set[int]:
        # Only the process boundary uses ps. It is bounded independently so an
        # expired workload deadline cannot prevent descendant discovery.
        rows = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,pgid="],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        ).stdout
        processes = [
            tuple(map(int, line.split())) for line in rows.splitlines() if line.strip()
        ]
        leader = self.running.pid
        selected = {leader}
        if self.owns_session:
            groups = {leader}
            for pid, _, group in processes:
                try:
                    if os.getsid(pid) == leader:
                        groups.add(group)
                except ProcessLookupError:
                    pass
            return groups - {os.getpgrp()}
        while True:
            descendants = {pid for pid, parent, _ in processes if parent in selected}
            if descendants <= selected:
                break
            selected.update(descendants)
        return {group for pid, _, group in processes if pid in selected} | {leader}

    def group_alive(self, group: int) -> bool:
        try:
            os.killpg(group, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return self.running.poll() is None

    def signal_groups(self, groups: set[int], signum: int) -> None:
        for group in groups:
            try:
                os.killpg(group, signum)
            except ProcessLookupError:
                pass
            except PermissionError:
                if self.group_alive(group):
                    # Darwin has a short interval where an exiting child is
                    # unsignalable but has not become waitable yet.
                    self.running.wait(timeout=2)

    def terminate(self) -> None:
        proc = self.proc
        if proc is None:
            return
        groups = self.groups()
        self.signal_groups(groups, signal.SIGTERM)
        grace = limit("terminate")
        if _in_cleanup.get():
            grace = min(grace, remaining(grace))
        end = time.monotonic() + grace
        proc.poll()
        while (
            any(self.group_alive(group) for group in groups) and time.monotonic() < end
        ):
            proc.poll()
            if self.owns_session:
                discovered = self.groups()
                self.signal_groups(discovered - groups, signal.SIGTERM)
                groups.update(discovered)
            time.sleep(min(0.05, max(0, end - time.monotonic())))
        self.signal_groups(groups, signal.SIGKILL)
        proc.wait(timeout=2)

    def close(self, status: str = "stopped") -> None:
        if self.closed:
            return
        self.closed = True
        primary = sys.exception()
        try:
            self.terminate()
        except Exception as error:
            if primary is None:
                raise
            primary.add_note(f"Process cleanup also failed: {error}")
        finally:
            for stream in (self.out, self.err, self.input_file):
                if stream is not None:
                    stream.close()
            # A full or unavailable log volume must not hide the original failure.
            with suppress(OSError):
                self.event(
                    status,
                    returncode=self.proc.returncode if self.proc is not None else None,
                )

    def wait(
        self,
        *,
        check: bool = True,
        capture_output: bool = False,
        max_capture_bytes: int = 8 * 1024 * 1024,
    ) -> Result:
        status = "failed"
        try:
            try:
                seconds = max(0, self.timeout - (time.monotonic() - self.started))
                code = self.running.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                status = "timed_out"
                raise ProcessTimeout(self.operation, self.timeout, self.log) from None
            status = "completed" if code == 0 else "failed"
            if check and code:
                raise ProcessError(self.operation, code, self.log)
        except KeyboardInterrupt, SystemExit:
            status = "cancelled"
            raise
        finally:
            self.close(status)
        out = err = ""
        if capture_output:
            if (
                max(self.out_path.stat().st_size, self.err_path.stat().st_size)
                > max_capture_bytes
            ):
                raise ProcessError(
                    self.operation + " output exceeds capture limit", code, self.log
                )
            out = self.out_path.read_text(errors="replace")
            err = self.err_path.read_text(errors="replace")
        return Result(code, out, err, time.monotonic() - self.started, self.log)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close("cancelled" if kind else "stopped")


def run(
    argv: Sequence[str | os.PathLike[str]],
    *,
    operation: str,
    check: bool = True,
    capture_output: bool = False,
    category: str = "command",
    timeout: float | None = None,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    output: str | os.PathLike[str] | None = None,
    input: str | bytes | None = None,
) -> Result:
    with (
        cancellation_signals(),
        ManagedProcess(
            argv,
            operation=operation,
            category=category,
            timeout=timeout,
            cwd=cwd,
            env=env,
            output=output,
            input=input,
        ) as child,
    ):
        return child.wait(check=check, capture_output=capture_output)


_cleanup_end: ContextVar[float | None] = ContextVar(
    "sieve_cleanup_deadline", default=None
)
_in_cleanup: ContextVar[bool] = ContextVar("sieve_in_cleanup", default=False)


def reset_cleanup_budget() -> None:
    _cleanup_end.set(None)


@contextmanager
def cleanup_budget() -> Iterator[None]:
    end = _cleanup_end.get()
    if end is None:
        end = time.monotonic() + limit("cleanup")
        _cleanup_end.set(end)
    token = _in_cleanup.set(True)
    try:
        with deadline(max(0, end - time.monotonic()), fresh=True):
            yield
    finally:
        _in_cleanup.reset(token)


@contextmanager
def wall_timeout(operation: str, seconds: float) -> Iterator[None]:
    """Bound synchronous SDK calls, including a peer that trickles response data."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Bounded SDK calls require the main thread")
    seconds = remaining(seconds)
    if seconds <= 0:
        raise ProcessTimeout(operation, seconds, None)
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    if previous_timer[0] and not isinstance(previous_handler, _Expire):
        raise RuntimeError("SIGALRM is already owned by another deadline handler")
    started = time.monotonic()

    signal.signal(signal.SIGALRM, _Expire(operation, seconds))
    signal.setitimer(
        signal.ITIMER_REAL,
        min(seconds, previous_timer[0]) if previous_timer[0] else seconds,
    )
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0]:
            leftover = previous_timer[0] - (time.monotonic() - started)
            if leftover > 0:
                signal.setitimer(signal.ITIMER_REAL, leftover, previous_timer[1])


class _Expire:
    """SIGALRM handler for wall_timeout; nested deadlines recognize it by type."""

    def __init__(self, operation: str, seconds: float) -> None:
        self.operation, self.seconds = operation, seconds

    def __call__(self, signum: int, frame: FrameType | None) -> NoReturn:
        raise ProcessTimeout(self.operation, self.seconds, None)
