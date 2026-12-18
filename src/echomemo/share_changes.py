"""Check how a pending source mutation changes the union of its sharing grants."""

from dataclasses import replace
import json
import sqlite3

from .config import ConfigError, profile_config_path
from .errors import IndexErrorState, WriteError
from .recovery import LibraryStateError, changed_memory_paths, existing_library_id
from .share_scope import Member, Role, grant_members, indexed_nodes, pairing_key, profile_names, resolve_role, topic_children
from .share_store import ShareStore


NEWLY_READABLE = "新增可读"
_BINDING_ERRORS = (ConfigError, IndexErrorState, LibraryStateError, OSError, WriteError, sqlite3.Error)


def _member(doc):
    return Member(doc.id, doc.layer, doc.topics, folder=doc.folder)


def _visible(coverage, rules):
    return set().union(*(coverage[grant.id] for grant in rules))


def _is_topic(member):
    return member is not None and member.layer == "L_topic"


class SharingImpact:
    """Reuse the locked source snapshot and grants throughout one preview or commit."""

    def __init__(self, indexer, current_db, *, changing=()):
        self.rules = []
        config = indexer.config
        if config.environment != "profiles":
            return
        self.home = config.path.parent.parent.parent
        if config.path != profile_config_path(self.home, "profiles", config.profile):
            return
        _, grants = ShareStore(self.home).read(initialize=False)
        own = [grant for grant in grants if grant.owner == config.profile]
        if not own:
            return
        library = existing_library_id(config.memory.memory_dir, config.role_key)
        self.owner = Role(config, library, pairing_key(config, library))
        self.rules = [grant for grant in own if grant.owner_key == self.owner.key]
        if not self.rules:
            return

        self.targets = {grant.node_id for grant in self.rules if grant.node_id}
        # The watcher can lag behind a hand edit. Check the exact files that can
        # change this grant and use directory metadata for unrelated documents.
        try:
            if current_db is None:
                with indexer.snapshot() as db:
                    paths = set(changed_memory_paths(indexer.root, db))
                    paths.update(p for p, in db.execute(
                        "SELECT rel_path FROM nodes WHERE node_id IN (SELECT value FROM json_each(?))",
                        (json.dumps(sorted(self.targets.union(changing))),),
                    ))
                if paths:
                    indexer.reconcile(paths, force_hash=True)
                with indexer.snapshot() as db:
                    self.before = indexed_nodes(db)
            else:
                self.before = indexed_nodes(current_db)
        except (IndexErrorState, OSError, sqlite3.Error) as error:
            raise WriteError("sharing_unavailable", "无法核对当前分享范围，请检查库后重试。") from error
        self.children = topic_children(self.before)
        self.public = tuple(grant for grant in self.rules if grant.recipient == "*")
        names = {grant.recipient for grant in self.rules if grant.recipient != "*"}
        if self.public:
            names.update(profile_names(self.home))
        self.audiences = {name: tuple(grant for grant in self.rules if grant.addresses(name))
                          for name in sorted(names)}

    def _coverage(self, nodes, candidates):
        # Keep the grant targets for activation checks. Unchanged members outside the
        # candidate set cannot affect visibility because topic rules never recurse.
        relevant = {node: nodes[node] for node in (candidates | self.targets) if node in nodes}
        children = topic_children(relevant)
        coverage = {}
        for grant in self.rules:
            try:
                coverage[grant.id] = grant_members(relevant, children, grant) & candidates
            except WriteError as error:
                if error.code != "missing_target":
                    raise
                coverage[grant.id] = set()
        return coverage

    def _state(self, changes, created, removed, replacements, expected_hashes):
        after = self.before.copy()
        affected = set(changes) | set(replacements)
        titles = {node: doc.title for node, doc in replacements.items() if doc is not None}
        if removed is not None:
            after.pop(removed, None)
            affected.add(removed)
        if created is not None:
            if created.id in self.before:
                raise WriteError("conflict", "The node ID is already in use", id=created.id)
            after[created.id] = _member(created)
            affected.add(created.id)
            titles[created.id] = created.title
        for node, patch in changes.items():
            original = self.before.get(node)
            if original is None:
                raise WriteError("conflict", "成员已变化，请重新预览。")
            if expected_hashes is not None and original.content_hash != expected_hashes[node]:
                raise WriteError("conflict", "原文已变化，请重新读取后核对分享范围。", id=node,
                                 current_hash=original.content_hash)
            if "topics" in patch:
                after[node] = replace(original, topics=tuple(patch["topics"]))
        for node, doc in replacements.items():
            if doc is None:
                after.pop(node, None)
            else:
                after[node] = _member(doc)
        # A missing or temporarily unreadable topic suspends its grants. Joining it
        # now would silently expose the new member as soon as the topic reappears.
        suspended = {g.node_id for g in self.rules if g.scope == "topic" and not _is_topic(after.get(g.node_id))}
        if suspended:
            for node in affected:
                current = after.get(node)
                previous = self.before.get(node)
                if current and suspended.intersection(current.topics).difference(previous.topics if previous else ()):
                    raise WriteError("conflict", "要加入的共享主题暂不可用，请先恢复主题并核对共享范围，或撤销相应授权。")
        candidates = set(affected)
        for node in affected & self.targets:
            if _is_topic(after.get(node)) != _is_topic(self.before.get(node)):
                candidates.update(self.children.get(node, ()))
        return after, affected, candidates, titles

    @staticmethod
    def _paths(rules):
        # Two grants for one name may be bound to different library identities.
        keys = {grant.recipient_key for grant in rules} | {"*"}
        return {key: tuple(grant for grant in rules if grant.recipient_key in ("*", key)) for key in keys}

    def effects(self, changes, created=None, *, expected_hashes=None, removed=None, replacements=None):
        if not self.rules:
            return []
        after, affected, candidates, titles = self._state(changes, created, removed, replacements or {}, expected_hashes)
        old = self._coverage(self.before, candidates)
        new = self._coverage(after, candidates)

        def rows(name, rules):
            previous, current = _visible(old, rules), _visible(new, rules)
            for effect, ids in ((NEWLY_READABLE, current - previous), ("失去访问", previous - current),
                                ("仍可读", current & previous & affected)):
                for node in sorted(ids):
                    title = titles[node] if node in titles else self.before[node].title
                    yield dict(recipient=name, effect=effect, id=node, title=title)

        effects = []
        for name, rules in self.audiences.items():
            if not any(old[grant.id] or new[grant.id] for grant in rules):
                continue
            error = None
            try:
                recipient = resolve_role(self.home, name)
            except _BINDING_ERRORS as exc:
                error = exc
                recipient = None
            current_key = recipient.key if recipient and recipient.library_id != self.owner.library_id else None
            by_key = self._paths(rules)
            for key, bound in by_key.items():
                if key in ("*", current_key):
                    continue
                named = tuple(grant for grant in bound if grant.recipient_key == key)
                grown = _visible(new, named) - _visible(old, bound)
                if grown:
                    raise WriteError("binding_unavailable", f"{name} 的原分享可能新增可读记忆。请先恢复该角色、"
                                     "核对分享绑定或撤销相应授权。") from error
            if current_key is not None:
                effects.extend(rows(name, by_key.get(current_key, by_key["*"])))
            elif recipient is None:
                effects.extend(rows(name, by_key["*"]))
        if self.public:
            effects.extend(rows("未来角色", self.public))
        return effects

    def check_prefixes(self, replacements):
        """Do not publish access in a recoverable prefix that the final plan does not allow."""
        if not self.rules or len(replacements) < 2:
            return
        final, _, _, _ = self._state({}, None, None, replacements, None)
        after = self.before.copy()
        changed = set()
        for node, doc in list(replacements.items())[:-1]:
            candidates = {node}
            if node in self.targets and _is_topic(after.get(node)) != _is_topic(doc):
                candidates.update(self.children.get(node, ()))
                candidates.update(changed)
            changed.add(node)
            if doc is None:
                after.pop(node, None)
            else:
                after[node] = _member(doc)
            old = self._coverage(self.before, candidates)
            new = self._coverage(after, candidates)
            allowed = self._coverage(final, candidates)
            # A different grant can be revoked while the journal is pending. Neither
            # that grant nor the recipient's current availability can make a prefix safe.
            for grant in self.rules:
                interim = new[grant.id]
                if ((interim - old[grant.id]) | (interim & changed)) - allowed[grant.id]:
                    raise WriteError("conflict", "分步恢复可能扩大共享，请先核对授权或分项处理。")


def sharing_effects(indexer, changes, created=None, *, expected_hashes=None, removed=None, current_db=None, replacements=None):
    """Compare coverage under the source library lock held by the caller."""
    if not (changes or created is not None or removed is not None or replacements):
        return []
    impact = SharingImpact(indexer, current_db, changing=changes)
    return impact.effects(changes, created, expected_hashes=expected_hashes, removed=removed, replacements=replacements)
