"""Publish a SQLite search snapshot derived from a local Markdown memory root."""

from collections.abc import Collection, Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3

from .config import Config, is_valid_memory_path
from .errors import IndexErrorState
from .identity import parse_signature
from .markdown import MarkdownError, MemoryDocument, normalize_note_ref, parse_markdown
from .models import activity_date, estimate_tokens
from .modules import ModuleRegistry
from .relations import RELATION_FIELDS, WRITTEN_RELATIONS
from .recovery import (
    apply_schema, changed_memory_paths, connect_database, iter_memory_paths, library_lock, resolve_memory_spelling,
    INDEX_FORMAT, shared_database, verify_index_format,
)
from .tokenizer import MemoryTokenizer, normalize_text

_TOKENIZER = MemoryTokenizer()

_RELATIONS_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS node_relations (
    src_id TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    dst_id TEXT NOT NULL,
    rel_type TEXT NOT NULL CHECK(rel_type IN {tuple(RELATION_FIELDS)!r}),
    PRIMARY KEY (src_id, dst_id, rel_type)
);
CREATE INDEX IF NOT EXISTS idx_relations_dst_type ON node_relations(dst_id, rel_type);
"""


_SECTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS node_sections (
    node_id TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    section_idx INTEGER NOT NULL,
    heading_level INTEGER NOT NULL,
    heading_title TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    PRIMARY KEY (node_id, section_idx)
);
"""
_SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_mutation_conflict ON mutation_log(state) WHERE state='conflict';
CREATE TABLE IF NOT EXISTS meta_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nodes (
    node_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL UNIQUE,
    folder TEXT NOT NULL,
    layer TEXT NOT NULL CHECK(layer IN ('L_topic', 'L_detail')),
    topic_group TEXT NOT NULL DEFAULT '',
    module_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'paused', 'completed', 'archived')),
    pinned TEXT NOT NULL DEFAULT 'false' CHECK(pinned IN ('false', 'pinned', 'core')),
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    importance INTEGER NOT NULL CHECK(importance BETWEEN 1 AND 5),
    anchor_date TEXT NOT NULL,
    raw_date TEXT NOT NULL,
    updated_date TEXT NOT NULL,
    keywords_json TEXT NOT NULL,
    headings_json TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    char_count INTEGER NOT NULL,
    est_tokens INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    file_size INTEGER NOT NULL,
    content_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nodes_layer_status ON nodes(layer, status, pinned);
