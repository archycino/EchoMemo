"""Serialize writes and publish the filesystem journal with the index transaction."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time
from typing import Callable
from uuid import UUID, uuid4

from .config import is_valid_memory_path, is_valid_path_component
from .errors import IndexErrorState, WriteError

INDEX_FORMAT = 9
_RECOVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS git_reviewed (version TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS originals (hash TEXT PRIMARY KEY, raw BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS change_history (
    seq INTEGER PRIMARY KEY, tx_id TEXT UNIQUE NOT NULL, recorded TEXT DEFAULT CURRENT_TIMESTAMP,
    info TEXT NOT NULL, reviewed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS change_files (
    tx_id TEXT NOT NULL, path TEXT NOT NULL, before_hash TEXT, after_hash TEXT,
    bin_action TEXT, PRIMARY KEY(tx_id,path)
);
CREATE TABLE IF NOT EXISTS mutation_log (
    tx_id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK(state IN ('prepared', 'committed', 'conflict')),
    manifest BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mutation_prepared ON mutation_log(state) WHERE state = 'prepared';
CREATE TABLE IF NOT EXISTS trash_entries (
    entry_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, metadata TEXT NOT NULL, restored_by TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS trash_active ON trash_entries(node_id) WHERE restored_by IS NULL;
CREATE TABLE IF NOT EXISTS write_receipts (
    request_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL
);
"""


def apply_schema(db, schema):
    """Run the fixed DDL in the caller's transaction, without executescript's implicit commit."""
    for statement in schema.split(";"):
        if statement.strip():
            db.execute(statement)


