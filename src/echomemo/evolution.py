"""Trace updates and topic succession separately within one visible source."""

from collections.abc import Iterable
import json
import sqlite3


def _finish_order(graph: dict[str, set[str]]) -> list[str]:
    order = []
    seen = set()
    for root in graph:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(graph[root]))]
        while stack:
            node, neighbors = stack[-1]
            neighbor = next(neighbors, None)
            if neighbor is None:
                order.append(node)
                stack.pop()
            elif neighbor not in seen:
                seen.add(neighbor)
                stack.append((neighbor, iter(graph[neighbor])))
    return order


class EvolutionGraph:
    """Compute reachability between strongly connected groups in one index snapshot."""

    def __init__(self, nodes: dict[str, tuple[str, str, str]], updates: Iterable[tuple[str, str]]):
        self._nodes = nodes
        self._newer: dict[str, set[str]] = {node: set() for node in nodes}
        older: dict[str, set[str]] = {node: set() for node in nodes}
        for old, new in updates:
            if old in nodes and new in nodes:
                self._newer[old].add(new)
                older[new].add(old)

        memberships: dict[str, int] = {}
        components: list[set[str]] = []
        for root in reversed(_finish_order(self._newer)):
            if root in memberships:
                continue
            component = len(components)
            members = {root}
            memberships[root] = component
            pending = [root]
            while pending:
                for node in older[pending.pop()]:
                    if node not in memberships:
                        memberships[node] = component
                        members.add(node)
                        pending.append(node)
            components.append(members)

        self._memberships = memberships
        self._components = components
        self._cyclic = {
            group for group, members in enumerate(components)
            if len(members) > 1 or any(node in self._newer[node] for node in members)
        }
        self._following = [set() for _ in components]
        for old, newer in self._newer.items():
            group = memberships[old]
            self._following[group].update(memberships[node] for node in newer if memberships[node] != group)
        self._reachable: dict[int, set[int]] = {}

    @classmethod
    def from_index(cls, connection: sqlite3.Connection) -> "EvolutionGraph":
        nodes = {
            node_id: (title, raw_date, anchor_date)
            for node_id, title, raw_date, anchor_date in connection.execute(
                "SELECT node_id, title, raw_date, anchor_date FROM nodes"
            )
        }
        updates = connection.execute("SELECT dst_id, src_id FROM node_relations WHERE rel_type='updates'")
        return cls(nodes, updates)

    @classmethod
    def following(cls, db, seeds, kind="updates"):
        """Only newer nodes reachable from the requested IDs can affect their descriptions."""
        edges = db.execute("""
            WITH RECURSIVE chain(id) AS (
                SELECT value FROM json_each(?)
                UNION
                SELECT src_id FROM node_relations JOIN chain ON dst_id=id WHERE rel_type=?2
            )
            SELECT dst_id, src_id FROM node_relations JOIN chain ON dst_id=id WHERE rel_type=?2
        """, (json.dumps(list(seeds)), kind)).fetchall()
        if not edges:
            return cls({}, ())
        ids = {i for edge in edges for i in edge}
        nodes = {i: (title, raw, anchor) for i, title, raw, anchor, layer in db.execute(
            "SELECT node_id,title,raw_date,anchor_date,layer FROM nodes WHERE node_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),)) if kind != "succeeds_topic" or layer == "L_topic"}
        return cls(nodes, edges)

    @property
    def cycles(self) -> tuple[tuple[str, ...], ...]:
        return tuple(sorted(tuple(sorted(self._components[group])) for group in self._cyclic))

    def visible(self, allowed: set[str] | None) -> "EvolutionGraph":
        """Restrict delivery paths without changing the graph used for ranking."""
        if allowed is None or all(i in allowed for i in self._nodes):
            return self
        nodes = {i: row for i, row in self._nodes.items() if i in allowed}
        return EvolutionGraph(nodes, ((i, j) for i in nodes for j in self._newer[i]))

    def _after(self, group: int) -> set[int]:
        if group not in self._reachable:
            following = set()
            pending = list(self._following[group])
            while pending:
                next_group = pending.pop()
                if next_group not in following:
                    following.add(next_group)
                    if next_group in self._reachable:
                        following.update(self._reachable[next_group])
                    else:
                        pending.extend(self._following[next_group])
            self._reachable[group] = following
        return self._reachable[group]

    def later(self, node_id: str) -> frozenset[str]:
        if node_id not in self._memberships:
            return frozenset()
        group = self._memberships[node_id]
        return frozenset(node for target in self._after(group) for node in self._components[target])

    def _entries(self, node_ids: Iterable[str]) -> list[dict[str, str]]:
        ordered = sorted(node_ids)
        ordered.sort(key=lambda node: self._nodes[node][2], reverse=True)
        return [dict(id=node, title=self._nodes[node][0], date=self._nodes[node][1]) for node in ordered]

    def destinations(self, node_id: str, *, update=False):
        warnings = []
        newest: list[dict[str, str]] = []
        direct: list[dict[str, str]] = []
        if node_id in self._memberships:
            group = self._memberships[node_id]
            reachable = self._after(group)
            terminals = {target for target in reachable if not self._following[target]}
            direct = self._entries(node for node in self._newer[node_id] if self._memberships[node] != group)
            newest = self._entries(node for target in terminals - self._cyclic for node in self._components[target])
            if update and reachable:
                warnings.append("partial_update")
            if len(terminals) > 1:
                warnings.append("branching")
            if group in self._cyclic or self._cyclic & reachable:
                warnings.append("cycle")
        return direct, newest, warnings

    def describe(self, node_id: str) -> dict:
        direct, newest, warnings = self.destinations(node_id, update=True)
        return {"superseded_by": direct, "evolution": {"latest_candidates": newest, "warnings": warnings}}


def add_supplements(db: sqlite3.Connection, result: dict, entries: list[dict], allowed=None) -> None:
    """Follow updates and topic succession separately, sharing previews within a page."""
    if not entries:
        return
    present = {entry["id"] for entry in entries}
    topics = [entry["id"] for entry in entries if entry["layer"] == "L_topic"]
    routes = EvolutionGraph.following(db, topics, "succeeds_topic").visible(allowed) if topics else None
    # Read results only expose parent navigation on the wire, not their summaries.
    overviews = result.get("topic_overviews", ())
    present.update(t["id"] for t in overviews if not t["is_virtual"])
    present.update(card["id"] for entry in entries for card in entry.get("related", ()) if "summary" in card)
    links: dict[str, list[dict]] = {}
    for entry in entries:
        origin = entry["id"]
        direct = {row["id"] for row in entry["superseded_by"]}
        for row in entry["evolution"]["latest_candidates"]:
            target = row["id"]
            # A direct link already gives the route, but search links lack summaries.
            if target not in direct or target not in present:
                links.setdefault(target, []).append(dict(via=origin, reason="latest_update"))
        if routes and entry["layer"] == "L_topic":
            _, destinations, warnings = routes.destinations(origin)
            if warnings:
                entry["topic_warnings"] = warnings
            for row in destinations:
                links.setdefault(row["id"], []).append(dict(via=origin, reason="topic_successor"))

    if not links:
        return
    # Keep every route readable by ID even when a wide fork exceeds the preview budget.
    missing = [i for i in links if i not in present]
    previews = {}
    if missing:
        for i, title, status, raw_date, summary in db.execute(
            "SELECT node_id,title,status,raw_date,substr(summary,1,161) FROM nodes "
            "WHERE node_id IN (SELECT value FROM json_each(?))", (json.dumps(missing[:8]),)
        ):
            previews[i] = dict(title=title, status=status, summary=summary if len(summary) <= 160 else summary[:159] + "…")
            if raw_date:
                previews[i]["date"] = raw_date
    result["supplements"] = [
        dict(id=i, links=paths, **({} if i in present else previews.get(i, {"summary_omitted": True})))
        for i, paths in links.items()
    ]
