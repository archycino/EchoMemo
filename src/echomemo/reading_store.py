"""Role-local experimental reading paths. No data file until explicitly configured."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import logging
import sqlite3
import time
from uuid import uuid4

from .errors import WriteError
from .reading_paths import PathTrial, hint_fields
from .recovery import existing_library_id, readonly_library_database

_LOG = logging.getLogger(__name__)
DEFAULT = dict(enabled=False, minimum=2, limit=1, revision=0)


def path(config):
    return config.data_dir / "reading-paths.sqlite"


@contextmanager
def transaction(config, library, *, create=False, enabled_only=False, session=None, clear_exposure=False):
    file = path(config)
    if file.is_symlink() or (file.exists() and file.stat().st_nlink > 1):
        raise ValueError("linked reading store")
    if not create and not file.is_file():
        yield None
        return
    with closing(sqlite3.connect(file, timeout=1)) as db, db:
        if enabled_only:
            saved = db.execute("SELECT settings FROM paths WHERE library=?", (library,)).fetchone()
            if not saved or not json.loads(saved[0])["enabled"]:
                yield None
                return
        db.execute("BEGIN IMMEDIATE")
        if create:
            db.execute("CREATE TABLE IF NOT EXISTS paths(library TEXT PRIMARY KEY, settings TEXT, state TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS exposure(library TEXT, chat TEXT, cards TEXT NOT NULL, "
                       "PRIMARY KEY(library,chat))")
        row = db.execute("SELECT settings,state FROM paths WHERE library=?", (library,)).fetchone()
        if not row and not create:
            yield None
            return
        settings, state = map(json.loads, row) if row else (DEFAULT.copy(), {})
        # Deduplicate across the lifetime of a chat. Only active sequences need
        # cross-chat invalidation when a source changes.
        chats = state.setdefault("sessions", {})
        saved_cards = {}
        if session is not None:
            row_cards = db.execute("SELECT cards FROM exposure WHERE library=? AND chat=?", (library, session)).fetchone()
            if row_cards is not None:
                saved_cards[session] = row_cards[0]
                chats.setdefault(session, {"recent": []}).update(json.loads(row_cards[0]))
        yield settings, state
        now = time.time()
        chats = state.get("sessions", {})
        if clear_exposure:
            db.execute("DELETE FROM exposure WHERE library=?", (library,))
        for key, chat in list(chats.items()):
            if "seen" in chat or "shown" in chat:
                cards = json.dumps(dict(seen=chat.pop("seen", []), shown=chat.pop("shown", [])))
                if saved_cards.get(key) != cards:
                    db.execute("INSERT OR REPLACE INTO exposure VALUES (?,?,?)", (library, key, cards))
            if not chat["recent"] or now - chat.get("last", now) > 1800:
                del chats[key]
        updated = (json.dumps(settings), json.dumps(state))
        if updated != row:
            db.execute("INSERT OR REPLACE INTO paths VALUES (?,?,?)", (library, *updated))


def settings(config, library, edit=None):
    try:
        clear = edit is not None and edit.clear
        with transaction(config, library, create=edit is not None, clear_exposure=clear) as data:
            options, state = data or (DEFAULT.copy(), {})
            if edit is not None:
                if edit.revision != options["revision"]:
                    raise WriteError("conflict", "线索学习设置已变化，请重新打开此页。")
                if clear:
                    state.clear()
                    options.update(enabled=False)
                else:
                    options.update(enabled=edit.enabled, minimum=edit.minimum, limit=edit.limit)
                options["revision"] += 1
                state.pop("pending", None)
                for chat in state.get("sessions", {}).values():
                    chat["recent"] = []
            return dict(options, pairs=sum(map(len, state.get("edges", {}).values())))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        raise WriteError("settings_failed", "无法读取或保存本角色的线索学习设置。") from exc


def begin(config, library, meta, tool, args):
    maintenance = ((meta or {}).get("echomemoPurpose", "active") != "active"
                   or (tool == "memory_manage" and str(args.get("action", "")).startswith("dream_")))
    if not maintenance and tool not in ("memory_read", "memory_recall"):
        return None
    if not path(config).is_file():
        return None
    raw = (meta or {}).get("threadId")
    session = sha256(raw.encode()).hexdigest() if isinstance(raw, str) and raw.strip() else None
    library = library or existing_library_id(config.memory.memory_dir, config.role_key)
    with transaction(config, library, enabled_only=True, session=session) as data:
        if not data or not data[0]["enabled"]:
            return None
        _, state = data
        pending = state.setdefault("pending", {})
        if not session:
            pending.clear()
            for chat in state.get("sessions", {}).values():
                chat["recent"] = []
            return None
        if maintenance:
            state.setdefault("maintenance", {})[session] = True
            pending.pop(session, None)
            if session in state.get("sessions", {}):
                state["sessions"][session]["recent"] = []
        if session in state.get("maintenance", {}):
            return None
        now = time.time()
        for chat, requests in list(pending.items()):
            for key, (started, _) in list(requests.items()):
                if now - started > 1800:
                    del requests[key]
            if not requests:
                del pending[chat]
        group = pending.setdefault(session, {})
        token = uuid4().hex
        # Overlapping calls have no trustworthy reading order. Ignore the whole group.
        for entry in group.values():
            entry[1] = False
        group[token] = [now, not group]
        return library, session, token


def forget(state, stale):
    """Drop both directions and break any unfinished sequence touching these notes."""
    for key in stale:
        state["hashes"].pop(key, None)
    for field in ("edges", "first"):
        graph = state.get(field, {})
        for key in stale:
            graph.pop(key, None)
        for links in graph.values():
            for key in stale & links.keys():
                del links[key]
    for chat in state.get("sessions", {}).values():
        if any(stale.intersection(batch) for batch in chat["recent"]):
            chat["recent"] = []


def matches_file(config, node):
    # The watcher may not have caught up with a local edit or deletion yet.
    _, expected, rel = node
    root = config.memory.memory_dir.resolve()
    file = root / rel
    try:
        return (file.is_relative_to(root) and file.resolve(strict=True) == file
                and file.is_file() and file.stat().st_nlink == 1
                and sha256(file.read_bytes()).hexdigest() == expected)
    except (OSError, RuntimeError):
        return False


def current(config, state, doc):
    """Invalidate both directions when a learned document changes or disappears."""
    hashes = state.setdefault("hashes", {})
    keys = json.dumps([*hashes, doc["id"]])
    with readonly_library_database(config.data_dir / "index.sqlite") as db:
        nodes = {key: (title, digest, rel) for key, title, digest, rel in db.execute(
            "SELECT node_id,title,content_hash,rel_path FROM nodes WHERE status='active' "
            "AND node_id IN (SELECT value FROM json_each(?))", (keys,))}
    stale = {k for k, digest in hashes.items() if k not in nodes or nodes[k][1] != digest}
    key = doc["id"]
    if key in nodes and not matches_file(config, nodes[key]):
        stale.add(key)
        del nodes[key]
    if stale:
        forget(state, stale)
    if key not in nodes or nodes[key][1] != doc["content_hash"]:
        return {}, {}
    hashes[key] = doc["content_hash"]
    return {k: row[0] for k, row in nodes.items()}, nodes


def finish(config, ticket, tool, args, result):
    if not ticket:
        return result
    library, session, token = ticket
    if existing_library_id(config.memory.memory_dir, config.role_key) != library:
        return result
    cards = []
    with transaction(config, library, enabled_only=True, session=session) as data:
        if not data or not data[0]["enabled"]:
            return result
        options, state = data
        pending = state.get("pending", {})
        group = pending.get(session, {})
        entry = group.pop(token, None)
        if not entry:
            return result
        if not group:
            pending.pop(session, None)
        trial = PathTrial(state, minimum=options["minimum"], limit=options["limit"])
        now = time.time()
        if not entry[1] or now - entry[0] > 1800:
            trial.complete(session, now, [], {}, origin="excluded")
        elif tool == "memory_recall":
            if isinstance(result, dict) and args.get("scope") != "shared" and not args.get("owner"):
                trial.observe(session, {k: v for k, v in result.items() if k != "shared"})
        elif (isinstance(result, dict) and result.get("id") and result.get("content_hash")
              and not args.get("owner") and args.get("section_idx") is None and args.get("section") is None):
            titles, nodes = current(config, state, result)

            def available(key):
                if matches_file(config, nodes[key]):
                    return True
                # Commit invalidation and ticket completion even when the index lags.
                forget(state, {key})
                return False

            _, cards = trial.complete(session, now, [result], titles, origin="active", available=available)
        else:
            trial.complete(session, now, [], {}, origin="excluded")
    return dict(result, **hint_fields(cards)) if cards else result


def dispatch(dispatcher, meta, tool, args):
    return dispatch_call(dispatcher.config, getattr(dispatcher, "library_id", None), dispatcher.call, meta, tool, args)


def dispatch_call(config, library, call, meta, tool, args):
    """An optional experiment must never repeat or fail the underlying tool call."""
    try:
        ticket = begin(config, library, meta, tool, args)
    except Exception:
        _LOG.warning("Skipping unavailable reading path store", exc_info=True)
        ticket = None
    result = None
    try:
        result = call(tool, args)
    finally:
        if ticket:
            try:
                result = finish(config, ticket, tool, args, result)
            except Exception:
                _LOG.warning("Skipping reading path update", exc_info=True)
    return result