def verify_recovery_schema(db):
    required = {"git_reviewed", "originals", "change_history", "change_files",
                "mutation_log", "trash_entries", "write_receipts"}
    missing = required.difference(name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'"))
    if missing:
        raise LibraryStateError("恢复记录不完整，请检查备份或从原文重建。缺少 " + ", ".join(sorted(missing)))


class UnsafePath(ValueError):
    """A requested write is outside the Markdown library or traverses a link."""


class LibraryStateError(ValueError):
    """The selected index and recovery state do not belong to this library."""


class RecoveryPending(RuntimeError):
    """The durable operation can be inspected or recovered by tx_id."""

    def __init__(self, tx_id: str):
        super().__init__(f"写入 {tx_id} 等待恢复。请检查磁盘空间和文件占用，必要时用 recover 查看详情。")
        self.tx_id = tx_id


def content_hash(raw: bytes | None) -> str | None:
    return None if raw is None else sha256(raw).hexdigest()


def unique_index_entry(db, node_id):
    """The path and version a caller can unambiguously read back by ID."""
    return db.execute("""
        SELECT rel_path,content_hash FROM nodes WHERE node_id=?1 AND NOT EXISTS (
            SELECT 1 FROM index_issues WHERE code='duplicate_id' AND detail=?1
        )
    """, (node_id,)).fetchone()


def fits_filename_limits(relative: str) -> bool:
    # Check components even when a missing parent hides an invalid filename.
    for part in relative.split("/"):
        size = len(part.encode("utf-16-le")) // 2 if os.name == "nt" else len(os.fsencode(part))
        if size > 255:
            return False
    return True


def _location(root: Path, rel_path: str) -> Path:
    normalized = rel_path.replace("\\", "/")
    if not is_valid_memory_path(normalized):
        raise UnsafePath("Expected a Markdown path in a visible top-level memory folder")
    if root.is_symlink() or root.is_junction():
        raise UnsafePath("The memory library root has become a link or junction")
    if root.exists() and not root.is_dir():
        raise UnsafePath("The memory library root is not a directory")
    current = root
    parts = normalized.split("/")
    for index, part in enumerate(parts):
        current /= part
        if current.is_symlink() or current.is_junction():
            raise UnsafePath("Memory writes cannot traverse links or junctions")
        if index < len(parts) - 1 and current.exists() and not current.is_dir():
            raise UnsafePath("A memory directory path contains a regular file")
    if not current.resolve().is_relative_to(root):
        raise UnsafePath("Memory path escapes the library")
    if current.exists() and not current.is_file():
        raise UnsafePath("Memory path does not refer to a regular file")
    return current


def checked_file(root: Path, rel_path: str) -> Path:
    path = _location(root, rel_path)
    if path.is_file() and path.stat().st_nlink != 1:
        raise UnsafePath("Memory files cannot be hard links")
    return path


def read_bytes(root: Path, rel_path: str) -> bytes | None:
    file = checked_file(root, rel_path)
    try:
        return file.read_bytes()
    except FileNotFoundError:
        return None
    except (NotADirectoryError, IsADirectoryError) as error:
        raise UnsafePath("The memory path no longer refers to a regular file") from error


def resolve_memory_spelling(root: Path, relative: str) -> str:
    """Use on-disk spelling for existing parts of a validated relative path."""
    path = root / relative
    existing = path
    while existing != root:
        try:
            actual = existing.resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            existing = existing.parent
            continue
        # Windows 路径相等允许大小写差异，但这里保留磁盘拼写。其他别名交给原有路径检查。
        if actual == existing:
            if str(actual) != str(existing):
                current = existing
                while current != root:
                    if current.is_symlink() or current.is_junction():
                        return relative
                    current = current.parent
            return (actual / path.relative_to(existing)).relative_to(root).as_posix()
        break
    return relative


def memory_entries(root: Path) -> Iterator[tuple[str, os.DirEntry]]:
    """Reuse directory metadata when checking for external edits, including on Windows."""
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if is_valid_path_component(entry.name) and not path.is_junction():
                        pending.append(path)
                elif entry.is_file(follow_symlinks=False):
                    relative = path.relative_to(root).as_posix()
                    if is_valid_memory_path(relative):
                        yield relative, entry


def iter_memory_paths(root: Path) -> Iterator[str]:
    for relative, _ in memory_entries(root):
        yield relative


def changed_memory_paths(root: Path, db: sqlite3.Connection) -> Iterator[str]:
    """Compare directory metadata with the current index without opening every document."""
    previous = {p: (m, n) for p, m, n in db.execute("SELECT rel_path,mtime_ns,file_size FROM nodes")}
    for path, entry in memory_entries(root):
        stamp = previous.pop(path, None)
        if stamp is None:
            yield path
            continue
        # Windows DirEntry.stat lacks a usable link count. Verify before reusing a row.
        try:
            info = (os.stat(entry.path, follow_symlinks=False) if os.name == "nt"
                    else entry.stat(follow_symlinks=False))
        except OSError:
            # Let the per-document read distinguish a deletion from an inaccessible file.
            yield path
            continue
        if info.st_nlink != 1 or (info.st_mtime_ns, info.st_size) != stamp:
            yield path
    yield from previous


def library_lock(memory_root: Path, *, timeout: float = 30.0, existing: bool = False):
    return file_lock(memory_root.parent / ".echomemo.lock", timeout=timeout, existing=existing)


@contextmanager
def file_lock(lock: Path, *, timeout: float = 30.0, existing: bool = False, cancel=None):
    """Lock a fixed byte on Windows or a file descriptor on POSIX."""
    _require_local_file(lock)
    with lock.open("rb" if existing else "a+b", buffering=0) as file:
        if not file.seek(0, os.SEEK_END):
            if existing:
                raise LibraryStateError("Expected an initialized memory library lock")
            file.write(b"\0")
        file.seek(0)
        if os.name == "nt":
            import msvcrt

            def acquire():
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)

        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for the memory library lock") from error
                if cancel is None:
                    time.sleep(0.025)
                elif cancel.wait(0.1):
                    raise TimeoutError("Lock wait cancelled") from error
        try:
            yield
        finally:
            release()


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def connect_database(path: Path, *, existing: bool = False) -> sqlite3.Connection:
    """Share durability and foreign-key settings across all index writers."""
    target = path.as_uri() + "?mode=rw" if existing else path
    connection = sqlite3.connect(target, uri=existing, isolation_level=None, timeout=5)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=5000")
    connection.execute("PRAGMA synchronous=FULL")
    return connection


