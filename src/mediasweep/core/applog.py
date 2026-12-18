"""The app's own error log: unexpected errors are written here so they're never lost.

~/.local/share/mediasweep/errors/mediasweep.log (rotating, 3 x 1 MiB), folder 0700 and files 0600. Everything
written is redacted first: the home folder becomes "~", the user name in removable-media paths becomes "<user>",
and API keys, tokens and passwords are blanked, so the log (or "Copy details") can be shared in a bug report.

crash.log catches hard crashes (a segfault inside Qt, say) through faulthandler; take_previous_crash() hands that
text over on the next start. No Qt here: install_hooks() works with any callback.
"""

from __future__ import annotations

import faulthandler
import getpass
import logging
import logging.handlers
import os
import platform
import re
import sys
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path

from . import paths

LOGGER = "mediasweep"
MAX_BYTES = 1 << 20
BACKUPS = 2

_SECRET = re.compile(
    r"(?i)(api[_-]?key|apikey|access[_-]?token|token|password|passwd|secret)(['\"]?\s*[:=]\s*['\"]?)[^\s&'\",;)}]+")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]+")
_crash_file = None   # kept open for faulthandler


def log_dir() -> Path:
    return paths.data_dir() / "errors"


def log_path() -> Path:
    return log_dir() / "mediasweep.log"


def crash_path() -> Path:
    return log_dir() / "crash.log"


def redact(text: str) -> str:
    """Remove what shouldn't leave this computer: secrets, the home folder, the user name in mount paths."""
    text = _BEARER.sub(r"\1 <hidden>", text)
    text = _SECRET.sub(r"\1\2<hidden>", text)
    home = str(Path.home())
    if len(home) > 1:
        text = re.sub(re.escape(home) + r"(?![\w.-])", "~", text)
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    if user:
        text = re.sub(r"(/(?:run/)?media/)" + re.escape(user) + r"(?![\w.-])", r"\1<user>", text)
    return text


class _Redacting(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class _PrivateFileHandler(logging.handlers.RotatingFileHandler):
    def _open(self):
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.chmod(self.baseFilename, 0o600)
        return os.fdopen(fd, "a", encoding=self.encoding or "utf-8")


def setup(version: str = "", extra: str = "") -> logging.Logger:
    """Start writing the log (once per process). `extra`: versions the caller knows, e.g. Qt's."""
    log = logging.getLogger(LOGGER)
    want = str(log_path())
    if not any(getattr(h, "baseFilename", None) == want for h in log.handlers):
        for h in list(log.handlers):
            if isinstance(h, _PrivateFileHandler):
                log.removeHandler(h)
                h.close()
        os.chmod(paths.ensure(log_dir()), 0o700)
        handler = _PrivateFileHandler(want, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        handler.setFormatter(_Redacting("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    log.info("mediasweep %s started (Python %s, %s%s)", version or "?", platform.python_version(),
             platform.platform(terse=True), f", {extra}" if extra else "")
    return log


def enable_crash_file() -> None:
    """Hard crashes (segfaults, aborts) write their Python stack to crash.log, read back on the next start."""
    global _crash_file
    if _crash_file is not None:
        return
    paths.ensure(log_dir())
    fd = os.open(crash_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.fchmod(fd, 0o600)
    _crash_file = os.fdopen(fd, "a")
    faulthandler.enable(_crash_file, all_threads=True)


def disable_crash_file() -> None:
    global _crash_file
    if _crash_file is None:
        return
    faulthandler.disable()
    _crash_file.close()
    _crash_file = None


def take_previous_crash() -> str:
    """What crash.log caught last time (redacted), copied into the log; crash.log is emptied. "" if nothing."""
    p = crash_path()
    try:
        text = p.read_text(errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    text = redact(text)
    logging.getLogger(LOGGER).error("mediasweep closed unexpectedly last time:\n%s", text)
    with open(p, "w"):
        pass
    return text


@dataclass
class ErrorReport:
    summary: str    # one line: "FileNotFoundError: ~/x"
    details: str    # redacted, ready to paste in a bug report
    where: str = ""
    key: str = ""   # same problem from the same place -> same key

    @classmethod
    def from_text(cls, tb: str, where: str = "", version: str = "") -> ErrorReport:
        tb = redact(tb.rstrip())
        lines = [ln for ln in tb.splitlines() if ln.strip()]
        summary = lines[-1].strip() if lines else "Unknown error"
        frames = re.findall(r'File "([^"]+)", line (\d+)', tb)
        last = frames[-1] if frames else ("", "")
        key = f"{summary.split(':', 1)[0]}@{os.path.basename(last[0])}:{last[1]}"
        head = f"mediasweep {version or '?'} · Python {platform.python_version()} · {platform.platform(terse=True)}"
        details = head + (f"\nWhile: {where}" if where else "") + "\n\n" + tb
        return cls(summary=summary, details=details, where=where, key=key)


def report(tb: str, where: str = "", version: str = "") -> ErrorReport:
    """Write an error (a formatted traceback) to the log and return it ready to show."""
    rep = ErrorReport.from_text(tb, where, version)
    logging.getLogger(LOGGER).error("Unexpected error%s:\n%s", f" while {where}" if where else "", rep.details)
    return rep


_warned: set[str] = set()


def warn(message: str, *args, once: str | None = None, exc: bool = True) -> bool:
    """Something went wrong that the app works around (a thumbnail, a fallback, a nice-to-have file): write it to
    the log as a warning, with the current exception's traceback when `exc` and one is being handled. With `once`,
    only the first warning with that key is written this session. True if it was written."""
    if once is not None:
        if once in _warned:
            return False
        _warned.add(once)
    logging.getLogger(LOGGER).warning(message, *args, exc_info=exc and sys.exc_info()[0] is not None)
    return True


def report_exception(exc_type, exc, tb, where: str = "", version: str = "") -> ErrorReport:
    return report("".join(traceback.format_exception(exc_type, exc, tb)), where, version)


def install_hooks(on_error, version: str = "") -> None:
    """Uncaught errors (any thread) are logged, then on_error(ErrorReport) is called on that same thread.
    Ctrl+C (KeyboardInterrupt) keeps Python's own behaviour."""
    old_sys = sys.excepthook

    def sys_hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            old_sys(exc_type, exc, tb)
            return
        _deliver(on_error, report_exception(exc_type, exc, tb, version=version))

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "a background thread"
        _deliver(on_error, report_exception(args.exc_type, args.exc_value, args.exc_traceback,
                                            where=f"running {name}", version=version))

    sys.excepthook = sys_hook
    threading.excepthook = thread_hook


def _deliver(on_error, rep: ErrorReport) -> None:
    try:
        on_error(rep)
    except Exception:   # the error reporter itself must never loop
        logging.getLogger(LOGGER).exception("Could not show the error")
