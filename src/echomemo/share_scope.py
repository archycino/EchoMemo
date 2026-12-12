"""Resolve direct grants from current Markdown. No recursion, index writes or usage events."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import os
from pathlib import Path

from .config import Config, load_config, profile_config_path
from .errors import WriteError
from .markdown import parse_markdown
from .modules import load_modules
from .recovery import checked_file, existing_library_id, iter_memory_paths, readonly_library_database
from .share_store import Grant


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Role:
    config: Config
    library_id: str
    key: str


def future_recipient(owner: Role) -> Role:
    """Represent a future recipient that matches public rules only."""
    return replace(owner, config=replace(owner.config, profile="*"), key="*")


def resolve_role(home: Path, name: str) -> Role:
    path = profile_config_path(home, "profiles", name)
    config = load_config(path, use_environment=False)
    if config.environment != "profiles" or config.profile != name or config.path != path:
        raise WriteError("invalid_role", "Expected an exact profile name under HOME/profiles.")
    library_id = existing_library_id(config.memory.memory_dir, config.role_key)
    return Role(config, library_id, pairing_key(config, library_id))


def pairing_key(config: Config, library_id: str) -> str:
    return digest([os.path.normcase(str(config.path)), library_id])


@dataclass(frozen=True, slots=True)
class Member:
    id: str
    layer: str
    topics: tuple[str, ...]
    folder: str = field(default="", kw_only=True)


@dataclass(frozen=True, slots=True)
class Node(Member):
    title: str
    content_hash: str
    relative: str

    markdown: str | None
    archived: bool = False

    def summary(self) -> dict:
        return {"id": self.id, "layer": self.layer, "title": self.title, "content_hash": self.content_hash}


def _read_file(path: Path) -> bytes:
    return path.read_bytes()


def read_nodes(role: Role, *, include_text: bool) -> dict[str, Node]:
    """Management previews use the original text. Confirmation recomputes its digest."""
    config = role.config
    modules = load_modules(config)
    root = config.memory.memory_dir
    with readonly_library_database(config.data_dir / "index.sqlite") as db:
        if db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone():
            raise WriteError("recovery_pending", "Recover the source library before reviewing access.")
    nodes = {}
    for relative in sorted(iter_memory_paths(root)):
        raw = _read_file(checked_file(root, relative))
        doc = parse_markdown(raw, relative, modules, folder_policy=config.folder_policy(relative.split("/")[0]))
        if doc.id in nodes:
            raise WriteError("duplicate_id", f"Resolve duplicate source ID {doc.id!r} before sharing.")
        nodes[doc.id] = Node(doc.id, doc.layer, doc.topics, doc.title, doc.content_hash,
                             relative, raw.decode("utf-8") if include_text else None, doc.status == "archived", folder=doc.folder)
    return nodes


def indexed_nodes(db) -> dict[str, Node]:
    """Use one index snapshot for membership and labels. Never fetch bodies here."""
    if (db.execute("SELECT 1 FROM mutation_log WHERE state='prepared' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM index_issues WHERE code='duplicate_id' LIMIT 1").fetchone()):
        raise WriteError("conflict", "索引有待恢复的写入或重复编号，请先处理后刷新。")
    topics = defaultdict(list)
    for child, parent in db.execute("SELECT child_id,topic_id FROM node_topics ORDER BY sort_order"):
        topics[child].append(parent)
    return {i: Node(i, layer, tuple(topics[i]), title, checksum, path, None, status == "archived", folder=folder)
            for i, path, layer, title, status, folder, checksum in db.execute(
                "SELECT node_id,rel_path,layer,title,status,folder,content_hash FROM nodes")}


def topic_children(nodes):
    children = defaultdict(set)
    for node in nodes.values():
        if node.layer == "L_detail":
            for topic in node.topics:
                children[topic].add(node.id)
    return children


def select_members(nodes, children, scope, node_id):
    if scope == "library" and not node_id:
        return set(nodes)
    if scope not in {"topic", "detail"} or not node_id:
        raise WriteError("invalid_scope", "Choose library, or specify one topic or detail ID.")
    node = nodes.get(node_id)
    if node is None or node.layer != f"L_{scope}":
        raise WriteError("missing_target", "The requested node is absent or has a different layer.")
    members = {node.id}
    if scope == "topic":
        members.update(children.get(node.id, ()))
    return members


def grant_members(nodes, children, grant):
    members = select_members(nodes, children, grant.scope, grant.node_id)
    members.difference_update(grant.except_nodes)
    for topic in grant.except_topics:
        members.discard(topic)
        members.difference_update(children.get(topic, ()))
    if grant.except_layers or grant.except_folders:
        members = {i for i in members if nodes[i].layer not in grant.except_layers
                   and nodes[i].folder not in grant.except_folders}
    return members


class Scope:
    """Compute the union and preserve every independent reason a node remains visible."""

    def __init__(self, owner: Role, recipient: Role, nodes: dict[str, Member], grants, *, children=None):
        self.owner = owner
        self.recipient = recipient
        self.nodes = nodes
        self.children = topic_children(nodes) if children is None else children
        self.reasons = defaultdict(list)
        self.suspended = []
        self.active: list[tuple[Grant, set[str]]] = []
        for grant in grants:
            if grant.owner != owner.config.profile or not grant.addresses(recipient.config.profile):
                continue
            try:
                if grant.owner_key != owner.key or grant.recipient_key not in ("*", recipient.key):
                    raise WriteError("pair_changed", "Review the library pairing again.")
                members = grant_members(nodes, self.children, grant)
            except WriteError as error:
                self.suspended.append({"id": grant.id, "reason": error.code})
                continue
            self.active.append((grant, members))
            for member in members:
                self.reasons[member].append(grant.id)

    def revocation_effects(self) -> list[dict]:
        """Explain which nodes would disappear if this one grant were removed now."""
        effects = []
        for grant, members in self.active:
            lost, retained = [], []
            for member in sorted(members):
                if len(self.reasons[member]) == 1:
                    lost.append(member)
                else:
                    retained.append(member)
            effects.append({"id": grant.id, "scope": grant.scope, "node_id": grant.node_id,
                            "loses_if_revoked": lost, "retained_if_revoked": retained})
        return effects

    def select(self, scope: str, node_id: str) -> set[str]:
        return select_members(self.nodes, self.children, scope, node_id)

def profile_names(home: Path) -> list[str]:
    """Public rules follow initialized siblings, including roles outside this listener."""
    return sorted(p.name for p in (home / "profiles").iterdir()
                  if (p / ".echomemo-initialized").is_file() and (p / "config.toml").is_file())
