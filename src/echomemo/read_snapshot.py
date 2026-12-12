"""Read a memory node and its visible relationships from an index snapshot."""

from collections.abc import Mapping
from dataclasses import asdict
import json
import sqlite3

from .errors import WriteError
from .evolution import EvolutionGraph, add_supplements
from .modules import ModuleRegistry
from .relations import RELATION_FIELDS
from .scorer import direct_links, load_memory_rows, load_topic_links, related_cards, topic_info


def read_snapshot(connection: sqlite3.Connection, modules: ModuleRegistry, node_id: str,
                  section_idx: int | None, section: str | None) -> dict:
    if section_idx is not None and section is not None:
        raise WriteError("invalid_section_selector", "Choose one section selector")
    cursor = connection.execute("""
        SELECT node_id AS id, rel_path, layer, folder, topic_group AS "group", module_type, status, pinned,
               title, raw_date AS date, anchor_date, updated_date AS updated, summary, snapshot,
               importance, content_hash, keywords_json, glossary_json, headings_json, body_markdown AS body
        FROM nodes WHERE node_id=?
    """, (node_id,))
    cursor.row_factory = sqlite3.Row
    row = cursor.fetchone()
    if row is None:
        raise WriteError("not_found", "The memory node was not found", id=node_id)
    value = dict(row)
    value["keywords"] = json.loads(value.pop("keywords_json"))
    value["glossary_terms"] = json.loads(value.pop("glossary_json"))
    value["sections"] = json.loads(value.pop("headings_json"))
    if section_idx is not None or section is not None:
        value["body"], value["selected_section_idx"] = _read_section(connection, node_id, section_idx, section, value["body"])
    parents, _ = load_topic_links(connection, [node_id])
    edges = connection.execute(
        "SELECT src_id, dst_id, rel_type FROM node_relations WHERE src_id=? OR dst_id=? ORDER BY src_id, dst_id",
        (node_id, node_id),
    ).fetchall()
    related = {i for src, dst, _ in edges for i in (src, dst)}
    nodes = load_memory_rows(connection, related | set(parents[node_id]))
    value["topics"] = [asdict(topic_info(topic_id, nodes, connection, modules))
                       for topic_id in parents[node_id]]
    if value["layer"] == "L_topic":
        value["children"] = [
            dict(id=i, title=title, folder=folder, status=status, pinned=pinned)
            for i, title, folder, status, pinned in connection.execute(
                "SELECT node_id,title,folder,status,pinned FROM nodes JOIN node_topics ON node_id=child_id "
                "WHERE topic_id=? ORDER BY node_id", (node_id,))
        ]
    value["note_refs"] = [
        {"path": path, "exists": None if exists is None else bool(exists)}
        for path, exists in connection.execute(
            "SELECT vault_rel_path, exists_in_vault FROM vault_refs WHERE node_id=? ORDER BY vault_rel_path",
            (node_id,),
        )
    ]
    # Duplicate issues belong to the other paths, never to the displayed file.
    warning_rows = connection.execute("""
        SELECT code, detail FROM index_issues WHERE rel_path=?
        UNION ALL
        SELECT code, rel_path FROM index_issues WHERE code='duplicate_id' AND detail=?
        ORDER BY code, detail
    """, (value["rel_path"], node_id)).fetchall()
    value["warnings"] = list(dict.fromkeys(code for code, _ in warning_rows))
    value["warning_details"] = [{"code": code, "detail": detail} for code, detail in warning_rows]
    links = direct_links(edges, {node_id}).get(node_id, {})
    cards = related_cards(links, {
        i: dict(title=nodes[i].title, status=nodes[i].status, summary=nodes[i].summary)
        for i in links if i in nodes
    })
    if cards:
        value["related"] = cards
    value.update(_relations(edges, node_id, nodes))
    value.update(EvolutionGraph.following(connection, [node_id]).describe(node_id))
    add_supplements(connection, value, [value])
    return value


def _read_section(connection: sqlite3.Connection, node_id: str, section_idx: int | None,
                  section: str | None, body: str) -> tuple[str, int]:
    column, selector = ("section_idx", section_idx) if section_idx is not None else ("heading_title", section)
    matches = connection.execute(
        f"SELECT section_idx, start_offset, end_offset FROM node_sections WHERE node_id=? AND {column}=? ORDER BY section_idx",
        (node_id, selector),
    ).fetchall()
    if not matches:
        raise WriteError("section_not_found", "The requested section was not found", id=node_id)
    if len(matches) > 1:
        raise WriteError("ambiguous_section", "More than one section has that title. Use section_idx instead", id=node_id,
                         section_indices=[match[0] for match in matches])
    index, start, end = matches[0]
    return body[start:end], index


def _relations(edges, node_id: str, nodes: Mapping) -> dict[str, list[dict]]:
    relations: dict[str, list[dict]] = {name: [] for names in RELATION_FIELDS.values() for name in names}

    def entry(related_id: str) -> dict:
        node = nodes.get(related_id)
        return {"id": related_id, "title": node.title if node else "", "date": node.date if node else "",
                "exists": node is not None}

    for source, target, kind in edges:
        outgoing, incoming = RELATION_FIELDS[kind]
        if source == node_id:
            relations[outgoing].append(entry(target))
        if target == node_id:
            relations[incoming].append(entry(source))
    return relations
