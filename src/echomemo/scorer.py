"""Rank recall candidates and calculate dynamic drawer heat from one SQLite snapshot."""

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from heapq import heapify, heappop, heappush
import json
from math import log1p
import os
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from .config import Config
from .evolution import EvolutionGraph, add_supplements
from .indexer import SnapshotIndex, read_open_counts
from .lookup import selection, topic_mounts
from .markdown import normalize_note_ref
from .models import Layer, PinMode, TopicInfo, activity_date
from .modules import STATUS_LABELS, ModuleRegistry
from .relations import RELATION_FIELDS
from .tokenizer import is_single_han, normalize_text


_PARENT_STATUS_FACTOR = {"active": 1.0, "paused": 0.75, "completed": 0.55, "archived": 0.55}


@dataclass(frozen=True, slots=True)
class IndexedMemoryRow:
    id: str
    title: str
    layer: Layer
    folder: str
    group: str
    module_type: str
    status: str
    pinned: PinMode
    importance: int
    date: str
    anchor_date: str
    updated_date: str
    mtime_ns: int
    summary: str
    snapshot: str
    keywords_json: str
    headings_json: str

    def day(self, today: date, timezone: ZoneInfo) -> date:
        return activity_date(
            self.anchor_date, self.updated_date, self.mtime_ns, today=today, timezone=timezone,
        )


def load_memory_rows(connection: sqlite3.Connection, ids=None) -> dict[str, IndexedMemoryRow]:
    where = "" if ids is None else " WHERE node_id IN (SELECT value FROM json_each(?))"
    args = () if ids is None else (json.dumps(list(ids)),)
    return {
        row[0]: IndexedMemoryRow(*row) for row in connection.execute("""
            SELECT node_id, title, layer, folder, topic_group, module_type, status, pinned,
                   importance, raw_date, anchor_date, updated_date, mtime_ns, summary,
                   snapshot, keywords_json, headings_json FROM nodes
        """ + where, args)
    }


def load_topic_links(connection: sqlite3.Connection, ids=None):
    """Load direct mounts only. Full-library callers also use the reverse mapping."""
    parents, children = defaultdict(list), defaultdict(list)
    for child, topic in topic_mounts(connection, ids):
        parents[child].append(topic)
        children[topic].append(child)
    return parents, children


def _opening_multiplier(count: int, coefficient: float) -> float:
    return 1.0 + min(0.15, coefficient * log1p(count))


def topic_heat(
    connection: sqlite3.Connection, modules: ModuleRegistry, *, now: datetime, timezone: ZoneInfo,
) -> dict[str, float]:
    """Score dynamic drawers using the activity and openings of their direct children."""
    nodes = load_memory_rows(connection)
    _, children = load_topic_links(connection)
    today = now.astimezone(timezone).date()
    activities = {node.id: node.day(today, timezone) for node in nodes.values()}
    return compute_heat(connection, modules, now, today, nodes, children, activities)


def compute_heat(connection, modules, now, today, nodes, children, activities):
    opens = read_open_counts(connection, now)
    heat = {}
    for node in nodes.values():
        if node.layer != "L_topic" or node.pinned != "false":
            continue
        members = (node.id, *children.get(node.id, ()))
        age = (today - max(activities[member] for member in members)).days
        opened = sum(opens.get(member, 0) for member in members)
        spec = modules.get(node.module_type)
        recency = 1.0 + 0.50 * 2 ** (-age / spec.topic_half_life_days)
        heat[node.id] = (100.0 * (0.70 + 0.15 * node.importance) * spec.status_weights[node.status]
                         * recency * _opening_multiplier(opened, 0.04))
    return heat


def _importance(node: IndexedMemoryRow, parents: list[IndexedMemoryRow]) -> float:
    effective = node.importance
    if parents:
        strongest = max(parent.importance * _PARENT_STATUS_FACTOR[parent.status] for parent in parents)
        effective = 0.75 * node.importance + 0.25 * strongest
    return min(1.45, max(0.85, 0.70 + 0.15 * effective))


