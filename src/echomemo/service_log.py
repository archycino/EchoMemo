"""Bounded diagnostics for the managed background service."""

from datetime import datetime, timezone
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


_FILE_LIMIT = 256 * 1024
_PREVIEW_LIMIT = 32 * 1024
_BACKGROUND_FAILURES = {
    "echomemo.watcher": {"Memory filesystem reconciliation failed"},
    "echomemo.reading_store": {"Skipping unavailable reading path store", "Skipping reading path update"},
    "echomemo.vector_settings": {"Cannot read local vector settings", "Background vector update failed"},
}


def _tail(path: Path, limit: int) -> tuple[bytes, bool]:
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            start = max(0, size - limit)
            # Retain a whole first line even when the offset falls on its boundary.
            stream.seek(max(0, start - 1))
            data = stream.read(limit + bool(start))
    except FileNotFoundError:
        return b"", False
    return (data.partition(b"\n")[2] if start else data), bool(start)


def recent_log(path: Path, *, export: bool = False) -> dict:
    limit = 2 * _FILE_LIMIT if export else _PREVIEW_LIMIT
    current, truncated = _tail(path, min(limit, _FILE_LIMIT))
    previous = b""
    if not truncated:
        previous, truncated = _tail(path.with_name(path.name + ".1"), min(limit - len(current), _FILE_LIMIT))
    return {"text": (previous + current).decode("utf-8", errors="replace"), "truncated": truncated}


def fault_location(error: BaseException) -> str:
    """Use source locations without paths, source text, exception messages or locals."""
    location = ""
    trace = error.__traceback__
    while trace is not None:
        frame = trace.tb_frame
        module = frame.f_globals.get("__name__", "")
        if module.startswith("echomemo.") or (module == "__main__" and frame.f_code.co_name == "_worker"):
            location = f" at {module}.{frame.f_code.co_name}:{trace.tb_lineno}"
        trace = trace.tb_next
    return f"{type(error).__name__}{location}"


class _DiagnosticHandler(RotatingFileHandler):
    def handleError(self, record):
        # Logging failures must not interfere with the daemon or print request context.
        pass


class _BackgroundFailures(logging.Handler):
    def __init__(self, service_log):
        super().__init__(logging.WARNING)
        self.service_log = service_log

    def emit(self, record):
        if isinstance(record.msg, str) and record.msg in _BACKGROUND_FAILURES.get(record.name, ()):
            error = record.exc_info[1] if record.exc_info else None
            message = record.msg if error is None else f"{record.msg} ({fault_location(error)})."
            self.service_log.event(message, level=record.levelno)


class ServiceLog:
    def __init__(self, path: Path):
        self.path = path
        self.handler = _DiagnosticHandler(path, maxBytes=_FILE_LIMIT, backupCount=1, encoding="utf-8", delay=True)
        self.failures = _BackgroundFailures(self)
        for name in _BACKGROUND_FAILURES:
            logging.getLogger(name).addHandler(self.failures)

    def event(self, message: str, *, level: int = logging.INFO) -> None:
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
        text = f"{when} {logging.getLevelName(level):7} {message}"
        self.handler.handle(logging.LogRecord(__name__, level, "", 0, text, (), None))

    def read(self, *, export: bool = False) -> dict:
        # Serialize with rotation so a read sees each file at most once.
        with self.handler.lock:
            return recent_log(self.path, export=export)

    def close(self) -> None:
        for name in _BACKGROUND_FAILURES:
            logging.getLogger(name).removeHandler(self.failures)
        self.handler.close()
