"""Render and cache the deterministic first-turn memory briefing."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date, datetime
import json
import re
import sqlite3
from threading import Lock
from typing import TYPE_CHECKING

from .atomic import replacement
from .config import Config, PersonaConfig
from .identity import parse_signature, settings_fingerprint
from .modules import STATUS_LABELS
from .models import Layer, PinMode, activity_date, estimate_tokens
from .errors import IndexErrorState
from .recovery import RecoveryPending, changed_memory_paths, has_local_database, verify_database_identity, verify_index_format

if TYPE_CHECKING:
    from .modules import ModuleRegistry
    from .writer import Writer


_RENDERER_VERSION = 20

@dataclass(frozen=True, slots=True)
class BriefingResult:
    text: str
    estimated_tokens: int
    cached: bool = False
    status: str = "ok"
    layers: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Node:
    id: str
    layer: Layer
    group: str
    status: str
    pinned: PinMode
    title: str
    summary: str
    snapshot: str
    importance: int
    raw_date: str
    activity: date
    recent_day: date | None
    glossary: tuple[str, ...]
    body: str
    module_type: str

    @property
    def label(self) -> str:
        return f"{self.title} [{self.id}]"

    @property
    def include_in_detail_lists(self) -> bool:
        """Navigation and summaries share this rule. Core entries have their own section."""
        return self.pinned == "pinned" or (self.pinned == "false" and self.status != "archived")


def _wrap(tag: str, chunks: list[str]) -> str:
    return f"<{tag}>\n" + "\n\n".join(chunks) + f"\n</{tag}>"


def _mark_archived(label: str, status: str) -> str:
    return f"{label}（{STATUS_LABELS[status]}）" if status == "archived" else label


def _topic_overview(node: _Node) -> str:
    group = f" · {node.group}" if node.group else ""
    caption = f"- {node.label}{group} · {STATUS_LABELS[node.status]}"
    if node.pinned == "pinned":
        caption += " · 常驻"
    lines = [caption]
    if node.summary:
        lines.append(f"  - {node.summary}")
    if node.snapshot:
        lines.append(f"  - 当前态势：{node.snapshot}")
    return "\n".join(lines)


def _detail_overview(node: _Node, parents: list[_Node], *, updated: bool = False) -> str:
    parent_titles = "、".join(_mark_archived(parent.title, parent.status) for parent in parents)
    label = _mark_archived(node.label, node.status)
    if updated:
        label += "（已有更新）"
    fields = [label, node.raw_date, parent_titles, node.summary]
    return "- " + " · ".join(filter(None, fields))


def _updated_recent(db: sqlite3.Connection, recent: list[_Node]) -> set[str]:
    if not recent:
        return set()
    return {node_id for node_id, in db.execute("""
        SELECT DISTINCT r.dst_id FROM node_relations r JOIN nodes s ON s.node_id = r.src_id
        WHERE r.rel_type = 'updates' AND r.src_id <> r.dst_id
          AND r.dst_id IN (SELECT value FROM json_each(?))
    """, (json.dumps([node.id for node in recent]),))}


class _Layout:
    def __init__(self, config: Config, nodes: dict[str, _Node], parents, children,
                 heat: dict[str, float], today: date, db: sqlite3.Connection):
        from .tokenizer import normalize_text

        self.persona = config.persona
        self.today = today
        self.timezone = config.memory.timezone
        ordered_ids = {node_id: rank for rank, node_id in enumerate(config.memory.core_order_ids)}
        self.core = sorted((node for node in nodes.values() if node.pinned == "core"), key=lambda node: (
            ordered_ids.get(node.id, len(ordered_ids)), node.layer != "L_topic", -node.importance, node.id,
        ))
        self.navigation = {
            node.id: [_mark_archived(child.label, child.status)
                      for child in (nodes[i] for i in children[node.id])
                      if child.include_in_detail_lists]
            for node in self.core if node.layer == "L_topic"
        }
        topics = [node for node in nodes.values() if node.layer == "L_topic" and node.pinned != "core"]
        topics.sort(key=lambda node: (node.group, -node.importance, node.title.casefold(), node.id))
        self.pinned_topics = [_topic_overview(node) for node in topics if node.pinned == "pinned"]
        ranked = sorted((node for node in topics if node.pinned == "false" and node.status != "archived"),
                        key=lambda node: (-heat[node.id], node.id))
        expanded = ranked[:config.memory.top_k_active_topics]
        self.dynamic = [_topic_overview(node) for node in expanded]
        expanded_ids = {node.id for node in expanded}
        self.folded = [f"{node.label}（{STATUS_LABELS[node.status]}）" for node in topics
                       if node.pinned == "false" and node.id not in expanded_ids]

        details = [node for node in nodes.values() if node.layer == "L_detail" and node.include_in_detail_lists]

        def topic_parents(node):
            return [nodes[i] for i in parents[node.id] if i in nodes and nodes[i].layer == "L_topic"]

        pinned = sorted((node for node in details if node.pinned == "pinned"),
                        key=lambda node: (-node.importance, -node.activity.toordinal(), node.id))
        self.pinned_details = [_detail_overview(node, topic_parents(node)) for node in pinned]
        boundary = date.fromordinal(max(1, today.toordinal() - config.memory.recent_window_days))
        # A maintenance pass can touch the whole library without creating a single new event.
        recent = sorted(
            (node for node in details if node.pinned == "false" and node.recent_day
             and boundary <= node.recent_day <= today),
            key=lambda node: (-node.recent_day.toordinal(), -node.importance, node.id),
        )[:config.memory.max_recent_items]
        updated = _updated_recent(db, recent)
        self.recent = []
        for node in recent:
            if not node.raw_date:
                node = replace(node, raw_date=f"维护于 {node.recent_day}")
            self.recent.append(_detail_overview(node, topic_parents(node), updated=node.id in updated))
        self.other_details = []
        if config.memory.include_detail_titles:
            shown = {node.id for node in recent}
            shown.update(child for topic in self.navigation for child in children.get(topic, ()))
            other = sorted((node for node in details if node.pinned == "false" and node.id not in shown),
                           key=lambda node: (-node.activity.toordinal(), node.id))
            self.other_details = [
                node.label if node.status == "active" else f"{node.label}（{STATUS_LABELS[node.status]}）"
                for node in other
            ]
        glossary = {}
        for node in nodes.values():
            if node.status != "archived":
                for term in node.glossary:
                    glossary.setdefault(normalize_text(term), term)
        self.glossary = list(glossary.values())

    def sections(self) -> dict[str, str]:
        """Contiguous slices of the payload, including separators."""
        tag = self.persona.wrapper_tag
        parts = {"opening": f"<{tag}>\n{self.persona.opening}\n当前日期：{self.today}（{self.timezone.key}）"}
        core = []
        for node in self.core:
            # Keep the original Markdown intact when it already opens with the title.
            heading = re.match(r"\s*#[ \t]+([^\r\n]+)", node.body)
            titled = heading and re.sub(r"[ \t]+#+$", "", heading[1].strip()) == node.title
            caption = f"[{node.id}]" if titled or node.title == node.id else node.label
            label = _mark_archived(caption, node.status)
            text = f"{label}\n{node.body}"
            if children := self.navigation.get(node.id):
                text += "\n（本脉络下可按需细读的子记忆：" + " · ".join(children) + "）"
            core.append(text)
        if core:
            parts["core"] = "\n\n---\n\n".join(core)
        chunks = []
        if topics := self.pinned_topics + self.dynamic:
            chunks.append("\n".join((f"## {self.persona.overview_heading}", self.persona.overview_intro, *topics)))
        if self.pinned_details:
            chunks.append("\n".join((f"## {self.persona.pinned_details_heading}", *self.pinned_details)))
        if self.folded:
            chunks.append(self.persona.folded_topics_prefix + " " + " · ".join(self.folded))
        if self.other_details:
            chunks.append("## 其他明细标题（仅供联想，具体经过按编号精读）\n"
                          + "\n".join(self.other_details))
        if chunks:
            parts["topics"] = "\n\n".join(chunks)
        if self.recent:
            parts["recent"] = "\n".join((f"## {self.persona.recent_heading}", *self.recent))
        if self.glossary:
            parts["glossary"] = f"## {self.persona.glossary_heading}\n" + " · ".join(self.glossary)
        last = next(reversed(parts))
        return {k: v + (f"\n</{tag}>" if k == last else "\n\n") for k, v in parts.items()}

    def render(self) -> BriefingResult:
        text = "".join(self.sections().values())
        return BriefingResult(text, estimate_tokens(text), layers={
            "core": len(self.core), "core_navigation": sum(map(len, self.navigation.values())),
            "pinned_topics": len(self.pinned_topics), "dynamic_topics": len(self.dynamic),
            "pinned_details": len(self.pinned_details), "folded_topics": len(self.folded),
            "recent": len(self.recent), "glossary": len(self.glossary),
        })


def _cache_key(fingerprint, today, revisions):
    return [_RENDERER_VERSION, fingerprint, today.isoformat(), *revisions]


def _load_cache(path, key):
    try:
        record = json.loads(path.read_bytes())
        if record["key"] == key:
            text = record["text"]
            return BriefingResult(text, estimate_tokens(text), cached=True, layers=record["layers"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def read_offline_cache(config: Config, modules: "ModuleRegistry") -> BriefingResult | None:
    """Serve a current CLI cache without starting the writer or loading the tokenizer."""
    root = config.memory.memory_dir
    database = config.data_dir / "index.sqlite"
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return None
    if not has_local_database(root, database):
        return None
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            verify_database_identity(db, root, database, config.role_key)
            verify_index_format(db)
            if db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone():
                return None
            state = dict(db.execute("SELECT key, value FROM meta_state WHERE key IN "
                                    "('index_revision', 'usage_revision', 'parse_signature')"))
            if state.get("parse_signature") != parse_signature(config, modules):
                return None
            revisions = int(state.get("index_revision", "0")), int(state.get("usage_revision", "0"))
            today = datetime.now(config.memory.timezone).date()
            key = _cache_key(settings_fingerprint(config, modules), today, revisions)
            cached = _load_cache(config.data_dir / "boot.json", key)
            if cached is not None and not any(changed_memory_paths(root, db)):
                return cached
    except (IndexErrorState, OSError, sqlite3.Error, ValueError):
        return None
    return None


class Briefing:
    """Read one index snapshot for Boot, optionally refreshing it from disk.

    Writer initialization reconciles offline edits before a new process can
    reuse a cache. Reuse the writer in a long-lived process and connect the
    watcher to it so the hot Boot path need not scan the filesystem.
    """

    def __init__(self, writer: "Writer", *, now: Callable[[], datetime] | None = None):
        self.writer = writer
        self.index = writer.indexer
        self.config = writer.config
        self.modules = self.index.modules
        self.timezone = self.config.memory.timezone
        self.now = now or (lambda: datetime.now(self.timezone))
        self.cache_path = self.index.database.parent / "boot.json"
        self._config_fingerprint = settings_fingerprint(self.config, self.modules)
        self._cache_lock = Lock()
        self._cache_reader: sqlite3.Connection | None = None

    def close(self) -> None:
        """Release the hot-path reader when the service shuts down."""
        with self._cache_lock:
            if self._cache_reader is not None:
                self._cache_reader.close()
                self._cache_reader = None

    def _key(self, db: sqlite3.Connection, today: date) -> list:
        return _cache_key(self._config_fingerprint, today, self.index.revisions(connection=db))

    def _cached(self) -> BriefingResult | None:
        # Keep the reader open in a long-lived service, with no transaction
        # between calls. All cache checks use one committed SQLite snapshot.
        with self._cache_lock:
            if self._cache_reader is None:
                self._cache_reader = sqlite3.connect(
                    self.index.database.as_uri() + "?mode=ro", uri=True, isolation_level=None, check_same_thread=False,
                )
            db = self._cache_reader
            db.execute("BEGIN")
            try:
                pending = db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone()
                if pending or not self.index.parser_is_current(db):
                    return None
                return _load_cache(self.cache_path, self._key(db, self.now().astimezone(self.timezone).date()))
            finally:
                db.rollback()

    def _publish(self, key, result):
        record = dict(key=key, text=result.text, layers=result.layers)
        with replacement(self.cache_path, json.dumps(record, ensure_ascii=False).encode("utf-8")):
            pass

    def _layout(self, db: sqlite3.Connection, now: datetime, today: date) -> _Layout:
        from .scorer import compute_heat, load_topic_links

        nodes = {}
        for row in db.execute("""
            SELECT node_id, layer, topic_group, status, pinned, title, summary, snapshot, importance, raw_date,
                   anchor_date, updated_date, mtime_ns, glossary_json,
                   CASE WHEN pinned='core' THEN body_markdown ELSE '' END, module_type
            FROM nodes ORDER BY node_id
        """):
            day = activity_date(row[10], row[11], row[12], today=today, timezone=self.timezone)
            # Never use filesystem timestamps as evidence that an event happened on a given day.
            recorded = row[10] or row[11]
            recent_day = date.fromisoformat(recorded) if recorded else None
            nodes[row[0]] = _Node(*row[:10], day, recent_day, tuple(json.loads(row[13])), row[14], row[15])
        parents, children = load_topic_links(db)
        heat = compute_heat(db, self.modules, now, today, nodes, children, {i: n.activity for i, n in nodes.items()})
        return _Layout(self.config, nodes, parents, children, heat, today, db)

    def preview(self) -> dict[str, str]:
        with self.writer.read_snapshot() as db:
            now = self.now().astimezone(self.timezone)
            return self._layout(db, now, now.date()).sections()

    def footprint(self, db: sqlite3.Connection) -> dict:
        """Measure the same sections as the workbench, without returning the private text twice."""
        now = self.now().astimezone(self.timezone)
        layout = self._layout(db, now, now.date())
        parts = layout.sections()
        return {
            "estimated_tokens": estimate_tokens("".join(parts.values())),
            "section_tokens": {key: estimate_tokens(text) for key, text in parts.items()},
            "core_navigation": {key: len(children) for key, children in layout.navigation.items()},
        }

    def build(self, *, refresh: bool = False) -> BriefingResult:
        from .writer import WriteError

        persona: PersonaConfig = self.config.persona
        try:
            if not refresh and self.writer.root.is_dir():
                # A committed SQLite snapshot can serve a cache hit without the write lock.
                # Prepared work takes the recovery path before any cache can be reused.
                if (cached := self._cached()) is not None:
                    return cached
            if refresh and self.writer.root.is_dir():
                self.writer.reconcile(force_hash=True)
            with self.writer.read_snapshot(keep_lock=True) as db:
                now = self.now().astimezone(self.timezone)
                today = now.date()
                key = self._key(db, today)
                if not self.writer.root.is_dir():
                    raise FileNotFoundError(self.writer.root)
                if not refresh and (cached := _load_cache(self.cache_path, key)) is not None:
                    return cached
                result = self._layout(db, now, today).render()
                try:
                    self._publish(key, result)
                except OSError:
                    return replace(result, status="cache_write_failed")
                return result
        except (OSError, sqlite3.Error, IndexErrorState, RecoveryPending, WriteError, ValueError):
            text = _wrap(persona.wrapper_tag, ["记忆暂不可用。"])
            return BriefingResult(text, estimate_tokens(text), status="degraded")
