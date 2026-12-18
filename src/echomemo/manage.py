"""Manage topic membership, library diagnostics and reviewed document versions."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, fields
from datetime import date
import json
from pathlib import Path
import sqlite3
import subprocess

from . import dreaming, history
from .briefing import Briefing
from .git_worktree import _git, independent
from .config import is_valid_path_component
from .evolution import EvolutionGraph
from .indexer import _advance
from .models import Layer, MemoryDocument
from .trash import TrashActions
from .writer import WriteError, Writer


LONG_NOTE_TOKENS = 4000


def _ids(values: Iterable[str], field: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise WriteError("invalid_arguments", f"{field} must contain node IDs")
    result = tuple(values)
    if any(not isinstance(value, str) or not value.strip() for value in result):
        raise WriteError("invalid_arguments", f"{field} must contain nonempty node IDs")
    return tuple(dict.fromkeys(result))


def _require_layer(documents: Mapping[str, MemoryDocument], ids: Iterable[str], layer: Layer) -> None:
    requested = set(ids)
    missing = sorted(requested - documents.keys())
    if missing:
        raise WriteError("not_found", "Some specified memory nodes were not found", ids=missing)
    wrong_layer = sorted(node_id for node_id in requested if documents[node_id].layer != layer)
    if wrong_layer:
        raise WriteError("invalid_layer", f"The action requires {layer} nodes", ids=wrong_layer)


@dataclass(frozen=True, slots=True)
class _Node:
    id: str
    title: str
    layer: str


class MemoryManager(TrashActions):
    """Use the writer lock for disk changes and SQLite for confirmed review state."""

    def __init__(self, writer: Writer, *, review=None, briefing: Briefing | None = None):
        self.review = review
        self.writer = writer
        self.briefing = briefing or Briefing(writer)
        self.modules = writer.indexer.modules

    def list_modules(self) -> dict:
        specs = []
        for spec in self.modules.specs.values():
            entry = {field.name: getattr(spec, field.name) for field in fields(spec)}
            entry["status_weights"] = dict(spec.status_weights)
            specs.append(entry)
        root = self.writer.root
        folders = sorted(
            (path.name for path in root.iterdir() if is_valid_path_component(path.name) and path.is_dir()
             and not path.is_symlink() and not path.is_junction()),
            key=str.casefold,
        ) if root.is_dir() else []
        return {"modules": specs, "folders": folders}

    def topic_retag(self, *, node_ids: Iterable[str], expected_hashes: Mapping[str, str],
                    add_topics: Iterable[str] = (), remove_topics: Iterable[str] = ()) -> dict:
        selected_ids = _ids(node_ids, "node_ids")
        additions = _ids(add_topics, "add_topics")
        removals = set(_ids(remove_topics, "remove_topics"))
        if not (additions or removals) or removals.intersection(additions):
            raise WriteError("invalid_arguments", "Specify topics to add or remove. Keep the two lists disjoint.")
        lookups = set(selected_ids) | set(additions)

        def plan(documents: Mapping[str, MemoryDocument]) -> dict:
            _require_layer(documents, selected_ids, "L_detail")
            _require_layer(documents, additions, "L_topic")
            changes = {}
            for node_id in selected_ids:
                kept = [topic for topic in documents[node_id].topics if topic not in removals]
                changes[node_id] = {"topics": list(dict.fromkeys((*kept, *additions)))}
            return changes

        return self.writer.plan_batch_frontmatter(
            lookups, plan, expected_hashes=expected_hashes, review=self.review,
        )

    def topic_group(self, *, topic_ids: Iterable[str], group: str, expected_hashes: Mapping[str, str]) -> dict:
        if not isinstance(group, str):
            raise WriteError("invalid_arguments", "group must be a string")
        selected_ids = set(_ids(topic_ids, "topic_ids"))

        def plan(documents: Mapping[str, MemoryDocument]) -> dict:
            _require_layer(documents, selected_ids, "L_topic")
            return {topic_id: {"group": group} for topic_id in selected_ids}

        return self.writer.plan_batch_frontmatter(
            selected_ids, plan, expected_hashes=expected_hashes, review=self.review,
        )

    def topic_merge(self, *, source_topic: str, target_topic: str, expected_hashes: Mapping[str, str]) -> dict:
        topic_ids = set(_ids((source_topic, target_topic), "source_topic and target_topic"))
        if len(topic_ids) != 2:
            raise WriteError("invalid_arguments", "Source and target must be different topic drawers")

        def plan(documents: Mapping[str, MemoryDocument]) -> dict:
            _require_layer(documents, topic_ids, "L_topic")
            changes = {
                source_topic: {"status": "archived"},
                target_topic: {"succeeds_topic": list(dict.fromkeys((*documents[target_topic].succeeds_topic, source_topic)))},
            }
            for child_id in documents.keys() - topic_ids:
                topics = (target_topic if topic == source_topic else topic for topic in documents[child_id].topics)
                changes[child_id] = {"topics": list(dict.fromkeys(topics))}
            return changes

        return self.writer.plan_batch_frontmatter(topic_ids, plan, expected_hashes=expected_hashes, review=self.review,
                                                   merge_source=source_topic)

    def dream_finish(self, *, processed: dict[str, str] | None = None, guide_version: str | None = None) -> dict:
        """Only mark the exact versions the host actually processed."""
        if not processed:
            raise WriteError("invalid_arguments", "Provide processed with the final content_hash of each reviewed memory.")
        if not guide_version:
            raise WriteError("invalid_arguments", "Pass skill.version from dream_digest as guide_version.")
        versions = processed
        ids = set(_ids(versions, "processed"))
        with self.writer.locked_documents(ids) as docs:
            changed = sorted(i for i in ids if i not in docs or docs[i].content_hash != versions[i])
            if changed:
                raise WriteError("conflict", "Re-read changed memories before finishing Dreaming", ids=changed)
            day = self.writer.today().isoformat()
            with closing(self.writer.indexer.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if not dreaming.known(db, guide_version):
                    raise WriteError("invalid_arguments", "Unknown guide_version. Use skill.version from this run.")
                db.execute("INSERT INTO dream_finishes(guide_version, processed) VALUES (?, ?)",
                           (guide_version, json.dumps(versions, ensure_ascii=False)))
                db.executemany("INSERT INTO dream_processed VALUES (?, ?) ON CONFLICT(node_id) "
                               "DO UPDATE SET content_hash=excluded.content_hash", versions.items())
                db.execute("INSERT INTO meta_state VALUES ('last_dream_day', ?) "
                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (day,))
                _advance(db, "dream_revision")
        return {"last_day": day, "days_ago": 0, "processed": len(ids)}

    def progress(self, db):
        row = db.execute("SELECT value FROM meta_state WHERE key='last_dream_day'").fetchone()
        last = date.fromisoformat(row[0]) if row else None
        pending = db.execute("SELECT count(*) FROM nodes n LEFT JOIN dream_processed d USING(node_id) "
                             "WHERE d.content_hash IS NOT n.content_hash").fetchone()[0]
        return dict(last_day=last.isoformat() if last else None,
                    days_ago=(self.writer.today()-last).days if last else None, pending=pending)

    def dream_digest(self, *, recent_rounds: int | None = None) -> dict:
        self.writer.reconcile()
        with self.writer.read_snapshot() as db:
            nodes, mounts = _index_view(db)
            pending = [
                dict(id=i, title=nodes[i].title, layer=nodes[i].layer)
                for i, in db.execute("SELECT n.node_id FROM nodes n LEFT JOIN dream_processed d USING(node_id) "
                                     "WHERE d.content_hash IS NOT n.content_hash ORDER BY n.updated_date DESC,n.node_id")
            ]
            result = dict(skill=dreaming.current(db), progress=self.progress(db), pending=pending,
                          briefing=self.briefing.footprint(db),
                          audit=_audit_snapshot(db, self.writer.indexer, nodes, mounts))
            if recent_rounds:
                result["recent_rounds"] = _recent_rounds(db, recent_rounds)
            skill = result["skill"]
            archived = dreaming.known(db, skill["version"])
        # A bundled guide may change before this host calls dream_finish.
        # Keep the exact text we are returning, without advancing review progress.
        if not archived:
            with self.writer.store.lock(), closing(self.writer.indexer.connect()) as db, db:
                dreaming.remember(db, skill["text"])
        return result

    def inspect_library(self) -> dict:
        self.writer.reconcile()
        with self.writer.read_snapshot() as db:
            return {"audit": _audit_snapshot(db, self.writer.indexer, *_index_view(db))}

    def audit(self, *, tx_id: str | None = None) -> dict:
        if tx_id is not None:
            return {"transaction": self.writer.transaction_status(tx_id)}
        self.writer.reconcile()
        with self.writer.read_snapshot() as connection:
            nodes, mounts = _index_view(connection)
            result = _audit_snapshot(connection, self.writer.indexer, nodes, mounts)
        result["git"] = _git_status(self.writer.root)
        return result


def _recent_rounds(db, limit: int) -> list[dict]:
    """Group marked writes, independently of which hashes were later reviewed."""
    rounds = {}
    for row in history.records(db):  # newest first, including the effect of undoing an undo
        info = row["info"]
        key = info.get("round_id")
        if not key or row["state"] != "committed" or not info.get("item_id"):
            continue
        if key not in rounds and len(rounds) >= limit:
            continue
        if not any(f["before"] != f["after"] for f in row["files"]):
            continue
        group = rounds.setdefault(key, dict(round_id=key, last_change_at=row["time"], items={}))
        item = group["items"].setdefault(info["item_id"], dict(
            item_id=info["item_id"], last_reason=info.get("reason", ""), node_ids=set(),
            transactions=0, undone=0,
        ))
        item["node_ids"].update(node for node, _ in info.get("documents", ()))
        item["transactions"] += 1
        item["undone"] += int(row["undone"])
    for group in rounds.values():
        items = group["items"] = list(group["items"].values())
        group["changed_count"] = len({node for item in items for node in item["node_ids"]})
        for item in items:
            item["node_ids"] = sorted(item["node_ids"])
    return list(rounds.values())


def _index_view(connection: sqlite3.Connection) -> tuple[dict[str, _Node], dict[str, set[str]]]:
    nodes = {key: _Node(key, title, layer) for key, title, layer in connection.execute(
        "SELECT node_id, title, layer FROM nodes ORDER BY node_id"
    )}
    mounts = defaultdict(set)
    for topic_id, child_id in connection.execute("SELECT topic_id, child_id FROM node_topics"):
        mounts[topic_id].add(child_id)
    return nodes, mounts


def _audit_snapshot(connection: sqlite3.Connection, indexer, nodes: dict[str, _Node], mounts: dict[str, set[str]]) -> dict:
    dangling_topics, virtual_topics, attached = [], [], set()
    titles = defaultdict(list)
    for node in nodes.values():
        if node.layer == "L_topic":
            titles[node.title].append(node.id)
    for topic_id, children in sorted(mounts.items()):
        node = nodes.get(topic_id)
        if not node or node.layer != "L_topic":
            virtual_topics.append({"id": topic_id, "child_ids": sorted(children)})
            if topic_id in titles:
                virtual_topics[-1]["matching_title_ids"] = sorted(titles[topic_id])
            dangling_topics.extend({"child_id": child_id, "topic_id": topic_id} for child_id in sorted(children))
        else:
            attached.update(children)
    relations = connection.execute(
        "SELECT src_id, dst_id, rel_type FROM node_relations ORDER BY src_id, dst_id, rel_type"
    ).fetchall()
    evolution = EvolutionGraph.from_index(connection)
    update_origins = sorted({target for _, target, kind in relations if kind == "updates" and target in nodes})
    branches = []
    for node_id in update_origins:
        details = evolution.describe(node_id)["evolution"]
        if "branching" in details["warnings"]:
            branches.append({"id": node_id, "latest_candidates": details["latest_candidates"]})
    return {
        "missing_fields": [{"id": i, "fields": json.loads(fields)} for i, fields in connection.execute(
            "SELECT node_id, fields FROM missing_fields JOIN nodes USING(node_id) ORDER BY node_id")],
        "long_note_tokens": LONG_NOTE_TOKENS,
        "long_notes": [{"id": i, "tokens": (size+2)//3} for i,size in connection.execute(
            "SELECT node_id,file_size FROM nodes WHERE file_size>? ORDER BY file_size DESC,node_id",
            (LONG_NOTE_TOKENS*3,))],
        "virtual_topics": virtual_topics,
        "dangling_topics": dangling_topics,
        "orphan_details": sorted(node_id for node_id, node in nodes.items() if node.layer == "L_detail"
                                 and node_id not in attached),
        "dangling_relations": [{"src_id": source, "dst_id": target, "rel_type": kind}
                               for source, target, kind in relations if target not in nodes],
        "self_relations": [{"node_id": source, "rel_type": kind} for source, target, kind in relations
                           if source == target and kind in {"extends", "derives", "caused_by", "succeeds_topic"}],
        "unresolved_wikilinks": [dict(node_id=source, target=target, reason=reason)
                                 for source, _, target, reason in indexer.unresolved_wikilinks(connection)],
        "missing_note_refs": [{"node_id": node_id, "path": path} for node_id, path in connection.execute(
            "SELECT node_id, vault_rel_path FROM vault_refs WHERE NOT exists_in_vault ORDER BY node_id, vault_rel_path"
        )],
        "index_issues": [{"rel_path": path, "code": code, "detail": detail} for path, code, detail in connection.execute(
            "SELECT rel_path, code, detail FROM index_issues ORDER BY rel_path, code, detail"
        )],
        "evolution_branches": branches,
        "evolution_cycles": [list(cycle) for cycle in evolution.cycles],
        "recovery_transactions": [{"tx_id": tx_id, "state": state} for tx_id, state in connection.execute(
            "SELECT tx_id, state FROM mutation_log WHERE state <> 'committed' ORDER BY rowid"
        )],
    }


def _git_status(root: Path) -> dict:
    try:
        if not independent(root):
            return {"available": False, "entries": []}
        raw = _git(root, "status", "--porcelain=v1", "-z", "--ignore-submodules=all", "--", ".")
    except (OSError, subprocess.SubprocessError, UnicodeError, RuntimeError):
        return {"available": False, "entries": []}
    fields = iter(filter(None, raw.decode("utf-8", errors="replace").split("\0")))
    entries = []
    for field in fields:
        status = field[:2]
        entry = {"status": status, "path": field[3:]}
        if "R" in status or "C" in status:
            entry["previous_path"] = next(fields, "")
        entries.append(entry)
    return {"available": True, "entries": entries}