def _recency(
    node: IndexedMemoryRow, parents: list[IndexedMemoryRow], today: date, config: Config, modules: ModuleRegistry,
) -> float:
    if node.pinned == "core":
        return 1.0
    if node.layer == "L_topic":
        half_life = modules.get(node.module_type).topic_half_life_days
        amplitude = 0.25
    else:
        policy = config.folder_policy(node.folder)
        parent_days = max(
            (modules.get(parent.module_type).child_half_life_days for parent in parents if parent.status == "active"),
            default=0.0,
        )
        half_life = parent_days or policy.half_life_days
        amplitude = policy.recency_amplitude
    if not half_life:
        return 1.0
    days = (today - node.day(today, config.memory.timezone)).days
    return 1.0 + amplitude * 2 ** (-days / half_life)


def _current_order(baseline: list[str], newer: dict[str, frozenset[str]]) -> list[str]:
    # Keep the best-scoring eligible result at the front while respecting all update paths.
    rank = {node: index for index, node in enumerate(baseline)}
    incoming = {node: len(newer[node]) for node in baseline}
    older = defaultdict(list)
    for node in baseline:
        for successor in newer[node]:
            older[successor].append(node)
    available = [(rank[node], node) for node in baseline if incoming[node] == 0]
    heapify(available)
    output = []
    while available:
        _, node = heappop(available)
        output.append(node)
        for predecessor in older[node]:
            incoming[predecessor] -= 1
            if incoming[predecessor] == 0:
                heappush(available, (rank[predecessor], predecessor))
    return output


def topic_info(
    topic_id: str, nodes: dict[str, IndexedMemoryRow], connection: sqlite3.Connection, modules: ModuleRegistry,
) -> TopicInfo:
    """Resolve a real or virtual topic using its attached children and module registry."""
    child_count = connection.execute("SELECT count(*) FROM node_topics WHERE topic_id=?", (topic_id,)).fetchone()[0]
    topic = nodes.get(topic_id)
    if topic is None or topic.layer != "L_topic":
        return TopicInfo(
            topic_id, topic_id, "", "", "general", modules.get("general").label, "active", STATUS_LABELS["active"],
            "false", 3, "", "", child_count, is_virtual=True,
        )
    return TopicInfo(
        topic.id, topic.title, topic.folder, topic.group, topic.module_type, modules.get(topic.module_type).label,
        topic.status, STATUS_LABELS[topic.status], topic.pinned, topic.importance, topic.summary,
        topic.snapshot, child_count,
    )


_RELATION_ORDER = ("updated_by", "updates", "succeeded_by_topic", "succeeds_topic",
                   "extended_by", "extends", "derived_from", "derives", "caused_by", "causes",
                   "wikilink", "linked_from")


def direct_links(edges, seeds, allowed=None):
    """Deduplicate targets within each hit, preserving every direction and relation."""
    links = defaultdict(lambda: defaultdict(set))
    for src, dst, kind in edges:
        if src == dst:
            continue
        for seed, target, relation in ((src, dst, kind), (dst, src, RELATION_FIELDS[kind][1])):
            if seed in seeds and (allowed is None or target in allowed):
                links[seed][target].add(relation)
    return links


def related_cards(links, entries):
    cards = []
    for target, kinds in links.items():
        if target not in entries:
            continue
        first, *others = sorted(kinds, key=_RELATION_ORDER.index)
        card = dict(id=target, relation=first, **entries[target])
        if others:
            card["also_relations"] = others
        cards.append(card)
    return sorted(cards, key=lambda c: (_RELATION_ORDER.index(c["relation"]), c["id"]))


def recall_links(db, seeds, allowed):
    edges = db.execute(
        "SELECT src_id,dst_id,rel_type FROM node_relations WHERE src_id IN (SELECT value FROM json_each(?1)) "
        "OR dst_id IN (SELECT value FROM json_each(?1))", (json.dumps(seeds),)
    )
    links = direct_links(edges, set(seeds), allowed)
    targets = {target for group in links.values() for target in group}
    if not targets:
        return {}
    entries = {i: dict(title=title, status=status) for i, title, status in db.execute(
        "SELECT node_id,title,status FROM nodes WHERE node_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(targets)),)
    )}
    return {seed: related_cards(group, entries) for seed, group in links.items()}


