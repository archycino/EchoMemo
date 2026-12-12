"""Local owner controls. Never register these operations as Agent tools."""

from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from .errors import WriteError
from .indexer import Indexer
from .modules import load_modules
from .recovery import library_lock
from .share_scope import Scope, digest, indexed_nodes, read_nodes, resolve_role
from .share_store import Grant, ShareStore


_WARNINGS = [
    "原文可能包含私人摘录、姓名和链接文字。共享不会自动脱敏。",
    "同库复用编号会沿用分享。后续更新也会开放。整库包括未来节点，主题包括今后直接挂入的详细记忆。",
    "撤销一项授权后，其他覆盖同一节点的授权仍然有效。已经交付的内容无法收回。",
]


class Sharing:
    def __init__(self, home: Path, *, state_dir: Path | None = None):
        self.home = Path(home).resolve()
        self.store = ShareStore(self.home, state_dir=state_dir)

    def list_grants(self) -> dict:
        # Saved intent can be inspected and revoked even if a role no longer exists.
        version, grants = self.store.read()
        return {"version": version, "grants": [g.description() for g in grants]}

    @contextmanager
    def _review(self, owner: str, recipient: str, *, action: Literal["effective", "preview", "grant"]):
        # One library lock only. The recipient contributes identity, never content.
        # Grant publication uses the ledger's own compare-and-swap under this lock.
        source = resolve_role(self.home, owner)
        with library_lock(source.config.memory.memory_dir):
            target = resolve_role(self.home, recipient)
            if source.library_id == target.library_id:
                raise WriteError("invalid_pair", "Choose two distinct libraries.")
            version, grants = self.store.read()
            relevant = tuple(g for g in grants if g.owner == owner and g.addresses(recipient))
            # With no direct grants there is no reason to open any memory text.
            nodes = {}
            if relevant or action != "effective":
                nodes = read_nodes(source, include_text=action == "preview")
            scope = Scope(source, target, nodes, relevant)
            if (resolve_role(self.home, owner) != source or resolve_role(self.home, recipient) != target
                    or self.store.read()[0] != version):
                raise WriteError("conflict", "The pairing or grants changed. Review again.")
            yield version, scope

    def effective(self, owner: str, recipient: str) -> dict:
        with self._review(owner, recipient, action="effective") as (version, scope):
            nodes = [{**scope.nodes[n].summary(), "grant_ids": sorted(scope.reasons[n])}
                     for n in sorted(scope.reasons)]
            return {"version": version, "owner": owner, "recipient": recipient,
                    "nodes": nodes, "grants": scope.revocation_effects(), "suspended": scope.suspended}

    @staticmethod
    def _proposal(version: str, current: Scope, scope: str, node_id: str) -> dict:
        members = current.select(scope, node_id)
        nodes = [{**current.nodes[n].summary(),
                  "prior_grant_ids": sorted(current.reasons.get(n, ()))}
                 for n in sorted(members)]
        proposal = {"version": version, "owner": current.owner.config.profile,
                    "recipient": current.recipient.config.profile, "scope": scope, "node_id": node_id,
                    "nodes": nodes, "warnings": list(_WARNINGS)}
        # Bind approval to the entire reviewed set, including the content hashes.
        proposal["preview_token"] = digest([proposal, current.owner.key, current.recipient.key])
        # The summary includes the hash of the exact Markdown bytes. Only the
        # human preview needs to hold and display the text itself.
        for item in nodes:
            if (text := current.nodes[item["id"]].markdown) is not None:
                node = current.nodes[item["id"]]
                item.update(markdown=text, archived=node.archived, topic_count=len(node.topics))
        return proposal

    def preview(self, owner: str, recipient: str, scope: str, node_id: str = "") -> dict:
        with self._review(owner, recipient, action="preview") as (version, current):
            return self._proposal(version, current, scope, node_id)

    def grant(self, owner: str, recipient: str, scope: str, node_id: str = "", *,
              expected: str, preview_token: str) -> dict:
        with self._review(owner, recipient, action="grant") as (version, current):
            proposal = self._proposal(version, current, scope, node_id)
            if version != expected or proposal["preview_token"] != preview_token:
                raise WriteError("conflict", "The preview is stale. Review the current text and scope again.")
            grant = Grant(id=uuid4().hex, owner=owner, owner_key=current.owner.key,
                          recipient=recipient, recipient_key=current.recipient.key,
                          scope=scope, node_id=node_id)
            # Readers use the index, which can still contain text removed before the review.
            config = current.owner.config
            index = Indexer(config, load_modules(config), existing=True)
            index.reconcile(force_hash=True)
            with index.snapshot() as db:
                nodes = indexed_nodes(db)
            readable = Scope(current.owner, current.recipient, nodes, (grant,)).reasons
            approved = {item["id"]: item["content_hash"] for item in proposal["nodes"]}
            if approved != {key: nodes[key].content_hash for key in readable}:
                raise WriteError("conflict", "The preview is stale. Review the current text and scope again.")
            return {"version": self.store.add(grant, expected), "grant_id": grant.id}

    def revoke(self, grant_id: str, *, expected: str) -> dict:
        return {"version": self.store.revoke(grant_id, expected)}

    def reset(self, *, expected: str) -> dict:
        return {"version": self.store.reset(expected)}

    def export(self, path: Path) -> dict:
        self.store.export(path)
        return {"path": str(path)}