CREATE INDEX IF NOT EXISTS idx_nodes_folder ON nodes(folder);
CREATE INDEX IF NOT EXISTS idx_nodes_anchor_date ON nodes(anchor_date DESC);
CREATE TABLE IF NOT EXISTS exact_terms (
    node_id TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    term TEXT NOT NULL,
    PRIMARY KEY (node_id, term)
);
CREATE INDEX IF NOT EXISTS idx_exact_term ON exact_terms(term);
CREATE TABLE IF NOT EXISTS node_topics (
    child_id TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    topic_id TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    PRIMARY KEY (child_id, topic_id)
);
CREATE INDEX IF NOT EXISTS idx_node_topics_topic ON node_topics(topic_id);
CREATE TABLE IF NOT EXISTS node_link_inputs (
    node_id TEXT PRIMARY KEY REFERENCES nodes(node_id) ON DELETE CASCADE,
    wikilinks_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vault_refs (
    node_id TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    vault_rel_path TEXT NOT NULL,
    exists_in_vault INTEGER CHECK(exists_in_vault IN (0, 1)),
    PRIMARY KEY (node_id, vault_rel_path)
);
CREATE INDEX IF NOT EXISTS idx_vault_refs_path ON vault_refs(vault_rel_path);
CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    node_id UNINDEXED, title_seg, keywords_seg, summary_snapshot_seg, body_seg,
    tokenize = 'unicode61'
);
CREATE TABLE IF NOT EXISTS index_issues (
    rel_path TEXT NOT NULL,
    code TEXT NOT NULL,
    detail TEXT NOT NULL,
    PRIMARY KEY (rel_path, code, detail)
);
CREATE TABLE IF NOT EXISTS dream_guides (
    version TEXT PRIMARY KEY, body TEXT NOT NULL, saved_at TEXT DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS dream_guide_edits (
    revision INTEGER PRIMARY KEY, version TEXT NOT NULL, use_default INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS dream_finishes (
    id INTEGER PRIMARY KEY, finished_at TEXT DEFAULT CURRENT_TIMESTAMP NOT NULL,
    guide_version TEXT NOT NULL, processed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dream_processed (node_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS missing_fields (node_id TEXT PRIMARY KEY REFERENCES nodes(node_id) ON DELETE CASCADE, fields TEXT NOT NULL);
"""
_USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (
    node_id TEXT NOT NULL,
    event_kind TEXT NOT NULL CHECK(event_kind IN ('read_open', 'recall_impression')),
    utc_hour TEXT NOT NULL,
    PRIMARY KEY (node_id, event_kind, utc_hour)
);
CREATE INDEX IF NOT EXISTS idx_usage_kind_hour ON usage_events(event_kind, utc_hour);
"""

_HOUR_FORMAT = "%Y-%m-%dT%HZ"
_TITLE_WORD = re.compile(r"[^\W_]+")
_MARKDOWN_ISSUE_CODES = {"layer_folder_mismatch", "topic_nesting_forbidden"}


class _FileIssue(IndexErrorState):
    """A single document can be retried on the next scan."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    index_revision: int
    indexed: int
    removed: int
    issues: int


@dataclass(frozen=True, slots=True)
class SearchHit:
    node_id: str
    raw_bm25: float
    query_score: float
    broad_match: bool


@dataclass(frozen=True, slots=True)
class _FileDocument:
    document: MemoryDocument
    mtime_ns: int
    size: int


@dataclass(frozen=True, slots=True)
class _IndexedFile:
    node_id: str
    mtime_ns: int
    size: int
    content_hash: str
    anchor_date: str
    updated_date: str
    title: str


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _get_meta(connection: sqlite3.Connection, key: str, default: str = "") -> str:
    row = connection.execute("SELECT value FROM meta_state WHERE key = ?", (key,)).fetchone()
    return default if row is None else row[0]


def _set_meta(connection: sqlite3.Connection, key: str, value: object) -> None:
    connection.execute(
        "INSERT INTO meta_state VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def _advance(connection: sqlite3.Connection, key: str) -> int:
    revision = int(_get_meta(connection, key, "0")) + 1
    _set_meta(connection, key, revision)
    return revision


def _usage_hours(instant: datetime) -> tuple[str, str]:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("Usage timestamps must be timezone-aware")
    utc = instant.astimezone(UTC)
    return utc.strftime(_HOUR_FORMAT), (utc - timedelta(days=90)).strftime(_HOUR_FORMAT)


def read_open_counts(connection: sqlite3.Connection, now: datetime, node_ids=None) -> dict[str, int]:
    """Read only the UTC-hour buckets that contribute to ranking and Boot."""
    hour, cutoff = _usage_hours(now)
    scope = "" if node_ids is None else " AND node_id IN (SELECT value FROM json_each(?))"
    args = (cutoff, hour) if node_ids is None else (cutoff, hour, json.dumps(list(node_ids)))
    return dict(connection.execute(
        "SELECT node_id, COUNT(*) FROM usage_events WHERE event_kind='read_open' "
        "AND utc_hour BETWEEN ? AND ?" + scope + " GROUP BY node_id", args,
    ))


def search_fields(title, keywords, summary, snapshot, headings, body):
    """Canonical content, in FTS column order, before matcher-specific encoding."""
    return (title, " ".join(keywords),
            " ".join((summary, snapshot, *(h["title"] for h in headings))), body)


class SnapshotIndex:
    """Build and query snapshots on a caller-managed SQLite connection."""

    def __init__(self, config: Config, modules: ModuleRegistry, *, vault: Path | None = None,
                 vault_prefix: Path | None = None):
        self.config = config
        self.modules = modules
        self.vault = vault
        self._vault_prefix = vault_prefix

    def _insert_node(self, connection: sqlite3.Connection, row: _FileDocument) -> None:
        doc = row.document
        headings = [
            {"section_idx": section.section_idx, "level": section.level, "title": section.title}
            for section in doc.sections
        ]
        connection.execute(
            """
            INSERT INTO nodes (
                node_id, rel_path, folder, layer, topic_group, module_type, status, pinned, title, summary, snapshot,
                importance, anchor_date, raw_date, updated_date, keywords_json, headings_json,
                body_markdown, char_count, est_tokens, mtime_ns, file_size, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (doc.id, doc.rel_path, doc.folder, doc.layer, doc.group, doc.module_type, doc.status, doc.pinned,
             doc.title, doc.summary, doc.snapshot, doc.importance, doc.anchor_date, doc.date, doc.updated,
             _json(doc.keywords), _json(headings), doc.body, len(doc.body),
             estimate_tokens(doc.body), row.mtime_ns, row.size, doc.content_hash),
        )
        connection.execute("DELETE FROM missing_fields WHERE node_id=?", (doc.id,))
        if doc.missing_fields:
            connection.execute("INSERT INTO missing_fields VALUES (?,?)", (doc.id, json.dumps(doc.missing_fields)))
        exact_terms = (doc.title, *doc.keywords)
        connection.executemany("INSERT OR IGNORE INTO exact_terms VALUES (?, ?)",
                               ((doc.id, normalize_text(t)) for t in exact_terms))
        fields = search_fields(doc.title, doc.keywords, doc.summary, doc.snapshot, headings, doc.body)
        connection.execute("INSERT INTO nodes_fts VALUES (?, ?, ?, ?, ?)",
                           (doc.id, *map(_TOKENIZER.index_text, fields)))
        if doc.layer == "L_detail":
            connection.executemany(
                "INSERT OR IGNORE INTO node_topics VALUES (?, ?, ?)",
                [(doc.id, topic, index) for index, topic in enumerate(doc.topics)],
            )
        connection.executemany(
            "INSERT OR IGNORE INTO node_relations VALUES (?, ?, ?)",
            [(doc.id, target, kind) for kind in WRITTEN_RELATIONS for target in getattr(doc, kind)],
        )
        if doc.wikilinks:
            connection.execute("INSERT INTO node_link_inputs VALUES (?, ?)", (doc.id, _json(doc.wikilinks)))
        connection.executemany(
            "INSERT OR IGNORE INTO vault_refs VALUES (?, ?, ?)",
            [(doc.id, path, self._vault_exists(path)) for path in doc.note_refs],
        )
        connection.executemany(
            "INSERT INTO node_sections VALUES (?, ?, ?, ?, ?, ?)",
            [(doc.id, section.section_idx, section.level, section.title, section.start, section.end)
             for section in doc.sections],
        )

    def _vault_exists(self, path: str) -> bool | None:
        # NULL means unchecked. Only a configured vault can report a missing note.
        if self.vault is None:
            return None
        reference = (self.vault / path).resolve()
        return reference.is_relative_to(self.vault) and reference.is_file()

    def _resolve_links(self, connection, changed):
        # A renamed target can affect references anywhere. Otherwise only new outgoing links need resolution.
        if changed is None:
            connection.execute("DELETE FROM node_relations WHERE rel_type='wikilink'")
            inputs = [(i, json.loads(raw)) for i, raw in connection.execute("SELECT * FROM node_link_inputs")]
        else:
            inputs = [(doc.id, doc.wikilinks) for doc in changed if doc.wikilinks]
        if not inputs:
            return
        resolve = self.wikilink_resolver(connection.execute("SELECT node_id, rel_path, title FROM nodes"))
        links = ((source, destination, "wikilink") for source, wiki in inputs for link in wiki
                 if (destination := resolve(link)) is not None)
        connection.executemany("INSERT OR IGNORE INTO node_relations VALUES (?, ?, ?)", links)

    def _wikilink_candidates(self, documents):
        """Exact IDs win. Keep name collisions visible to the library check."""
        targets: dict[str, set[str]] = {}
        node_ids = set()
        for node_id, relative, title in documents:
            node_ids.add(node_id)
            path = Path(relative)
            names = [node_id, title, path.stem, path.name, path.with_suffix("").as_posix(), relative]
            if self._vault_prefix is not None:
                full_path = self._vault_prefix / path
                names.extend([full_path.as_posix(), full_path.with_suffix("").as_posix()])
            for name in names:
                targets.setdefault(normalize_text(name), set()).add(node_id)

        def candidates(link):
            if link in node_ids:
                return (link,)
            return targets.get(normalize_text(link.replace("\\", "/")), ())
        return candidates

    def wikilink_resolver(self, documents):
        """Resolve against the supplied index or proposed set of ID, path and title names."""
        candidates = self._wikilink_candidates(documents)

        def resolve(link):
            matches = candidates(link)
            return next(iter(matches)) if len(matches) == 1 else None

        return resolve

    def unresolved_wikilinks(self, db):
        """Use the same names for daily checks and imports. External notes have their own check."""
        candidates = None
        for source, path, raw in db.execute("""
            SELECT node_id,rel_path,wikilinks_json FROM node_link_inputs JOIN nodes USING(node_id) ORDER BY node_id
        """):
            if candidates is None:
                candidates = self._wikilink_candidates(db.execute("SELECT node_id,rel_path,title FROM nodes"))
                external = {(node, normalize_text(ref)) for node, ref in db.execute(
                    "SELECT node_id,vault_rel_path FROM vault_refs")}
            for link in json.loads(raw):
                matches = candidates(link)
                if len(matches) == 1 or (source, normalize_text(normalize_note_ref(link))) in external:
                    continue
                yield source, path, link, "ambiguous" if matches else "missing"

    def wikilink_targets(self, connection, document):
        # Resolve names against the original index, even when reading a shared view.
        # Only return destinations present in this document's visible graph.
        visible = {link["id"]: link["title"] for link in document["wikilinks"] if link["exists"]}
        if not visible:
            return []
        row = connection.execute("SELECT wikilinks_json FROM node_link_inputs WHERE node_id=?",
                                 (document["id"],)).fetchone()
        if row is None:
            return []
        resolve = self.wikilink_resolver(connection.execute("SELECT node_id, rel_path, title FROM main.nodes"))
        return [{"reference": link, "id": target, "title": visible[target]}
                for link in json.loads(row[0]) if (target := resolve(link)) in visible]

    @staticmethod
    def matched_fields(connection, matches, ids):
        """Use the winning FTS expression, limited to visible hits on this page."""
        groups = {}
        for node in ids:
            if node in matches:
                term, hit = matches[node]
                groups.setdefault((term, hit.broad_match), []).append(node)
        fields = ("title", "keywords", "summary_snapshot_headings", "body")
        flags = ", ".join(f"instr(highlight(nodes_fts,{i},char(1),char(2)),char(1))" for i in range(1, 5))
        result = {}
        for (term, broad), selected in groups.items():
            expression = _TOKENIZER.query_expression(term, broad=broad)
            for node, *found in connection.execute(
                f"SELECT node_id, {flags} FROM nodes_fts WHERE nodes_fts MATCH ? "
                "AND node_id IN (SELECT value FROM json_each(?))", (expression, json.dumps(selected)),
            ):
                result[node] = dict(term=term, broad=broad, fields=[f for f, yes in zip(fields, found, strict=True) if yes])
        return result

    def search(
        self, query: str, *, connection: sqlite3.Connection, limit: int | None = 80,
        allowed_ids: Collection[str] | None = None,
    ) -> list[SearchHit]:
        if (limit is not None and limit <= 0) or (allowed_ids is not None and not allowed_ids):
            return []
        for broad in (False, True):
            expression = _TOKENIZER.query_expression(query, broad=broad)
            if not expression:
                return []
            # The strict search must be empty within the filter before trying the OR query.
            sql_limit = limit if allowed_ids is None and limit is not None else -1
            rows = connection.execute(
                "SELECT node_id, bm25(nodes_fts, 0.0, 10.0, 8.0, 5.0, 1.0) AS rank "
                "FROM nodes_fts WHERE nodes_fts MATCH ? AND EXISTS "
                "(SELECT 1 FROM nodes WHERE nodes.node_id=nodes_fts.node_id) ORDER BY rank, node_id LIMIT ?",
                (expression, sql_limit),
            )
            results = []
            for node_id, rank in rows:
                if allowed_ids is not None and node_id not in allowed_ids:
                    continue
                relevance = max(0.0, -rank)
                score = 100.0 * relevance / (relevance + 8.0) * (0.55 if broad else 1.0)
                results.append(SearchHit(node_id, rank, score, broad))
                if limit is not None and len(results) >= limit:
                    break
            if results:
                return results
        return []


class Indexer(SnapshotIndex):
    """Use caller-managed memory locking when coordinating files with writer/recovery."""

    def __init__(self, config: Config, modules: ModuleRegistry, *, database: Path | None = None, existing: bool = False):
        self.root = config.memory.memory_dir.resolve()
        vault = config.memory.vault_dir
        vault_prefix = self.root.relative_to(vault) if vault and self.root.is_relative_to(vault) else None
        self._parse_signature = parse_signature(config, modules)
        if existing:
            # Caller holds the library lock and has verified the initialized source.
            self.database = config.data_dir / "index.sqlite"
            super().__init__(config, modules, vault=vault, vault_prefix=vault_prefix)
            return
        with library_lock(self.root):
            self.database = shared_database(self.root, database or config.data_dir / "index.sqlite", config.role_key)
            super().__init__(config, modules, vault=vault, vault_prefix=vault_prefix)
            self.initialize_schema()

    def connect(self) -> sqlite3.Connection:
        return connect_database(self.database, existing=True)

    @contextmanager
    def snapshot(self) -> Iterator[sqlite3.Connection]:
        """Pin the current read view before releasing the external memory lock."""
        with closing(self.connect()) as connection:
            connection.execute("BEGIN")
            _get_meta(connection, "index_revision")
            yield connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    def initialize_schema(self) -> None:
        with closing(self.connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("BEGIN IMMEDIATE")
            if verify_index_format(connection) == 8:
                from .upgrade_v8 import upgrade_index

                upgrade_index(connection, INDEX_FORMAT)
            apply_schema(connection, _SCHEMA + _SECTIONS_SCHEMA + _RELATIONS_SCHEMA + _USAGE_SCHEMA)

    def parser_is_current(self, connection: sqlite3.Connection) -> bool:
        return _get_meta(connection, "parse_signature") == self._parse_signature

    def _relative(self, value: Path | str) -> str | None:
        path = Path(value)
        if path.is_absolute():
            try:
                path = path.relative_to(self.root)
            except ValueError:
                return None
        return path.as_posix() if is_valid_memory_path(path) else None

    def _read_file(
        self, relative: str, previous: _IndexedFile | None, force_hash: bool,
    ) -> tuple[bytes | None, os.stat_result] | None:
        if not is_valid_memory_path(relative):
            return None
        path = self.root / relative
        # Retry one concurrent replacement, repeating path and link checks.
        for attempt in range(2):
            opened = False
            try:
                # Exact path spelling also detects case-only renames on Windows.
                if str(path.resolve(strict=True)) != str(path) or not path.is_file():
                    return None
                if not attempt and not force_hash and previous:
                    info = path.stat()
                    if info.st_nlink == 1 and (info.st_mtime_ns, info.st_size) == (previous.mtime_ns, previous.size):
                        return None, info
                with path.open("rb") as stream:
                    opened = True
                    info = os.fstat(stream.fileno())
                    if info.st_nlink != 1:
                        raise _FileIssue("linked_path", "原文有硬链接，请将它保存为独立文件。")
                    data = stream.read()
                    after_read = os.fstat(stream.fileno())
                    latest = path.stat()
                    if _disk_identity(info) == _disk_identity(after_read) == _disk_identity(latest):
                        return data, latest
            except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
                if not opened:
                    return None
        raise _FileIssue("file_changed", f"File changed during indexing: {relative}")

    def reconcile(
        self, paths: Iterable[Path | str] | None = None, *, force_hash: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> ReconcileResult:
        """Refresh a file batch. An existing transaction is committed by its caller."""
        if connection is not None:
            if not connection.in_transaction:
                raise IndexErrorState("Index reconciliation requires an active external transaction")
            return self._publish(connection, paths, force_hash, rebuild=False)
        with self._transaction() as transaction:
            return self._publish(transaction, paths, force_hash, rebuild=False)

    def rebuild(self) -> ReconcileResult:
        """Rebuild the derived snapshot without clearing local operational state."""
        with self._transaction() as connection:
            return self._publish(connection, None, True, rebuild=True)

    def _publish(
        self, connection: sqlite3.Connection, paths: Iterable[Path | str] | None,
        force_hash: bool, *, rebuild: bool,
    ) -> ReconcileResult:
        reparse = rebuild or self._parse_signature != _get_meta(connection, "parse_signature")
        lookup = "SELECT rel_path,node_id,mtime_ns,file_size,content_hash,anchor_date,updated_date,title FROM nodes"
        full = reparse or (paths is None and force_hash)
        if not self.root.is_dir():
            raise IndexErrorState(f"Memory directory is unavailable: {self.root}")
        if full or paths is None:
            candidates = set(iter_memory_paths(self.root) if full else changed_memory_paths(self.root, connection))
            candidates.update(p for p, in connection.execute("SELECT DISTINCT rel_path FROM index_issues"))
        else:
            candidates = {p for path in paths if (p := self._relative(path)) is not None}
            for relative in tuple(candidates):
                try:
                    candidates.add(resolve_memory_spelling(self.root, relative))
                except OSError:
                    # Keep the notified spelling. The read below records any persistent error.
                    continue
            # Reconsider discarded copies as well as the indexed path (looked
            # up by ID below), without hashing unrelated files on each write.
            candidates.update(p for p, in connection.execute("SELECT rel_path FROM index_issues WHERE code='duplicate_id'"))
        if full:
            rows = connection.execute(lookup)
        else:
            rows = connection.execute(lookup + " WHERE rel_path IN (SELECT value FROM json_each(?))",
                                      (_json(sorted(candidates)),))
        indexed = {p: _IndexedFile(*values) for p, *values in rows}
        candidates.update(indexed)
        parsed: dict[str, _FileDocument] = {}
        removed: set[str] = set()
        issues: dict[str, list[tuple[str, str]]] = {}
        touched: set[str] = set()
        timezone = self.config.memory.timezone
        today = datetime.now(timezone).date()
        activity_changed = False
        remaining = sorted(candidates, reverse=True)
        while remaining:
            relative = remaining.pop()
            previous = indexed.get(relative)
            present = None
            try:
                present = self._read_file(relative, previous, force_hash or reparse)
            except _FileIssue as error:
                issues[relative] = [(error.code, str(error))]
            except OSError as error:
                # Running out of handles or memory affects the whole scan.
                if error.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM):
                    raise
                issues[relative] = [("unreadable_path", error.strerror or str(error))]
            if present is None:
                # A failed read drops stale text and links like a deletion.
                # Its issue keeps the path eligible for the next scan.
                touched.add(relative)
                if previous:
                    removed.add(relative)
                continue
            raw, stat = present
            if raw is None:
                continue
            if previous and not reparse and sha256(raw).hexdigest() == previous.content_hash:
                if (stat.st_mtime_ns, stat.st_size) != (previous.mtime_ns, previous.size):
                    connection.execute(
                        "UPDATE nodes SET mtime_ns=?, file_size=? WHERE rel_path=?",
                        (stat.st_mtime_ns, stat.st_size, relative),
                    )
                    # Boot falls back to the file's local day only when no recorded date can apply.
                    old_day = activity_date(previous.anchor_date, previous.updated_date, previous.mtime_ns,
                                            today=today, timezone=timezone)
                    new_day = activity_date(previous.anchor_date, previous.updated_date, stat.st_mtime_ns,
                                            today=today, timezone=timezone)
                    activity_changed = activity_changed or old_day != new_day
                continue
            touched.add(relative)
            if previous:
                removed.add(relative)
            try:
                document = parse_markdown(
                    raw, relative, self.modules,
                    folder_policy=self.config.folder_policy(relative.split("/", 1)[0]), today=today,
                )
            except (MarkdownError, UnicodeError) as error:
                issues[relative] = [(getattr(error, "code", "invalid_markdown"), str(error))]
                continue
            parsed[relative] = _FileDocument(document, stat.st_mtime_ns, stat.st_size)
            issues[relative] = [
                (warning if warning in _MARKDOWN_ISSUE_CODES else "markdown_warning", warning)
                for warning in document.warnings
            ]
            # A destination-only notification may be all we get after an external move.
            if not full and (previous is None or previous.node_id != document.id):
                old = connection.execute(lookup + " WHERE node_id=?", (document.id,)).fetchone()
                if old and old[0] not in candidates:
                    indexed[old[0]] = _IndexedFile(*old[1:])
                    candidates.add(old[0])
                    remaining.append(old[0])

        self._resolve_duplicates(indexed, parsed, removed, touched, issues)
        issues_changed = self._store_issues(connection, touched, issues)
        connection.executemany("DELETE FROM nodes WHERE rel_path=?", ((path,) for path in sorted(removed)))
        if reparse:
            connection.execute("DELETE FROM nodes_fts")
        elif removed:
            connection.execute("DELETE FROM nodes_fts WHERE node_id IN (SELECT value FROM json_each(?))",
                               (_json([indexed[p].node_id for p in removed]),))
        for row in parsed.values():
            self._insert_node(connection, row)
        if parsed or removed or reparse:
            renamed = removed != parsed.keys() or any(
                (indexed[p].node_id, indexed[p].title) != (row.document.id, row.document.title)
                for p, row in parsed.items())
            self._resolve_links(connection, None if renamed or reparse else (r.document for r in parsed.values()))
        refs_changed = self._refresh_vault_refs(connection) if paths is None else False
        # Calendar warnings can expire without any change in Markdown.
        expired = connection.execute(
            "DELETE FROM index_issues WHERE code='markdown_warning' AND detail='future_date' "
            "AND rel_path IN (SELECT rel_path FROM nodes WHERE anchor_date<=?)", (today.isoformat(),)
        ).rowcount
        if parsed or removed or reparse or activity_changed or refs_changed or issues_changed or expired:
            _advance(connection, "index_revision")
        if reparse:
            _set_meta(connection, "parse_signature", self._parse_signature)
        return ReconcileResult(
            int(_get_meta(connection, "index_revision", "0")), len(parsed),
            len(removed - parsed.keys()),
            connection.execute("SELECT COUNT(*) FROM index_issues").fetchone()[0],
        )

    @staticmethod
    def _resolve_duplicates(
        indexed: dict[str, _IndexedFile], parsed: dict[str, _FileDocument], removed: set[str],
        touched: set[str], issues: dict[str, list[tuple[str, str]]],
    ) -> None:
        groups: dict[str, list[str]] = {}
        for relative, indexed_file in indexed.items():
            if relative not in removed:
                groups.setdefault(indexed_file.node_id, []).append(relative)
        for relative, row in parsed.items():
            groups.setdefault(row.document.id, []).append(relative)
        for node_id, paths in groups.items():
            _, *duplicates = sorted(paths)
            for relative in duplicates:
                parsed.pop(relative, None)
                if relative in indexed:
                    removed.add(relative)
                touched.add(relative)
                issues[relative] = [("duplicate_id", node_id)]

    @staticmethod
    def _store_issues(
        connection: sqlite3.Connection, touched: set[str], issues: dict[str, list[tuple[str, str]]],
    ) -> bool:
        changed = False
        for relative in sorted(touched):
            old = set(connection.execute("SELECT code, detail FROM index_issues WHERE rel_path=?", (relative,)))
            new = set(issues.get(relative, ()))
            if new != old:
                connection.execute("DELETE FROM index_issues WHERE rel_path=?", (relative,))
                connection.executemany(
                    "INSERT INTO index_issues VALUES (?, ?, ?)",
                    [(relative, code, detail) for code, detail in sorted(new)],
                )
                changed = True
        return changed

    def _refresh_vault_refs(self, connection: sqlite3.Connection) -> bool:
        updated = []
        exists_by_path = {}
        for node_id, relative, exists in connection.execute(
            "SELECT node_id, vault_rel_path, exists_in_vault FROM vault_refs"
        ):
            if relative not in exists_by_path:
                exists_by_path[relative] = self._vault_exists(relative)
            actual = exists_by_path[relative]
            if exists != actual:
                updated.append((actual, node_id, relative))
        connection.executemany(
            "UPDATE vault_refs SET exists_in_vault=? WHERE node_id=? AND vault_rel_path=?", updated,
        )
        return bool(updated)

    def revisions(self, *, connection: sqlite3.Connection | None = None) -> tuple[int, int]:
        if connection is None:
            with self.snapshot() as reader:
                return self.revisions(connection=reader)
        return (
            int(_get_meta(connection, "index_revision", "0")),
            int(_get_meta(connection, "usage_revision", "0")),
        )

    def search(
        self, query: str, *, limit: int | None = 80, allowed_ids: Collection[str] | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> list[SearchHit]:
        if (limit is not None and limit <= 0) or (allowed_ids is not None and not allowed_ids):
            return []
        if connection is None:
            with self.snapshot() as reader:
                return super().search(query, limit=limit, allowed_ids=allowed_ids, connection=reader)
        return super().search(query, limit=limit, allowed_ids=allowed_ids, connection=connection)

    def similar_hints(
        self, node_id: str, title: str, keywords: Iterable[str], *, connection: sqlite3.Connection,
    ) -> list[dict]:
        query = " ".join((title, *tuple(keywords)[:3]))
        fts_scores = {item.node_id: item.query_score for item in self.search(query, connection=connection)}
        candidates = []
        for other_id, other_title, folder, status, summary in connection.execute(
            "SELECT node_id, title, folder, status, summary FROM nodes WHERE node_id <> ?", (node_id,),
        ):
            score = fts_scores.get(other_id, 0.0)
            proximity = title_proximity(title, other_title)
            if score >= 65.0 or proximity >= 0.8:
                candidates.append((max(score, 100 * proximity), other_id, other_title, folder, status, summary))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        return [
            {"id": other_id, "title": other_title, "folder": folder, "status": status, "summary": summary}
            for _, other_id, other_title, folder, status, summary in candidates[:3]
        ]

    def record_usage(
        self, node_ids: Iterable[str], kind: str, *, now: datetime | None = None,
    ) -> int:
        if kind not in {"read_open", "recall_impression"}:
            raise ValueError(f"Unknown usage event: {kind}")
        hour, cutoff = _usage_hours(now or datetime.now(UTC))
        with self._transaction() as connection:
            purged_reads = connection.execute(
                "DELETE FROM usage_events WHERE event_kind='read_open' AND utc_hour < ?", (cutoff,),
            ).rowcount
            connection.execute("DELETE FROM usage_events WHERE event_kind='recall_impression' AND utc_hour < ?", (cutoff,))
            inserted = connection.executemany(
                "INSERT OR IGNORE INTO usage_events VALUES (?, ?, ?)",
                [(node_id, kind, hour) for node_id in dict.fromkeys(node_ids)],
            ).rowcount
            if purged_reads or (inserted and kind == "read_open"):
                _advance(connection, "usage_revision")
            return inserted


def _disk_identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def _normalized_title(title: str) -> str:
    return "".join(_TITLE_WORD.findall(normalize_text(title)))


def title_proximity(first: str, second: str) -> float:
    """Return overlap for equal or near-duplicate normalized titles."""
    short, long = sorted((_normalized_title(first), _normalized_title(second)), key=len)
    if short and short == long:
        return 1.0
    if len(short) >= 4 and short in long:
        return len(short) / len(long)
    return 0.0