def _body_snippet(body: str, terms: list[str]) -> tuple[str, int] | None:
    # A literal substring can disappear after composition, as with "cafe"
    # followed by a combining accent. Locate matches using the search normalization.
    best = len(terms)
    multiline = None
    for index, term in enumerate(terms):
        # Line-wise normalization cannot find an exact phrase spanning lines.
        if len(term.splitlines()) > 1 and (start := body.find(term)) >= 0:
            multiline = body[max(0, start - 32):start + 72].strip(), start
            best = index
            break
    if best == 0:
        return multiline

    match = None
    offset = 0
    for raw in body.splitlines(keepends=True):
        if best == 0:
            break
        position, offset = offset, offset + len(raw)
        line = raw.rstrip("\r\n")
        normalized = normalize_text(line)
        for index in range(best):
            if (folded := normalized.find(terms[index])) >= 0:
                match = line, position, terms[index], folded
                best = index
                break
    if match is None:
        return multiline

    line, position, term, folded = match
    if len(line) <= 104:
        left = max(0, position - min(32, 104 - len(line)))
        return body[left:left + 104].strip(), position
    # Try a window near the folded match, and use it only if its original text matches.
    left = max(0, min(folded, len(line)) - 32)
    window = line[left:left + 104].strip()
    if term in normalize_text(window):
        return window, position + left

    # Search original slices. Each search keeps a slice known to match, even if
    # a combining mark can change how an earlier prefix folds.
    end = bisect_left(range(len(line) + 1), True, key=lambda i: term in normalize_text(line[:i]))
    starts = range(end, -1, -1)
    start = starts[bisect_left(starts, True, key=lambda i: term in normalize_text(line[i:end]))]
    start, end = position + start, position + end
    left = max(0, start - min(32, max(0, 104 - (end - start))))
    excerpt = body[left:left + 104].strip()
    if term not in normalize_text(excerpt):
        excerpt = body[start:min(end, start + 104)].strip()
    return excerpt, start


def _single_han_matches(connection, term, candidates):
    where = "" if candidates is None else "WHERE node_id IN (SELECT value FROM json_each(?2))"
    args = (term,) if candidates is None else (term, json.dumps(list(candidates)))
    return connection.execute(f"""
        WITH fields AS (
            SELECT node_id,instr(title,?1) AS title_match,instr(keywords_json,?1) AS keyword_match,
                   (instr(summary,?1) OR instr(snapshot,?1) OR instr(headings_json,?1)) AS overview_match,
                   instr(body_markdown,?1) AS body_match
            FROM nodes {where}
        )
        SELECT * FROM fields WHERE title_match OR keyword_match OR overview_match OR body_match
    """, args)


