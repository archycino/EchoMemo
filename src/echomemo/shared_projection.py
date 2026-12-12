"""Restrict one read-only source connection to the selected memories."""

import sqlite3

from .lookup import browse
from .indexer import SnapshotIndex
from .read_snapshot import read_snapshot
from .scorer import Scorer


def restrict(connection: sqlite3.Connection, ids) -> None:
    # Temporary views apply the same scope to recall, sections and graph traversal.
    # FTS uses source statistics and filters through the visible nodes view.
    connection.execute("CREATE TEMP TABLE visible (id TEXT PRIMARY KEY)")
    connection.executemany("INSERT INTO visible VALUES (?)", ((i,) for i in ids))
    for table, condition in (
        ("nodes", "node_id IN visible"), ("exact_terms", "node_id IN visible"),
        ("node_sections", "node_id IN visible"),
        ("node_topics", "child_id IN visible AND topic_id IN visible AND EXISTS "
                        "(SELECT 1 FROM main.nodes WHERE node_id=topic_id AND layer='L_topic')"),
        ("node_relations", "src_id IN visible AND dst_id IN visible"),
        ("usage_events", "0"), ("vault_refs", "0"), ("index_issues", "0"),
    ):
        connection.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE {condition}")
    connection.execute("PRAGMA query_only=ON")


class SharedProjection:
    def __init__(self, indexer: SnapshotIndex, connection: sqlite3.Connection):
        self._indexer = indexer
        self._scorer = Scorer(indexer)
        self._connection = connection

    def browse(self, **kwargs):
        return browse(self._connection, **kwargs)

    def recall(self, **kwargs) -> dict:
        return self._scorer.recall(connection=self._connection, include_next_offset=True, **kwargs)

    def read(self, node_id: str, section_idx: int | None = None, section: str | None = None,
             *, include_wikilinks: bool = False) -> dict:
        result = read_snapshot(self._connection, self._scorer.modules, node_id, section_idx, section)
        if include_wikilinks:
            result["wiki_targets"] = self._indexer.wikilink_targets(self._connection, result)
        del result["rel_path"]
        return result
