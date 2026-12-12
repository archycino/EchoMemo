"""Watch Markdown changes and reconcile coalesced filesystem batches."""

from collections.abc import Callable, Iterable
import logging
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .config import is_valid_memory_path, is_valid_path_component


_LOG = logging.getLogger(__name__)
_FULL_SCAN = object()
_STOP = object()


class _Events(FileSystemEventHandler):
    def __init__(self, root: Path, queue: Queue):
        self.root = root
        self.queue = queue

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type not in {"created", "deleted", "modified", "moved", "closed"}:
            return
        paths = tuple(
            path.relative_to(self.root)
            for location in (event.src_path, event.dest_path)
            if location and (path := Path(location)).is_relative_to(self.root)
        )
        if event.is_directory:
            if event.event_type in {"created", "moved", "deleted"} and any(
                all(is_valid_path_component(part) for part in path.parts) for path in paths
            ):
                # A new or moved subtree may arrive as only one directory event.
                self.queue.put(_FULL_SCAN)
            return
        changed_files = tuple(self.root / path for path in paths if is_valid_memory_path(path))
        if changed_files:
            self.queue.put(changed_files)


class MemoryWatcher:
    """Pass a reconcile callback that acquires the shared lock and runs recovery."""

    def __init__(
        self, root: Path, reconcile: Callable[[Iterable[Path] | None], object], *,
        debounce_seconds: float = 0.2, rescan_seconds: float = 60.0,
    ):
        if debounce_seconds < 0 or rescan_seconds <= 0:
            raise ValueError("Watcher requires a nonnegative debounce and positive rescan period")
        self._root = root.resolve()
        self._reconcile = reconcile
        self._debounce = debounce_seconds
        self._rescan = rescan_seconds
        self._queue = Queue()
        # Windows watchdog batches notifications for this interval before our own debounce.
        self._observer = Observer(timeout=0.1)
        self._thread = Thread(name="echomemo-reconcile", target=self._process, daemon=True)

    def start(self) -> None:
        self._observer.schedule(_Events(self._root, self._queue), str(self._root), recursive=True)
        self._observer.start()
        self._queue.put(_FULL_SCAN)
        self._thread.start()

    def stop(self) -> None:
        self._observer.stop()
        self._observer.join()
        self._queue.put(_STOP)
        self._thread.join()

    def _process(self) -> None:
        next_scan = monotonic() + self._rescan
        while True:
            try:
                first = self._queue.get(timeout=max(0, next_scan - monotonic()))
            except Empty:
                first = _FULL_SCAN
            if first is _STOP:
                return
            batch = [] if first is _FULL_SCAN else list(first)
            full = first is _FULL_SCAN
            deadline = monotonic() + self._debounce
            while monotonic() < deadline:
                try:
                    event = self._queue.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    break
                if event is _STOP:
                    return
                if event is _FULL_SCAN:
                    full = True
                else:
                    batch.extend(event)
            full = full or monotonic() >= next_scan
            try:
                # Windows 的 Path 比较不区分大小写，改名事件的两种拼写都要保留。
                self._reconcile(None if full else tuple({path.as_posix(): path for path in batch}.values()))
            except Exception:
                _LOG.exception("Memory filesystem reconciliation failed")
                next_scan = monotonic() + min(1, self._rescan)
                continue
            if full:
                next_scan = monotonic() + self._rescan