class Scorer:
    """Score a caller-pinned snapshot without recording impressions or opening events."""

    def __init__(self, indexer: SnapshotIndex):
        self.indexer = indexer
        self.config = indexer.config
        self.modules = indexer.modules

    def _literal_match(self, terms, candidates, connection, explain, *, main):
        scores: dict[str, float] = {}
        matches = {}
        strict_ids = set()
        for term in sorted(terms):
            for hit in self.indexer.search(term, limit=None, allowed_ids=candidates, connection=connection):
                # A lower-scoring query may still match strictly, even if a broad one wins.
                if main and not hit.broad_match:
                    strict_ids.add(hit.node_id)
                if hit.query_score > scores.get(hit.node_id, -1):
                    scores[hit.node_id] = hit.query_score
                    if explain:
                        matches[hit.node_id] = (term, hit)

        # FTS segmentation can hide a single character inside a longer Chinese word.
        literal = {}
        for term in sorted(terms if main else ()):
            if not is_single_han(term):
                continue
            for i, *positions in _single_han_matches(connection, term, candidates):
                strict_ids.add(i)
                weight = next(w for w, pos in zip((70, 60, 45, 20), positions, strict=True) if pos)
                if weight > scores.get(i, 0):
                    scores[i] = weight
                    if explain:
                        literal[i] = dict(term=term, broad=False, fields=[
                            f for f, pos in zip(("title", "keywords", "summary_snapshot_headings", "body"), positions, strict=True)
                            if pos])

        def describe(page):
            return self.indexer.matched_fields(connection, matches, page) | {
                i: literal[i] for i in page if i in literal
            }

        return scores, describe, strict_ids

    def _file_reference(self, value: str) -> str:
        path = Path(value)
        if path.is_absolute():
            vault = self.indexer.vault
            if vault is None or not path.is_relative_to(vault):
                return ""
            value = path.relative_to(vault).as_posix()
        return os.path.normcase(normalize_note_ref(value))

    def recall(
        self, *, queries: Iterable[str], connection: sqlite3.Connection, context_hints: Iterable[str] = (),
        active_files: Iterable[str] = (), topics: Iterable[str] = (), folder: str | None = None,
        layer: Layer | None = None, include_completed: bool = True, intent: str = "auto",
        top_k: int = 8, offset: int = 0, now: datetime | None = None, include_next_offset: bool = False,
        explain: bool = False, status=(), date_from=None, date_to=None, content_match=None,
    ) -> dict:
        """A matcher supplies base scores (0–100) and a page explanation function.
        Filtering, exact bonuses, ranking and delivery belong to this common path.
        """
        instant = now or datetime.now(UTC)
        today = instant.astimezone(self.config.memory.timezone).date()
        where, args = selection(connection, topics=topics, folder=folder, layer=layer, status=status,
                                date_from=date_from, date_to=date_to)
        if not include_completed:
            where += " AND status NOT IN ('completed','archived')"
        candidates = None if where == "1" else {
            i for i, in connection.execute("SELECT node_id FROM nodes WHERE " + where, args)}
        primary_terms = {term for value in queries if (term := normalize_text(value))}
        context_terms = {term for value in context_hints if (term := normalize_text(value))}
        def match(terms, *, main=False):
            if content_match is not None:
                scores, describe = content_match(terms, candidates)
                return scores, describe, None  # Vector search has no strict/broad distinction.
            return self._literal_match(terms, candidates, connection, explain, main=main)

        primary, describe_primary, strict_ids = match(primary_terms, main=True)
        context, describe_context, _ = match(context_terms)
        exact_ids = {i for i, in connection.execute(
            "SELECT node_id FROM exact_terms WHERE term IN (SELECT value FROM json_each(?))",
            (json.dumps(list(primary_terms)),))}
        active_refs = {ref for path in active_files if (ref := self._file_reference(path))}
        bridges = {i for i, path in connection.execute("SELECT node_id,vault_rel_path FROM vault_refs")
                   if os.path.normcase(path) in active_refs} if active_refs else set()
        evidence = primary.keys() | exact_ids | bridges
        if candidates is not None:
            evidence &= candidates
        opens = read_open_counts(connection, instant, evidence)
        parents, _ = load_topic_links(connection, evidence)
        nodes = load_memory_rows(connection, evidence | {p for i in evidence for p in parents[i]})

        scores: dict[str, float] = {}
        details = {}
        for node_id in evidence:
            node = nodes[node_id]
            exact = 25.0 if node_id in exact_ids else 0.0
            bridge = 35.0 if node_id in bridges else 0.0
            main = primary.get(node_id, 0.0)
            parent_nodes = [nodes[topic] for topic in parents[node_id] if topic in nodes and nodes[topic].layer == "L_topic"]
            contextual = context.get(node_id, 0.0)
            parent_match = any(normalize_text(parent.title) in context_terms for parent in parent_nodes)
            if parent_match:
                contextual = min(100.0, contextual + 15.0)
            relevant = 0.80 * main + exact + bridge + 0.20 * contextual
            lifecycle = 0.65 if node.status in {"completed", "archived"} else 1.0
            importance = _importance(node, parent_nodes)
            recency = _recency(node, parent_nodes, today, self.config, self.modules)
            opening = _opening_multiplier(opens.get(node_id, 0), 0.05)
            scores[node_id] = relevant * importance * lifecycle * recency * opening
            if explain:
                details[node_id] = dict(
                    parts=dict(query=0.80 * main, exact=exact, file=bridge, context=0.20 * contextual),
                    parent_match=parent_match,
                    factors=dict(importance=importance, lifecycle=lifecycle, recency=recency, opening=opening),
                )

        result = {"hits": [], "topic_overviews": []}
        if explain:
            total = connection.execute("SELECT count(*) FROM nodes").fetchone()[0]
            result["ranking"] = dict(total=total, eligible=total if candidates is None else len(candidates),
                                     matched=len(scores), intent=intent, offset=offset, limit=top_k)
        if not scores or not top_k:
            if include_next_offset:
                result["next_offset"] = None
            return result
        graph = EvolutionGraph.following(connection, scores)
        later = {node: graph.later(node).intersection(scores) for node in scores} if intent != "history" else {}
        for node, score in scores.items():
            evolution = 0.82 if intent == "auto" and later[node] else 1.0
            scores[node] = round(score * evolution, 2)
            if explain:
                details[node]["factors"]["evolution"] = evolution
        ordered = sorted(scores, key=lambda node: (-scores[node], node))
        if explain:
            baseline = {node: rank for rank, node in enumerate(ordered, 1)}
        if intent == "current":
            ordered = _current_order(ordered, later)
        overviews = {}
        hits = []
        page = ordered[offset:offset + top_k]
        if strict_ids is not None and page and not any(
            i in strict_ids or i in exact_ids or i in bridges for i in page
        ):
            result["match_mode"] = "broad"
        refs = defaultdict(list)
        for i, path in connection.execute(
            "SELECT node_id,vault_rel_path FROM vault_refs WHERE node_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY vault_rel_path", (json.dumps(page),)):
            refs[i].append(path)
        if explain:
            main_fields = describe_primary(page)
            context_fields = describe_context(page)
        neighbours = recall_links(connection, page, candidates)
        delivery = graph.visible(candidates)
        for rank, node_id in enumerate(page, offset + 1):
            node = nodes[node_id]
            hits.append({
                "id": node.id, "title": node.title, "layer": node.layer, "folder": node.folder,
                "group": node.group, "status": node.status, "pinned": node.pinned, "date": node.date,
                "importance": node.importance, "score": scores[node_id], "summary": node.summary,
                "topics": parents[node_id], "sections": json.loads(node.headings_json), "note_refs": refs[node_id],
                **delivery.describe(node_id),
            })
            cards = neighbours.get(node_id)
            if cards:
                hits[-1]["related"] = cards
            overview = normalize_text(node.title + " " + node.summary)
            missing = sorted((t for t in primary_terms if t not in overview), key=lambda t: (-len(t), t))
            if missing:
                body = connection.execute("SELECT body_markdown FROM nodes WHERE node_id=?", (node_id,)).fetchone()[0]
                if excerpt := _body_snippet(body, missing):
                    hits[-1]["snippet"], position = excerpt
                    section = connection.execute(
                        "SELECT section_idx FROM node_sections WHERE node_id=? AND start_offset<=? AND end_offset>? "
                        "ORDER BY start_offset DESC, section_idx DESC LIMIT 1", (node_id, position, position)
                    ).fetchone()
                    if section:
                        hits[-1]["section_idx"] = section[0]
            if explain:
                hits[-1]["explanation"] = details[node_id] | dict(
                    query=main_fields.get(node_id), context=context_fields.get(node_id),
                    score_rank=baseline[node_id], rank=rank, successors=sorted(later.get(node_id, ())),
                )
            for topic_id in (node.id,) if node.layer == "L_topic" else parents[node_id]:
                if topic_id not in overviews:
                    overviews[topic_id] = asdict(topic_info(topic_id, nodes, connection, self.modules))
        result.update(hits=hits, topic_overviews=list(overviews.values()))
        add_supplements(connection, result, hits, candidates)
        if include_next_offset:
            next_offset = offset + top_k
            result["next_offset"] = next_offset if next_offset < len(ordered) else None
        return result