def _require_local_file(path: Path) -> None:
    if (path.is_symlink() or path.is_junction() or path.resolve() != path
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise LibraryStateError(f"Expected a private regular file at {path}")


def _local_paths(memory_root: Path, proposed: Path) -> tuple[Path, Path]:
    root = memory_root.resolve()
    database = root.parent / ".data" / "index.sqlite"
    if root != memory_root.absolute() or root != root.parent / "Memory":
        raise LibraryStateError(f"{database} already serves the sibling Memory directory")
    if proposed.absolute() != database:
        raise LibraryStateError(f"Memory library {root} already uses {database}")
    marker = root.parent / ".echomemo-initialized"
    # Resolve each parent once. On Windows, resolving every missing SQLite
    # sidecar separately repeatedly walks the same directory tree.
    if database.parent.resolve() != database.parent or database.parent.is_junction() or database.parent.is_symlink():
        raise LibraryStateError(f"Expected a private data directory at {database.parent}")
    names = ("index.sqlite", "index.sqlite-wal", "index.sqlite-shm", "index.sqlite-journal",
             "boot.json")
    for path in (marker, *(database.parent / name for name in names)):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            _require_local_file(path)
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise LibraryStateError(f"Expected a private regular file at {path}")
    return database, marker


def has_local_database(memory_root: Path, database: Path) -> bool:
    path, marker = _local_paths(memory_root, database)
    return marker.is_file() and path.is_file()


def _valid_library_id(value: str) -> bool:
    try:
        parsed = UUID(hex=value)
        return parsed.hex == value and parsed.version == 4
    except (ValueError, TypeError, AttributeError):
        return False


def _read_library_marker(marker: Path) -> str | None:
    try:
        raw = marker.read_bytes()
    except FileNotFoundError:
        return None
    try:
        value = raw.decode("ascii").rstrip("\n")
    except UnicodeError as error:
        raise LibraryStateError(f"Invalid library identity: {marker}") from error
    if not _valid_library_id(value):
        raise LibraryStateError(f"Invalid library identity: {marker}")
    return value


def _write_library_marker(marker: Path, library_id: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=marker.parent, prefix=".echomemo-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(f"{library_id}\n".encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(marker)
        _flush_dir(marker.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _database_identity(connection: sqlite3.Connection) -> dict[str, str]:
    if not connection.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='meta_state'").fetchone():
        return {}
    return dict(connection.execute(
        "SELECT key, value FROM meta_state WHERE key IN ('library_id', 'memory_root', 'role')"
    ))


def _verify_database_identity(state: dict[str, str], marker_id: str | None, database: Path,
                              role: str) -> None:
    owner = state.get("role")
    saved_root = state.get("memory_root")
    library_id = state.get("library_id")
    if owner is not None and owner != role:
        raise LibraryStateError(f"This database belongs to {owner}, expected {role}. Select a separate role.")
    if saved_root == "Memory" and owner == role and marker_id is not None and marker_id == library_id:
        return
    raise LibraryStateError(f"The EchoMemo database {database} belongs to another memory library")


def verify_database_identity(connection: sqlite3.Connection, root: Path, database: Path, role: str) -> None:
    """Read and verify ownership without modifying the database."""
    _, marker = _local_paths(root, database)
    _verify_database_identity(_database_identity(connection), _read_library_marker(marker), database, role)


def readonly_library_database(database: Path):
    """Let SQLite coordinate live WAL readers, including creation of its own sidecars.

    A missing WAL is only a momentary observation. Opening a live database as
    immutable would bypass SQLite locking while another connection records usage.
    """
    return closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True))


def routing_library_id(root: Path) -> str | None:
    """Read the routing marker without opening a live journal. The daemon verifies ownership."""
    _, marker = _local_paths(root, root.parent / ".data" / "index.sqlite")
    return _read_library_marker(marker)


def existing_library_id(root: Path, role: str) -> str:
    """Only verify an initialized library. Never create, repair or take ownership."""
    database, marker = _local_paths(root, root.parent / ".data" / "index.sqlite")
    identity = _read_library_marker(marker)
    if not identity or not database.is_file() or not root.is_dir():
        raise LibraryStateError("Expected an initialized library. Check the path and backup before rebuilding.")
    with readonly_library_database(database) as connection:
        _verify_database_identity(_database_identity(connection), identity, database, role)
        verify_index_format(connection)
    return identity


def verify_index_format(connection: sqlite3.Connection) -> int:
    saved = connection.execute("SELECT value FROM meta_state WHERE key='index_format'").fetchone()
    if not saved or saved[0] not in {"8", str(INDEX_FORMAT)}:
        raise IndexErrorState("Unsupported database format. Stop the service and use rebuild --from-markdown to back up local state and rebuild from Memory.")
    return int(saved[0])


def shared_database(memory_root: Path, proposed: Path, role: str, *, initialize: bool = True) -> Path:
    """Bind one fixed journal to Memory. The caller holds the role lock."""
    database, marker = _local_paths(memory_root, proposed)
    exists = database.is_file()
    if not exists and (marker.exists() or not initialize):
        raise LibraryStateError(f"The recovery database is missing. Restore a backup or rebuild --from-markdown: {database}")
    database.parent.mkdir(parents=True, exist_ok=True)
    marker_id = _read_library_marker(marker)
    with closing(connect_database(database, existing=exists)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if initialize and marker_id is None and not connection.execute("SELECT 1 FROM sqlite_schema").fetchone():
                # Even an unopened role can be shared or removed as soon as its identity is visible.
                apply_schema(connection, _RECOVERY_SCHEMA)
                connection.execute("CREATE TABLE meta_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                connection.executemany("INSERT INTO meta_state VALUES (?, ?)", [
                    ("memory_root", _path_key(memory_root)), ("role", role),
                    ("library_id", uuid4().hex), ("index_format", str(INDEX_FORMAT)),
                ])
            state = _database_identity(connection)
            if state.get("memory_root") == "Memory":
                _verify_database_identity(state, marker_id, database, role)
                verify_index_format(connection)
                verify_recovery_schema(connection)
                return database
            # Only an interrupted first initialization may finish publishing its marker.
            library_id = state.get("library_id", "")
            if (state.get("memory_root") != _path_key(memory_root) or state.get("role") != role
                    or not _valid_library_id(library_id) or marker_id not in (None, library_id)):
                raise LibraryStateError(f"The EchoMemo database {database} belongs to another memory library")
            verify_index_format(connection)
            verify_recovery_schema(connection)
        if marker_id is None:
            _write_library_marker(marker, library_id)
        connection.execute("UPDATE meta_state SET value='Memory' WHERE key='memory_root'")
    return database


@dataclass(frozen=True, slots=True)
class TrashMove:
    rel_path: str
    old_hash: str

    def encode(self) -> dict:
        return {"path": self.rel_path, "old_hash": self.old_hash}


@dataclass(frozen=True, slots=True)
class FileMutation:
    rel_path: str
    old_hash: str | None
    new_data: bytes

    @property
    def new_hash(self) -> str | None:
        return content_hash(self.new_data)

    def encode(self) -> dict:
        return {"path": self.rel_path, "old_hash": self.old_hash, "new_hash": self.new_hash}


def _flush_dir(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def trash_path(root: Path, entry_id: str) -> Path:
    return checked_file(root.parent / ".data", f"trash/{UUID(entry_id).hex}.md")


def _install(source: Path, path: Path) -> None:
    """Claim a vacant name. A concurrent editor always keeps its own file."""
    if os.name == "nt":
        source.rename(path)
    else:
        os.link(source, path)
        source.unlink()
    _flush_dir(path.parent)


@contextmanager
def _stage(root, change, temporary):
    path = checked_file(root, change.rel_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    checked_file(root, change.rel_path)
    stream = os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
    try:
        with stream:
            stream.write(change.new_data)
            stream.flush()
            os.fsync(stream.fileno())
        yield temporary
    finally:
        # Cleanup must not turn an already published write into a failure.
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


def _scratch(root: Path, change: FileMutation, tx_id: str, index: int) -> Path:
    # Recompute both names on restart. They never participate in Markdown scans.
    path = root / change.rel_path
    return path.with_name(f".echomemo-{UUID(tx_id).hex}-{index}.tmp")


def _resume_file(root: Path, change: FileMutation, temporary: Path) -> None:
    """Undo just the staging steps before comparing the journal with disk."""
    path = _location(root, change.rel_path)
    saved = temporary.with_suffix(".bak")
    temporary.unlink(missing_ok=True)
    if path.is_file() and path.stat().st_nlink == 2:
        # Earlier releases used random temporary names. Only remove the second
        # name of our exact pending creation, never a user's arbitrary link.
        if change.old_hash is None and content_hash(path.read_bytes()) == change.new_hash:
            for other in path.parent.glob(".echomemo-*.tmp"):
                if not other.is_symlink() and other.samefile(path):
                    other.unlink()
                    break
        elif saved.exists() and saved.samefile(path):
            saved.unlink()  # Interrupted POSIX restoration of the displaced file.
    if saved.exists():
        if not path.exists():
            _install(saved, path)
        elif content_hash(saved.read_bytes()) == change.old_hash:
            # The history already holds these exact bytes.
            saved.unlink()


def _apply(root: Path, change: FileMutation, temporary: Path) -> bool:
    path = checked_file(root, change.rel_path)
    if change.old_hash is None:
        _install(temporary, path)
        return True

    # Inspect the actual file we took out of the way. A check immediately
    # before replace() cannot protect an editor saving in between.
    saved = temporary.with_suffix(".bak")
    path.rename(saved)
    try:
        if content_hash(saved.read_bytes()) != change.old_hash:
            return False
        _install(temporary, path)
    finally:
        if not path.exists():
            _install(saved, path)
    # An editor with a handle to the original can finish an in-place save
    # during publication. Leave that version beside the note for review.
    if content_hash(saved.read_bytes()) != change.old_hash:
        return False
    saved.unlink()
    return True


def _move_to_trash(root, change, entry_id):
    # A same-volume rename preserves the actual file even if an editor races us.
    source = checked_file(root, change.rel_path)
    saved = trash_path(root, entry_id)
    saved.parent.mkdir(parents=True, exist_ok=True)
    if not saved.exists():
        if content_hash(read_bytes(root, change.rel_path)) != change.old_hash:
            return False
        try:
            source.rename(saved)
        except PermissionError:
            # A Windows editor can hold the file open. Leave the library usable.
            return False
        _flush_dir(source.parent)
        _flush_dir(saved.parent)
    actual = saved.read_bytes()
    if content_hash(actual) == change.old_hash:
        return True
    # An editor saved between validation and rename. Put its bytes back only
    # if the original location is free. Keep the moved copy for inspection.
    restore = FileMutation(change.rel_path, None, actual)
    with _stage(root, restore, _scratch(root, restore, entry_id, 0)) as temp:
        _install(temp, source)
    return False


Publish = Callable[[sqlite3.Connection, tuple[str, ...]], None]
Hints = Callable[[sqlite3.Connection, dict], list[dict]]
Checkpoint = Callable[[str, str, str | None], None]


class RecoveryStore:
    """Persist prepared mutations before modifying any Markdown file."""

    def __init__(self, database: Path, memory_root: Path, *, role: str, publish: Publish,
                 hints: Hints | None = None, checkpoint: Checkpoint | None = None):
        self.root = Path(memory_root).resolve()
        # Indexer owns first initialization. A recovery reader must never
        # replace missing state with a second, empty journal.
        self.database = Path(database)
        if not has_local_database(self.root, self.database):
            raise LibraryStateError(f"Missing initialized database: {self.database}")
        self.publish = publish
        self.hints = hints
        self.checkpoint = checkpoint
        with self.lock(), closing(self.connect()) as db:
            verify_database_identity(db, self.root, self.database, role)
            verify_recovery_schema(db)

    def lock(self):
        return library_lock(self.root)

    def connect(self) -> sqlite3.Connection:
        return connect_database(self.database, existing=True)

    def marker(self, phase: str, tx_id: str, path: str | None = None) -> None:
        if self.checkpoint:
            self.checkpoint(phase, tx_id, path)

    def receipt(self, request_id: str) -> tuple[str, dict] | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT request_hash, response_json FROM write_receipts WHERE request_id=?",
                             (request_id,)).fetchone()
        return (row[0], json.loads(row[1])) if row else None

    def failed_request(self, request_id: str) -> dict | None:
        """A finalized conflict still reserves its request key."""
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT tx_id, manifest FROM mutation_log WHERE state='conflict' "
                "AND json_extract(CAST(manifest AS TEXT), '$.request_id')=? ORDER BY rowid LIMIT 1",
                (request_id,),
            ).fetchone()
        if not row:
            return None
        tx_id, raw = row
        manifest = json.loads(raw)
        return {"tx_id": tx_id, "conflicts": manifest["conflicts"], "applied": manifest["applied"],
                "backups": manifest.get("backups", {})}

    def status(self, tx_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT state, manifest FROM mutation_log WHERE tx_id=?", (tx_id,)).fetchone()
        if not row:
            return None
        manifest = json.loads(row[1])
        result = {"tx_id": tx_id, "state": row[0], "paths": [item["path"] for item in manifest["files"]],
                  "conflicts": manifest.get("conflicts", {}), "applied": manifest.get("applied", []),
                  "backups": manifest.get("backups", {}),
                  "response": manifest.get("response") if row[0] == "committed" else None}
        if row[0] == "prepared":
            try:
                changes, actions = self._pending_changes(tx_id, manifest)
                result.update(self._inspect(tx_id, changes, actions))
            except (ValueError, OSError) as error:
                # Still identify the transaction if history cannot be verified.
                result["error"] = str(error)
        return result

    def prepare_locked(self, changes: tuple[FileMutation | TrashMove, ...], response: dict, *,
                       request_id: str | None = None, request_hash: str | None = None,
                       hint_query: dict | None = None,
                       history=None, bin_actions=None) -> tuple[str, dict]:
        tx_id = uuid4().hex
        response = {**response, "tx_id": tx_id}
        manifest = {"files": [change.encode() for change in changes], "response": response,
                    "request_id": request_id, "request_hash": request_hash, "hint_query": hint_query}
        actions = bin_actions or {}
        # Writing the actual staged bytes is also the preflight. No extra probe,
        # no prepared transaction if a folder or file cannot be created.
        with ExitStack() as staging:
            try:
                for index, change in enumerate(changes):
                    if isinstance(change, FileMutation):
                        temp = _scratch(self.root, change, tx_id, index)
                        staging.enter_context(_stage(self.root, change, temp))
                self._record(tx_id, manifest, changes, actions, history)
            except (OSError, sqlite3.OperationalError) as error:
                raise WriteError("write_failed", "无法准备写入，请检查文件占用、目录权限和磁盘空间。") from error
            self.marker("prepared", tx_id)
            return tx_id, self._finish(tx_id, manifest, prepared=(changes, actions))

    def _record(self, tx_id, manifest, changes, actions, history):
        with closing(self.connect()) as db:
            # Originals and the pending journal must survive or fail together.
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO change_history(tx_id,info) VALUES (?,?)",
                       (tx_id, json.dumps(history or {}, ensure_ascii=False)))
            for change in changes:
                path = change.rel_path
                old = read_bytes(self.root, path)
                if content_hash(old) != change.old_hash:
                    raise WriteError("conflict", f"{path} 已变化，请重读。", current_hash=content_hash(old))
                new = change.new_data if isinstance(change, FileMutation) else None
                for raw in (old, new):
                    if raw is None:
                        continue
                    key = content_hash(raw)
                    inserted = db.execute("INSERT OR IGNORE INTO originals VALUES (?,?)", (key, raw))
                    if not inserted.rowcount and db.execute(
                            "SELECT raw FROM originals WHERE hash=?", (key,)).fetchone()[0] != raw:
                        raise WriteError("conflict", "历史原件校验失败，未写入。")
                action = actions.get(path)
                db.execute("INSERT INTO change_files VALUES (?,?,?,?,?)",
                           (tx_id, path, change.old_hash, content_hash(new),
                            json.dumps(action, ensure_ascii=False) if action else None))
            db.execute("INSERT INTO mutation_log VALUES (?, 'prepared', ?)", (tx_id, self._encode(manifest)))
            db.commit()

    def recover_locked(self, db: sqlite3.Connection | None = None) -> None:
        with (closing(self.connect()) if db is None else nullcontext(db)) as reader:
            pending = reader.execute(
                "SELECT tx_id, manifest FROM mutation_log WHERE state='prepared' ORDER BY rowid"
            ).fetchall()
        for tx_id, manifest in pending:
            self._finish(tx_id, json.loads(manifest))

    @contextmanager
    def read_snapshot(self, *, keep_lock: bool = False, before_read: Callable[[sqlite3.Connection], None] | None = None):
        with closing(self.connect()) as db:
            with self.lock():
                self.recover_locked(db)
                if before_read is not None:
                    before_read(db)
                db.execute("BEGIN")
                db.execute("SELECT count(*) FROM sqlite_master").fetchone()
                if keep_lock:
                    yield db
                    return
            yield db

    @staticmethod
    def _encode(value: dict) -> bytes:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _observe(self, change: FileMutation | TrashMove) -> tuple[str | None, bool]:
        try:
            return content_hash(read_bytes(self.root, change.rel_path)), True
        except (OSError, UnsafePath):
            return None, False

    def _pending_changes(self, tx_id, manifest):
        actions = {}
        changes = []
        with closing(self.connect()) as db:
            records = {path: (before, after, json.loads(action) if action else None)
                       for path, before, after, action in db.execute(
                           "SELECT path,before_hash,after_hash,bin_action FROM change_files "
                           "JOIN change_history USING(tx_id) WHERE tx_id=?", (tx_id,))}
            for row in manifest["files"]:
                path = row["path"]
                before, after = row["old_hash"], row.get("new_hash")
                record = records.pop(path, None)
                if not record or record[:2] != (before, after):
                    raise ValueError("Missing or inconsistent change history")
                action = record[2]
                if action:
                    actions[path] = action
                raw = None
                for key in (before, after):
                    if key is None:
                        continue
                    blob = db.execute("SELECT raw FROM originals WHERE hash=?", (key,)).fetchone()
                    if not blob or content_hash(blob[0]) != key:
                        raise ValueError("Missing or damaged history original")
                    raw = blob[0]
                if action and action.get("action") == "trash":
                    if before is None or after is not None:
                        raise ValueError("Invalid pending move")
                    changes.append(TrashMove(path, before))
                elif after is not None:
                    changes.append(FileMutation(path, before, raw))
                else:
                    raise ValueError("Missing pending write")
            if records or not changes:
                raise ValueError("Incomplete pending write")
        return changes, actions

    def _inspect(self, tx_id, changes, actions):
        """Classify by disk evidence, including partially completed batches."""
        def matches_saved(saved, expected):
            try:
                return content_hash(saved.read_bytes()) == expected
            except OSError:
                return False  # Keep inaccessible originals and report the conflict.

        applied, pending, conflicts, backups = [], [], {}, {}
        for index, change in enumerate(changes):
            path = change.rel_path
            if change.old_hash is None and not fits_filename_limits(path):
                conflicts[path] = None
                continue
            actual, safe = self._observe(change)
            if isinstance(change, TrashMove):
                saved = trash_path(self.root, actions[path]["entry_id"])
                if saved.exists() and matches_saved(saved, change.old_hash):
                    applied.append(path)
                    if not safe or actual is not None:
                        conflicts[path] = actual
                    continue
            else:
                saved = _scratch(self.root, change, tx_id, index).with_suffix(".bak")
                if saved.exists():
                    backups[path] = saved.relative_to(self.root).as_posix()
                    if safe and actual is None and matches_saved(saved, change.old_hash):
                        pending.append(path)
                        continue
                if safe and actual == change.new_hash:
                    applied.append(path)
                    continue
            if not safe or actual != change.old_hash:
                conflicts[path] = actual
            else:
                pending.append(path)
        return dict(applied=applied, pending=pending, conflicts=conflicts, backups=backups)

    def maintenance(self, abort=None):
        """Inspect without replay, or stop one operation without undoing any published files."""
        with self.lock():
            with closing(self.connect()) as db:
                rows = dict(db.execute("SELECT tx_id, manifest FROM mutation_log WHERE state='prepared'"))
            if abort is None:
                return {"transactions": [self.status(key) for key in rows]}
            if abort not in rows:
                raise WriteError("conflict", "本库没有这笔待恢复写入，请重新查看。")
            self._finish(abort, json.loads(rows[abort]), abort=True)
            return self.status(abort)

    def _write_files(self, tx_id, changes, actions, *, recovering, abort):
        applied, conflicts, backups = [], {}, {}
        paths = tuple(c.rel_path for c in changes)
        if recovering:
            # An older version could journal a creation the filesystem cannot
            # represent. That path has never existed and cannot be indexed.
            invalid = {c.rel_path for c in changes if c.old_hash is None and not fits_filename_limits(c.rel_path)}
            paths = tuple(p for p in paths if p not in invalid)
            for index, change in enumerate(changes):
                if isinstance(change, FileMutation) and change.rel_path not in invalid:
                    try:
                        _resume_file(self.root, change, _scratch(self.root, change, tx_id, index))
                    except (OSError, UnsafePath):
                        conflicts[change.rel_path] = self._observe(change)[0]
            seen = self._inspect(tx_id, changes, actions)
            applied, backups = seen["applied"], seen["backups"]
            conflicts.update(seen["conflicts"])
            for path in backups:
                conflicts.setdefault(path, None)
            if abort:
                pending = set(seen["pending"])
                conflicts.update({c.rel_path: c.old_hash for c in changes if c.rel_path in pending})
            if conflicts or abort:
                return paths, applied, conflicts, backups

        completed = set(applied)
        for index, change in enumerate(changes):
            path = change.rel_path
            if path in completed:
                continue
            try:
                if isinstance(change, TrashMove):
                    ok = _move_to_trash(self.root, change, actions[path]["entry_id"])
                else:
                    temp = _scratch(self.root, change, tx_id, index)
                    with (_stage(self.root, change, temp) if recovering else nullcontext()):
                        ok = _apply(self.root, change, temp)
            except (OSError, UnsafePath):
                # A failed file operation can be settled. A database failure
                # during publication must still leave a retryable transaction.
                ok = False
            if not ok:
                seen = self._inspect(tx_id, changes, actions)
                backups = seen["backups"]
                if path in seen["applied"]:
                    applied.append(path)
                conflicts[path] = self._observe(change)[0]
                break
            applied.append(path)
            self.marker("file_replaced", tx_id, path)
        return paths, applied, conflicts, backups

    def _finish(self, tx_id: str, manifest: dict, *, prepared=None, abort=False) -> dict:
        try:
            changes, actions = prepared or self._pending_changes(tx_id, manifest)
            paths, applied, conflicts, backups = self._write_files(
                tx_id, changes, actions, recovering=prepared is None, abort=abort)

            def moving(path):
                return actions.get(path, {}).get("action") == "trash"

            with closing(self.connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                self.publish(db, paths)
                history = db.execute("SELECT info FROM change_history WHERE tx_id=?", (tx_id,)).fetchone()
                if not history:
                    raise ValueError("Missing change history")
                info = json.loads(history[0])
                indexed = {path: (node, title, version) for path, node, title, version in db.execute(
                    "SELECT rel_path,node_id,title,content_hash FROM nodes WHERE rel_path IN (SELECT value FROM json_each(?))",
                    (json.dumps(paths),))}
                labels = {path: [node, title] for path, (node, title, _) in indexed.items()}
                for path, entry in actions.items():
                    if moving(path):
                        labels[path] = [entry["id"], entry["title"]]
                info["documents"] = list(labels.values())
                db.execute("UPDATE change_history SET info=? WHERE tx_id=?",
                           (json.dumps(info, ensure_ascii=False), tx_id))
                response = manifest["response"]
                # Editors do not take our lock. Confirm each published version in
                # the same snapshot that will supply reads, even on undo or replay.
                duplicates = {key for key, in db.execute("SELECT detail FROM index_issues WHERE code='duplicate_id'")}
                written = set(applied)
                for change in changes:
                    path = change.rel_path
                    if path not in written or path in conflicts:
                        continue
                    if moving(path):
                        actual, safe = self._observe(change)
                        if not safe or actual is not None or path in indexed:
                            conflicts[path] = actual
                    else:
                        node, _, version = indexed.get(path, (None, None, None))
                        if (version != change.new_hash or node in duplicates
                                or (path == response.get("rel_path") and node != response["id"])):
                            conflicts[path] = version
                manifest = {**manifest, "applied": applied, "conflicts": conflicts, "backups": backups}
                state = "conflict" if conflicts or abort else "committed"
                # A later conflict must not hide a move already made.
                for path in applied:
                    if not (entry := actions.get(path)):
                        continue
                    if moving(path):
                        db.execute("INSERT INTO trash_entries VALUES (?,?,?,NULL)",
                                   (entry["entry_id"], entry["id"], json.dumps(entry, ensure_ascii=False)))
                    elif path not in conflicts:
                        db.execute("UPDATE trash_entries SET restored_by=? WHERE entry_id=?", (tx_id, entry["entry_id"]))
                if state == "committed":
                    if self.hints and manifest["hint_query"]:
                        try:
                            response["similar_hints"] = self.hints(db, manifest["hint_query"])[:3]
                        except Exception:
                            response["similar_hints"] = []
                    if manifest["request_id"]:
                        db.execute("INSERT INTO write_receipts VALUES (?,?,?)", (
                            manifest["request_id"], manifest["request_hash"], self._encode(response).decode("utf-8")))
                db.execute("UPDATE mutation_log SET state=?, manifest=? WHERE tx_id=?",
                           (state, self._encode(manifest), tx_id))
                db.commit()
        except (OSError, sqlite3.Error, ValueError, RuntimeError, KeyError, TypeError) as error:
            raise RecoveryPending(tx_id) from error
        self.marker("published", tx_id)
        return {"state": state, "response": response, "conflicts": conflicts, "applied": applied, "backups": backups}
