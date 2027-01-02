"""Cross-platform helpers for paihuo (stdlib only, Python 3.9+)."""

from __future__ import annotations

import errno
import os
import signal
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import unquote, urlsplit

IS_WINDOWS = os.name == "nt"

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore

LOCK_EX = getattr(fcntl, "LOCK_EX", 2)
LOCK_SH = getattr(fcntl, "LOCK_SH", 1)
LOCK_NB = getattr(fcntl, "LOCK_NB", 4)
LOCK_UN = getattr(fcntl, "LOCK_UN", 8)

CDP_PLUGIN_NAMES = frozenset({"grokbot", "gemini", "doubao"})

CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def prefer_utf8_stdio() -> None:
    """On Windows, steer stdio and the C locale toward UTF-8."""
    if not IS_WINDOWS:
        return
    os.environ.setdefault("PYTHONUTF8", "1")
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def executable_in_path(name: str, path: str) -> Optional[str]:
    """Resolve a command name for subprocess argv (includes `.cmd` on Windows)."""
    raw = name.strip()
    if not raw:
        return None
    found = shutil.which(raw, path=path)
    if found:
        return found
    if IS_WINDOWS and not raw.lower().endswith((".exe", ".cmd", ".bat", ".com")):
        for suffix in (".exe", ".cmd", ".bat", ".com"):
            found = shutil.which(raw + suffix, path=path)
            if found:
                return found
    return None


def file_uri_to_path(uri: str) -> str:
    """Turn a `file:` URI (as from `pathlib.Path.as_uri()`) into a local path."""
    parts = urlsplit(uri)
    if parts.scheme != "file":
        raise ValueError("not a file URI")
    path = unquote(parts.path)
    if IS_WINDOWS:
        if parts.netloc not in ("", "localhost"):
            unc = ("//%s%s" % (parts.netloc, path)).replace("/", "\\")
            return os.path.normpath(unc)
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return os.path.normpath(path.replace("/", "\\"))
    return path


def _coerce_fd(fd: int) -> int:
    getter = getattr(fd, "fileno", None)
    if getter is not None:
        return getter()
    return fd


def _msvcrt_lock(fd: int, exclusive: bool, nonblocking: bool) -> None:
    if msvcrt is None:
        return
    if exclusive:
        mode = msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK
    else:
        # LK_RLCK / LK_NBRLCK are read locks (closest stdlib equivalent to LOCK_SH).
        mode = msvcrt.LK_NBRLCK if nonblocking else msvcrt.LK_RLCK
    try:
        msvcrt.locking(fd, mode, 1)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            raise BlockingIOError(errno.EACCES, "file is locked") from exc
        raise


def flock(fd: int, operation: int) -> None:
    if IS_WINDOWS:
        if operation & LOCK_UN:
            funlock(_coerce_fd(fd))
            return
        nonblocking = bool(operation & LOCK_NB)
        exclusive = bool(operation & LOCK_EX) or not (operation & LOCK_SH)
        _msvcrt_lock(_coerce_fd(fd), exclusive, nonblocking)
        return
    if fcntl is None:
        return
    fcntl.flock(fd, operation)


def funlock(fd: int) -> None:
    if IS_WINDOWS:
        if msvcrt is None:
            return
        try:
            msvcrt.locking(_coerce_fd(fd), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    if fcntl is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def popen_group_kwargs() -> Dict[str, Any]:
    if IS_WINDOWS:
        return {"creationflags": CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def process_group_alive(pid: int) -> bool:
    if IS_WINDOWS:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    try:
        os.killpg(pid, 0)
    except OSError:
        return False
    return True


def signal_process_group(proc: subprocess.Popen, signum: int) -> None:
    if IS_WINDOWS:
        if signum == signal.SIGINT:
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            except (OSError, ValueError):
                proc.terminate()
        else:
            proc.terminate()
        return
    try:
        os.killpg(proc.pid, signum)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def kill_process_group(proc: Optional[subprocess.Popen]) -> bool:
    """End a process group. Returns whether SIGTERM (or equivalent) was enough."""
    if not proc:
        return True
    if IS_WINDOWS:
        try:
            proc.terminate()
        except OSError:
            return False
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return True
            time.sleep(0.02)
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            sys.stderr.write("process %d did not exit\n" % proc.pid)
        return False

    def signal_group(signum: int) -> bool:
        try:
            os.killpg(proc.pid, signum)
            return True
        except OSError:
            return False

    signal_group(signal.SIGTERM)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if proc.poll() is not None and not signal_group(0):
            return True
        time.sleep(0.02)
    signal_group(signal.SIGKILL)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        sys.stderr.write("process %d did not exit\n" % proc.pid)
    return False


def set_nonblocking(fd: int, nonblocking: bool = True) -> None:
    setter = getattr(os, "set_blocking", None)
    if setter is None:
        return
    try:
        setter(fd, not nonblocking)
    except (OSError, ValueError):
        pass


def cdp_plugin_blocked(name: str) -> bool:
    return IS_WINDOWS and name in CDP_PLUGIN_NAMES


WINDOWS_CDP_UNSUPPORTED = "CDP plugins are not supported on native Windows"