"""Local sharing state, kept outside the runtime home and role backups."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import UUID, uuid4

from .errors import WriteError


_LEDGER_FILE = "ledger.sqlite3"


@dataclass(frozen=True)
class Grant:
    id: str
    owner: str
    owner_key: str
    recipient: str
    recipient_key: str
    scope: str
    node_id: str
    except_roles: list[str] = field(default_factory=list)
    except_nodes: list[str] = field(default_factory=list)
    except_topics: list[str] = field(default_factory=list)
    except_folders: list[str] = field(default_factory=list)
    except_layers: list[str] = field(default_factory=list)
    operation: str = ""

    @property
    def record(self):
        return self.operation or self.id

    def addresses(self, name: str) -> bool:
        return (name.casefold() != self.owner.casefold()
                and (self.recipient == name or self.recipient == "*")
                and name.casefold() not in {r.casefold() for r in self.except_roles})

    def target(self):
        return self.operation, self.owner.casefold(), self.recipient.casefold(), self.scope, self.node_id

    def description(self):
        return {k: v for k, v in asdict(self).items() if k not in {"owner_key", "recipient_key"}}


def _default_state_dir() -> Path:
    if os.name == "nt":
        variable, fallback = "LOCALAPPDATA", Path.home() / "AppData" / "Local"
    else:
        variable, fallback = "XDG_STATE_HOME", Path.home() / ".local" / "state"
    base = Path(os.environ.get(variable, ""))
    return (base if base.is_absolute() else fallback) / "echomemo" / "sharing"


def _publish_exclusively(temporary: Path, target: Path) -> None:
    if os.name == "nt":
        temporary.rename(target)
    else:
        os.link(temporary, target)


def _valid_grant(grant: Grant) -> bool:
    if not isinstance(grant, Grant) or not all(isinstance(v, str) for v in
            (grant.id, grant.owner, grant.owner_key, grant.recipient, grant.recipient_key, grant.scope, grant.node_id, grant.operation)):
        return False
    for values in (grant.except_roles, grant.except_nodes, grant.except_topics, grant.except_folders, grant.except_layers):
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            return False
    if ((grant.recipient == "*") != (grant.recipient_key == "*")
            or (grant.except_roles and grant.recipient != "*")
            or set(grant.except_layers) - {"L_topic", "L_detail"}):
        return False
    if not all(value.strip() for value in (grant.id, grant.owner, grant.owner_key,
                                           grant.recipient, grant.recipient_key)):
        return False
    if grant.owner.casefold() == grant.recipient.casefold():
        return False
    if grant.scope == "library":
        return grant.node_id == ""
    return grant.scope in {"topic", "detail"} and bool(grant.node_id.strip())


class ShareStore:
    """Store a snapshot of grants and its compare-and-set version for one home."""

    def __init__(self, home: Path, *, state_dir: Path | None = None):
        try:
            home = Path(home).expanduser().resolve()
            state = Path(state_dir) if state_dir is not None else _default_state_dir()
            state = state.expanduser().resolve()
        except (OSError, ValueError, RuntimeError) as error:
            raise WriteError("invalid_path", "Cannot resolve the sharing state directory") from error
        if state.is_relative_to(home):
            raise WriteError("invalid_path", "Sharing state must be outside the EchoMemo home")
        self._home_key = sha256(os.fsencode(os.path.normcase(home))).hexdigest()
        self._directory = state / self._home_key

    @contextmanager
    def _connect(self, directory: Path, *, write: bool, create: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if create else "rw" if write else "ro"
        ledger = (directory / _LEDGER_FILE).as_uri() + f"?mode={mode}"
        with closing(sqlite3.connect(ledger, uri=True, isolation_level=None)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _initialize(self) -> None:
        parent = self._directory.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.resolve() != parent:
            raise ValueError("Sharing state directory changed")
        with TemporaryDirectory(dir=parent, prefix=".sharing-") as temporary:
            staged = Path(temporary)
            with self._connect(staged, write=True, create=True) as db:
                db.execute("PRAGMA main.user_version = 1")
                db.execute("""CREATE TABLE main.ledger (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1),
                    home TEXT NOT NULL,
                    epoch TEXT NOT NULL,
                    revision INTEGER NOT NULL CHECK (revision >= 0),
                    grants TEXT NOT NULL
                )""")
                identity = self._home_key, uuid4().hex
                db.execute("INSERT INTO main.ledger VALUES (1, ?, ?, 0, '[]')", identity)
            try:
                staged.rename(self._directory)
            except OSError as error:
                # Windows can report access denied when the destination already exists.
                if error.errno not in {errno.EEXIST, errno.ENOTEMPTY, errno.EACCES}:
                    raise
                try:
                    version, _ = self.read(initialize=False)
                except WriteError:
                    raise error from None
                if not version:
                    raise error

    @contextmanager
    def _transaction(self, *, write: bool = False, initialize: bool = True) -> Iterator:
        try:
            directory = self._directory
            try:
                info = directory.lstat()
            except FileNotFoundError:
                if not initialize:
                    yield None
                    return
                self._initialize()
                info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or directory.resolve() != directory:
                raise ValueError("Expected a dedicated sharing state directory")
            if not stat.S_ISREG((directory / _LEDGER_FILE).lstat().st_mode):
                raise ValueError("Sharing state must use a regular file")
            with self._connect(directory, write=write) as db:
                yield db
        except WriteError:
            raise
        except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError, RuntimeError) as error:
            raise WriteError("share_store_unavailable", f"Cannot verify sharing state in {self._directory}. "
                             "If the state is damaged, stop all EchoMemo processes serving this home and move "
                             "the entire directory aside before restarting with an empty ledger.",
                             state_dir=str(self._directory)) from error

    def _snapshot(self, db: sqlite3.Connection) -> tuple[str, int, list[Grant]]:
        if db.execute("PRAGMA main.user_version").fetchone() != (1,):
            raise ValueError("Unknown sharing ledger format")
        rows = db.execute("SELECT slot, home, epoch, revision, grants FROM main.ledger LIMIT 2").fetchall()
        if len(rows) != 1:
            raise ValueError("Expected exactly one sharing ledger snapshot")
        slot, home, epoch, revision, payload = rows[0]
        if (slot != 1 or home != self._home_key or not isinstance(epoch, str) or UUID(epoch).hex != epoch
                or type(revision) is not int or revision < 0 or not isinstance(payload, str)):
            raise ValueError("Invalid sharing ledger snapshot")
        entries = json.loads(payload)
        if not isinstance(entries, list):
            raise ValueError("Invalid sharing ledger grants")
        if any(not isinstance(entry, dict) for entry in entries):
            raise ValueError("Invalid sharing grant")
        grants = [Grant(**entry) for entry in entries]
        if (any(not _valid_grant(grant) for grant in grants)
                or len({grant.id for grant in grants}) != len(grants)
                or len({grant.target() for grant in grants}) != len(grants)):
            raise ValueError("Invalid or duplicate sharing grant")
        return epoch, revision, grants

    def read(self, *, initialize: bool = True) -> tuple[str, tuple[Grant, ...]]:
        with self._transaction(initialize=initialize) as db:
            if db is None:
                return "", ()
            epoch, revision, grants = self._snapshot(db)
            return f"{epoch}:{revision}", tuple(grants)

    @contextmanager
    def _change(self, expected: str) -> Iterator[tuple[list[Grant], str]]:
        with self._transaction(write=True) as db:
            epoch, revision, grants = self._snapshot(db)
            current = f"{epoch}:{revision}"
            if expected != current:
                raise WriteError("conflict", "The sharing ledger changed", current_version=current)
            yield grants, f"{epoch}:{revision + 1}"
            payload = json.dumps([asdict(grant) for grant in grants], separators=(",", ":"))
            db.execute("UPDATE main.ledger SET revision = ?, grants = ? WHERE slot = 1", (revision + 1, payload))

    def add(self, grant: Grant, expected: str) -> str:
        return self.batch([grant], set(), expected)

    def batch(self, additions: list[Grant], removals: set[str], expected: str) -> str:
        if any(not _valid_grant(g) for g in additions):
            raise WriteError("invalid_arguments", "Invalid sharing grant")
        targets = {g.target() for g in additions}
        with self._change(expected) as (grants, version):
            ids = {g.id for g in grants}
            if (not removals <= ids or len(targets) != len(additions)
                    or len(ids | {g.id for g in additions}) != len(ids) + len(additions)):
                raise WriteError("conflict", "授权已变化或重复，请重新核对。")
            grants[:] = [g for g in grants if g.id not in removals and g.target() not in targets]
            grants.extend(additions)
            return version

    def revoke(self, grant_id: str, expected: str) -> str:
        if not isinstance(grant_id, str) or not grant_id.strip():
            raise WriteError("invalid_arguments", "Expected a nonempty grant ID")
        with self._change(expected) as (grants, version):
            for position, grant in enumerate(grants):
                if grant.id == grant_id:
                    del grants[position]
                    # A CLI revoke removes one permission. Keep the changed recipient
                    # separate so editing the others cannot restore that permission.
                    if grant.operation:
                        operation = uuid4().hex
                        grants[:] = [replace(g, operation=operation)
                                     if g.operation == grant.operation and g.recipient == grant.recipient else g
                                     for g in grants]
                    return version
            raise WriteError("not_found", "The sharing grant was not found", id=grant_id)

    def forget_library(self, key: str) -> None:
        version, grants = self.read(initialize=False)
        if any(key in (g.owner_key, g.recipient_key) for g in grants):
            with self._change(version) as (current, _):
                current[:] = [g for g in current if key not in (g.owner_key, g.recipient_key)]

    def reset(self, expected: str) -> str:
        with self._change(expected) as (grants, version):
            grants.clear()
            return version

    def export(self, path: Path) -> None:
        """Write a review file. The runtime never reads exported grants."""
        version, grants = self.read()
        report = {"format": "echomemo-share-review-v1", "version": version,
                  "grants": [asdict(grant) for grant in grants]}
        temporary = None
        try:
            path = Path(path).expanduser()
            with NamedTemporaryFile(dir=path.parent, prefix=".sharing-", suffix=".tmp", delete=False) as file:
                temporary = Path(file.name)
                file.write((json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace"))
                file.flush()
                os.fsync(file.fileno())
            _publish_exclusively(temporary, path)
        except FileExistsError as error:
            raise WriteError("conflict", "The sharing export path already exists") from error
        except (OSError, ValueError, RuntimeError) as error:
            raise WriteError("invalid_path", "Cannot write the sharing export") from error
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
