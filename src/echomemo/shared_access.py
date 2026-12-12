"""Read shared results from the source index and refresh external edits on demand."""

from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
import json
import sqlite3

from .indexer import Indexer
from .shared_projection import SharedProjection, restrict
from .config import Config, profile_config_path
from .errors import WriteError
from .modules import load_modules
from .recovery import changed_memory_paths, library_lock, readonly_library_database
from .share_scope import Member, Role, Scope, pairing_key, resolve_role
from .share_store import Grant, ShareStore


_ACCESS_FAILURES = (OSError, ValueError, RuntimeError, sqlite3.Error, TypeError, OverflowError)


def unavailable() -> WriteError:
    return WriteError("shared_unavailable", "Shared reference unavailable. Search again before reading.")


@contextmanager
def _safe_access():
    try:
        yield
    except WriteError as error:
        if error.code in {"section_not_found", "ambiguous_section", "shared_unavailable"}:
            raise
        raise unavailable() from None
    except _ACCESS_FAILURES:
        # Management errors can contain paths, node IDs and private suspension reasons.
        raise unavailable() from None


@dataclass(frozen=True, slots=True)
class SharedSnapshot:
    config: Config
    view: SharedProjection
    ids: frozenset[str]
    partial: bool


class SharedAccess:
    """Use only direct grants to the selected production library."""

    def __init__(self, config: Config, *, state_dir: Path | None = None, library_id: str | None = None, live_index=None):
        self._config = config
        home = config.path.parent.parent.parent
        self._home = home if (config.environment == "profiles" and config.path.is_absolute()
                              and config.path == profile_config_path(home, "profiles", config.profile)) else None
        self._state_dir = state_dir
        self._library_id = library_id
        self._bound_key = pairing_key(config, library_id) if library_id else None
        self.live_index = live_index

    def _recipient(self) -> Role:
        recipient = resolve_role(self._home, self._config.profile)
        config = recipient.config
        if (config.path != self._config.path or config.data_dir != self._config.data_dir
                or config.memory.memory_dir != self._config.memory.memory_dir
                or (self._library_id is not None and
                    (recipient.library_id != self._library_id or recipient.key != self._bound_key))):
            raise unavailable()
        return recipient

    def incoming(self) -> tuple[Role | None, tuple[Grant, ...]]:
        if self._home is None:
            return None, ()
        with _safe_access():
            _, grants = ShareStore(self._home, state_dir=self._state_dir).read(initialize=False)
            named = [g for g in grants if g.addresses(self._config.profile)]
            if not named:
                return None, ()
            recipient = self._recipient()
            return recipient, tuple(g for g in named if g.recipient_key in ("*", recipient.key))

    def sources(self, selection=None):
        with _safe_access():
            _, grants = selection or self.incoming()
            sources = defaultdict(set)
            for grant in grants:
                sources[grant.owner].add(grant.owner_key)
            result = {}
            for name, keys in sorted(sources.items()):
                # A reconfirmed scope may coexist with a suspended old pairing.
                # Keep one reference so the affected source can report unavailable.
                key = min(keys)
                if len(keys) > 1:
                    try:
                        root = profile_config_path(self._home, "profiles", name).parent / "Memory"
                        with library_lock(root, existing=True):
                            candidate = resolve_role(self._home, name).key
                        if candidate in keys:
                            key = candidate
                    except _ACCESS_FAILURES:
                        pass
                result[name] = key
            return result

    @contextmanager
    def snapshot(self, owner_id: str, selection=None):
        with _safe_access(), ExitStack() as snapshot:
            recipient, incoming = selection or self.incoming()
            names = {grant.owner for grant in incoming if grant.owner_key == owner_id}
            if recipient is None or len(names) != 1:
                raise unavailable()
            name = names.pop()
            root = profile_config_path(self._home, "profiles", name).parent / "Memory"
            # Only the source lock is held. Resolving the recipient is read-only.
            with library_lock(root, existing=True):
                # Routing can start before a revocation. Authorize the source snapshot under
                # its lock so old grants never apply to a write published after revocation.
                current_recipient, current = self.incoming()
                grants = tuple(grant for grant in current if grant.owner == name)
                if (current_recipient is None or current_recipient.key != recipient.key
                        or not any(grant.owner_key == owner_id for grant in grants)):
                    raise unavailable()
                owner = resolve_role(self._home, name)
                if owner.key != owner_id or owner.library_id == current_recipient.library_id:
                    raise unavailable()
                index = self.live_index(owner.library_id) if self.live_index else None
                if index is None or index.config.path != owner.config.path:
                    index = Indexer(owner.config, load_modules(owner.config), existing=True)
                    _refresh(index)
                db = snapshot.enter_context(readonly_library_database(index.database))
                db.execute("BEGIN")
                if (db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone()
                        or db.execute("SELECT 1 FROM index_issues WHERE code='duplicate_id' LIMIT 1").fetchone()):
                    raise unavailable()
                nodes = indexed_members(db, grants)
                scope = Scope(owner, current_recipient, nodes, grants)
                if not scope.active:
                    raise unavailable()
                ids = frozenset(scope.reasons)
                restrict(db, ids)
            # A SELECT under the source lock pins the WAL snapshot. The projection uses
            # only that connection, so a later revoke or write cannot change this query.
            yield SharedSnapshot(owner.config, SharedProjection(index, db), ids, bool(scope.suspended))


def indexed_members(db, grants):
    """Only named targets and direct mounts are relevant unless a whole library is shared."""
    if any(g.scope == "library" for g in grants):
        rows = db.execute("SELECT node_id, layer FROM nodes")
    else:
        rows = db.execute("SELECT node_id, layer FROM nodes WHERE node_id IN (SELECT value FROM json_each(?))",
                          (json.dumps([g.node_id for g in grants]),))
    layers = dict(rows)
    topics = defaultdict(list)
    drawers = [g.node_id for g in grants if g.scope == "topic"]
    drawers.extend(t for g in grants for t in g.except_topics)
    if drawers:
        for child, parent in db.execute(
            "SELECT child_id, topic_id FROM node_topics WHERE topic_id IN (SELECT value FROM json_each(?))",
            (json.dumps(drawers),),
        ):
            layers[child] = "L_detail"
            topics[child].append(parent)
    folders = {}
    if any(g.except_folders for g in grants):
        folders = dict(db.execute("SELECT node_id, folder FROM nodes WHERE node_id IN (SELECT value FROM json_each(?))",
                                  (json.dumps(list(layers)),)))
    return {i: Member(i, layer, tuple(topics[i]), folder=folders.get(i, "")) for i, layer in layers.items()}


def _refresh(index: Indexer) -> None:
    """Also notice external edits when the owner has no running watcher."""
    with readonly_library_database(index.database) as db:
        if db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone():
            raise unavailable()
        # When a duplicate disappears the discarded copy has no nodes row.
        duplicates = db.execute("SELECT 1 FROM index_issues WHERE code='duplicate_id' LIMIT 1").fetchone()
        current = index.parser_is_current(db) and not duplicates
        changed = list(changed_memory_paths(index.root, db, check_links=False)) if current else None
    if changed or not current:
        index.reconcile(changed)


def has_incoming(config: Config, *, state_dir: Path | None = None) -> bool:
    """Check whether offline recall should report that sharing is unavailable."""
    with _safe_access():
        return bool(SharedAccess(config, state_dir=state_dir).incoming()[1])
