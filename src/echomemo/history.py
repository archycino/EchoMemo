"""Private history. Undo is a fresh, version-checked write through the ordinary journal."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from difflib import unified_diff

from .errors import WriteError
from .models import MarkdownError, MemoryDocument
from .recovery import FileMutation, TrashMove, content_hash, existing_library_id, read_bytes
from .relations import WRITTEN_RELATIONS
from .share_changes import SharingImpact
from .share_scope import digest
from .trash import _plan_move, _plan_restore

origin = ContextVar("change_origin", default=None)


@contextmanager
def recording(actor, **fields):
    token = origin.set(dict(actor=actor, **fields))
    try:
        yield
    finally:
        origin.reset(token)


def change_context():
    info = origin.get() or {}
    return {key: info[key] for key in ("round_id", "item_id", "reason", "evidence") if key in info}


def original(db, key):
    if key is None:
        return None
    row = db.execute("SELECT raw FROM originals WHERE hash=?", (key,)).fetchone()
    if not row or content_hash(row[0]) != key:
        raise WriteError("conflict", "历史原件缺失或校验失败，请核对备份。")
    return row[0]


def _text(raw):
    return None if raw is None else raw.decode("utf-8-sig")


def records(db):
    result = []
    files_by_tx = {}
    for tx, path, before, after, entry in db.execute(
            "SELECT tx_id,path,before_hash,after_hash,bin_action FROM change_files ORDER BY rowid"):
        files_by_tx.setdefault(tx, []).append(dict(path=path, before=before, after=after,
                                                   entry=json.loads(entry) if entry else None))
    undone = set()
    for tx, time, info, seen, state in db.execute("""
        SELECT h.tx_id,recorded,info,reviewed,state FROM change_history h
        JOIN mutation_log USING(tx_id) ORDER BY seq DESC"""):
        meta = json.loads(info)
        files = files_by_tx.get(tx, [])
        result.append(dict(tx=tx, time=time+"Z", info=meta, reviewed=bool(seen), state=state,
                           undone=tx in undone, files=files))
        if state == "committed" and tx not in undone:
            undone.update(meta.get("undo", []))
    return result


def listing(w):
    with w.read_snapshot() as db:
        return records(db)


def summary(w):
    return [dict(r, files=[f["path"] for f in r["files"]]) for r in listing(w)]


def difference(old, new):
    return "\n".join(unified_diff((old or "").splitlines(), (new or "").splitlines(),
                                     fromfile="改前", tofile="改后", lineterm=""))


def select(rows, tx, whole=False):
    row = next((r for r in rows if r["tx"] == tx), None)
    if not row:
        raise WriteError("conflict", "本库没有这条历史。")
    info = row["info"]
    group, item = info.get("round_id"), info.get("item_id")
    if not group or (not whole and not item):
        return [row]
    return [r for r in rows if r["info"].get("round_id") == group
            and (whole or r["info"].get("item_id") == item)]


def detail(w, tx):
    with w.read_snapshot(keep_lock=True) as db:
        rows = select(records(db), tx)
        for row in rows:
            applied = set(w.store.status(row["tx"])["applied"])
            for f in row["files"]:
                f.update(old=_text(original(db, f["before"])), new=_text(original(db, f["after"])),
                         current=_text(read_bytes(w.root, f["path"])), applied=f["path"] in applied)
                f["diff"] = difference(f["old"], f["new"])
        return rows


def mark(w, tx, versions, reviewed):
    with w._change(), closing(w.store.connect()) as db:
        if [r["tx"] for r in select(records(db), tx)] != versions:
            raise WriteError("conflict", "事项已变化，请重新查看。")
        db.execute("BEGIN IMMEDIATE")
        db.executemany("UPDATE change_history SET reviewed=? WHERE tx_id=?", [(reviewed,t) for t in versions])
        db.commit()
    return {"ok": True}


def _components(db, rows):
    # Keep a multi-call item together. Shared paths also need one reverse timeline.
    groups = []
    touched = {node for row in rows for node, _ in row["info"].get("documents", [])}
    related = {}
    if len(rows) > 1:
        for source, target in db.execute("SELECT child_id,topic_id FROM node_topics UNION ALL "
                                         "SELECT src_id,dst_id FROM node_relations"):
            if source in touched and target in touched:
                related.setdefault(source, set()).add(target)
    for r in rows:
        keys = {("path", f["path"].casefold()) for f in r["files"]}
        for node, _ in r["info"].get("documents", []):
            keys.add(("node", node))
            keys.update(("node", other) for other in related.get(node, ()))
        # After removal the live index no longer contains the mount.
        for f in r["files"]:
            for parent in (f["entry"] or {}).get("parents", []):
                if parent in touched:
                    keys.add(("node", parent))
        if item := r["info"].get("item_id"):
            keys.add(("item", item))
        ids = {r["tx"]}
        for other, members in groups[:]:
            if keys & other:
                keys |= other
                ids |= members
                groups.remove((other, members))
        groups.append((keys, ids))
    for _, ids in groups:
        yield [r for r in rows if r["tx"] in ids]


def _check_later_writes(timeline, selected):
    # Equal bytes alone do not identify a later deliberate return to the
    # same wording. Ignore paired reversals, but respect other later writes.
    later = set()
    for row in timeline:
        paths = {f["path"] for f in row["files"] if f["before"] != f["after"]}
        if row["tx"] in selected:
            if overlap := later & paths:
                raise WriteError("conflict", "另有后续写入，保留现文。请核对 " + "、".join(sorted(overlap)))
        elif not row["undone"] and not row["info"].get("undo") and row["state"] == "committed":
            later.update(paths)


@dataclass(frozen=True)
class UndoFile:
    old: MemoryDocument | None
    doc: MemoryDocument | None
    mutation: FileMutation | TrashMove
    action: dict | None
    view: dict
    required_topics: tuple[str, ...]

    @property
    def node(self):
        return (self.old or self.doc).id


def _inverse(w, db, rows):
    targets, latest = {}, {}
    for row in rows:
        if row["state"] != "committed":
            raise WriteError("conflict", "有未完整提交的操作，请逐篇核对。")
        for f in row["files"]:
            path = f["path"]
            before, after = original(db, f["before"]), original(db, f["after"])
            if path not in latest:
                latest[path] = (read_bytes(w.root, path), f["entry"])
                targets[path] = latest[path][0]
            if targets[path] != after:
                raise WriteError("conflict", f"{path} 后来又改过或中间另有修改，保留现文。")
            targets[path] = before
    files = []
    nodes = set()
    for path, target in targets.items():
        current, entry = latest[path]
        if target == current:
            continue
        old = w._parse(current, path) if current is not None else None
        doc = w._parse(target, path) if target is not None else None
        node = (old or doc).id
        if node in nodes or (doc and doc.id != node):
            raise WriteError("conflict", "编号或路径变化，请人工核对。")
        nodes.add(node)
        if old and doc and w._find({node}, current_db=db).get(node, (None,))[0] != path:
            raise WriteError("conflict", "原位置已改变。")
        action = None
        required_topics = ()
        if target is None:
            action, _, change = _plan_move(w, db, node, content_hash(current), "撤回写入", None, "变更审查",
                                           check_dependencies=False)
            if change.rel_path != path:
                raise WriteError("conflict", "原位置已改变。")
        elif current is None:
            if not entry or entry.get("action") != "trash":
                raise WriteError("conflict", "找不到对应回收记录。")
            saved, _, restored = _plan_restore(w, db, entry["entry_id"], entry["content_hash"], check_dependencies=False)
            if restored.rel_path != path:
                raise WriteError("conflict", "回收位置已变化。")
            change = FileMutation(path, None, target)
            action = dict(action="trash_restore", entry_id=entry["entry_id"])
            required_topics = tuple(saved.get("parents", ()))
        else:
            change = FileMutation(path, content_hash(current), target)
        old_text, new_text = _text(current), _text(target)
        view = dict(path=path, id=node, current=old_text, target=new_text, diff=difference(old_text, new_text),
                    before=content_hash(current), after=content_hash(target),
                    pinned=doc.pinned if doc else None, topics=list(doc.topics) if doc else [])
        files.append(UndoFile(old, doc, change, action, view, required_topics))
    return files


def _outgoing(doc):
    relations = {(kind, target) for kind in WRITTEN_RELATIONS for target in getattr(doc, kind)}
    if doc.layer == "L_detail":
        relations.update(("主题挂载", parent) for parent in doc.topics)
    return relations


class UndoGraph:
    def __init__(self, indexer, db):
        self.indexer = indexer
        self.nodes = {node: (path, title, layer) for node, path, title, layer in db.execute(
            "SELECT node_id,rel_path,title,layer FROM nodes")}
        self.edges = list(db.execute("SELECT src_id,rel_type,dst_id FROM node_relations WHERE rel_type!='wikilink' "
                                     "UNION ALL SELECT child_id,'主题挂载',topic_id FROM node_topics"))
        self.wiki_before = set(db.execute("SELECT src_id,dst_id FROM node_relations WHERE rel_type='wikilink'"))
        self.links = {node: tuple(json.loads(raw)) for node, raw in db.execute("SELECT * FROM node_link_inputs")}
        self.bin = {node: (entry["rel_path"], entry["title"], None) for node, raw in db.execute(
            "SELECT node_id,metadata FROM trash_entries WHERE restored_by IS NULL") if (entry := json.loads(raw))}

    def _resolver(self, nodes):
        return self.indexer.wikilink_resolver((node, path, title) for node, (path, title, _) in nodes.items())

    def check(self, files):
        """Overlay the accepted documents before inspecting either endpoint of a reference."""
        moves = {node: self.nodes[node] for node, edit in files.items() if edit.doc is None}
        restored_or_changed = {node: edit.doc for node, edit in files.items() if edit.doc is not None}
        remaining = self.nodes | {node: (doc.rel_path, doc.title, doc.layer) for node, doc in restored_or_changed.items()}
        for node in moves:
            del remaining[node]
        links = {node: wiki for node, wiki in self.links.items() if node not in files}
        links.update({node: doc.wikilinks for node, doc in restored_or_changed.items() if doc.wikilinks})
        edges = [(source, kind, target) for source, kind, target in self.edges if source not in files]
        edges.extend((source, kind, target) for source, doc in restored_or_changed.items()
                     for kind, target in _outgoing(doc))

        if links:
            # Resolve surviving inputs with proposed names. Keep the outgoing names of moved
            # documents visible for this check so a link cannot disappear merely by deleting its target.
            resolve = self._resolver(remaining | moves)
            resolve_previous = self._resolver(self.nodes) if moves else None
            missing = {node: entry for node, entry in self.bin.items() if node not in remaining}
            resolve_missing = self._resolver(remaining | missing) if missing else None
            for source, wiki in links.items():
                for link in wiki:
                    target = resolve(link)
                    if target is None and resolve_missing and source in files and link not in self.links.get(source, ()):
                        target = resolve_missing(link)
                    if target is not None:
                        edges.append((source, "wikilink", target))
                    if resolve_previous and link in self.links.get(source, ()):
                        previous = resolve_previous(link)
                        if previous in moves:
                            edges.append((source, "wikilink", previous))

        previous_edges = {source: _outgoing(edit.old) for source, edit in files.items() if edit.old is not None}
        required, referenced = {}, {}
        dependencies = {}
        for source, kind, target in sorted(set(edges)):
            if target in moves:
                referenced.setdefault(target, f"{target} 仍被 {source} 引用（{kind}），请核对引用后再撤回。")
                continue
            if source not in restored_or_changed:
                continue
            previous = files[source].old
            existing = ((source, target) in self.wiki_before if kind == "wikilink"
                        else (kind, target) in previous_edges.get(source, ()))
            if target in remaining and target != source:
                dependencies.setdefault(source, set()).add(target)
            if existing:
                continue
            if kind == "主题挂载" and target in files[source].required_topics and (
                    target not in remaining or remaining[target][2] != "L_topic"):
                required.setdefault(source, f"{source} 仍需原主题 {target}，请一起找回或先核对挂载。")
            elif target not in remaining and target in self.bin:
                required.setdefault(source, f"{source} 仍需 {target}（{kind}），请一起找回或先核对引用。")
            elif kind == "succeeds_topic" and (target == source or target not in remaining
                                               or remaining[target][2] != "L_topic"):
                required.setdefault(source, f"{source} 仍需另一篇主题 {target}（{kind}），请先核对。")
            elif kind == "updates" and source == target and previous is not None:
                required.setdefault(source, f"{source} 的 updates 指向自身，请先核对。")
        return required or referenced, dependencies


def _ordered_files(files, dependencies):
    # Restore targets before their referrers. A mutually referring set is checked together.
    restored = {node: edit for node, edit in files.items() if edit.old is None}
    ordered, seen = [], set()
    for node in restored:
        pending = [(node, False)]
        while pending:
            current, ready = pending.pop()
            if ready:
                ordered.append(restored[current])
            elif current not in seen:
                seen.add(current)
                pending.append((current, True))
                pending.extend((target, False) for target in sorted(dependencies.get(current, set()) & restored.keys(),
                                                                     reverse=True))
    ordered.extend(edit for edit in files.values() if edit.old is not None and edit.doc is not None)
    ordered.extend(sorted((edit for edit in files.values() if edit.doc is None),
                          key=lambda edit: edit.old.layer == "L_topic"))
    return ordered


def _dependencies(w, db, groups, blocked):
    owners, files = {}, {}
    for ids, edits in groups.items():
        for edit in edits:
            if edit.node in files:
                raise WriteError("conflict", "同编号涉及多个位置，请逐项核对。")
            files[edit.node] = edit
            owners[edit.node] = ids
    if not any(edit.old is None or edit.doc is None or _outgoing(edit.old) != _outgoing(edit.doc)
               or edit.old.wikilinks != edit.doc.wikilinks for edit in files.values()):
        return list(files.values())

    graph = UndoGraph(w.indexer, db)
    excluded = {}
    while True:
        errors, dependencies = graph.check(files)
        if not errors:
            break
        for node, reason in errors.items():
            ids = owners[node]
            if ids not in excluded:
                excluded[ids] = reason
                for edit in groups[ids]:
                    del files[edit.node]

    # A rejected plan can itself have supplied the only blocking reference.
    # Recheck excluded groups against the remaining plan before reporting them.
    while excluded:
        initial_count = len(excluded)
        for ids in list(excluded):
            edits = {edit.node: edit for edit in groups[ids]}
            errors, trial_dependencies = graph.check(files | edits)
            if not errors:
                files.update(edits)
                dependencies = trial_dependencies
                del excluded[ids]
            else:
                excluded[ids] = next((reason for node, reason in errors.items() if node in edits),
                                     next(iter(errors.values())))
        if len(excluded) == initial_count:
            break
    for ids, reason in excluded.items():
        del groups[ids]
        blocked.append(dict(ids=list(ids), reason=reason))
    return _ordered_files({node: files[node] for node in owners if node in files}, dependencies)


def undo(w, tx, *, whole=False, token=None, request_id=None):
    """Preview by default. A confirmation is valid only for the same locked plan."""
    stamp = digest(["undo", tx, whole, token])
    with w._change():
        if token is not None and request_id:
            if receipt := w.store.receipt(request_id):
                if receipt[0] != stamp:
                    raise WriteError("conflict", "请求号已用于其他操作。")
                return receipt[1]
            if w.store.failed_request(request_id):
                raise WriteError("conflict", "上次执行有冲突，请重新核对。")
        w.indexer.reconcile(force_hash=True)
        with w.indexer.snapshot() as db:
            timeline = records(db)
            rows = select(timeline, tx, whole)
            groups, blocked = {}, []
            for group in _components(db, [r for r in rows if not r["undone"]]):
                ids = tuple(r["tx"] for r in group)
                try:
                    edits = _inverse(w, db, group)
                    _check_later_writes(timeline, set(ids))
                    if not edits:
                        raise WriteError("conflict", "没有需要写回的差异。")
                except (WriteError, MarkdownError) as exc:
                    blocked.append(dict(ids=list(ids), reason=str(exc)))
                    continue
                groups[ids] = edits
            ordered = _dependencies(w, db, groups, blocked)
            changes = [edit.mutation for edit in ordered]
            actions = {edit.mutation.rel_path: edit.action for edit in ordered if edit.action}
            docs = {edit.node: edit.doc for edit in ordered}
            files = [edit.view for edit in ordered]
            accepted = [tx for ids in groups for tx in ids]
            effects = []
            if docs:
                sharing = SharingImpact(w.indexer, db)
                effects = sharing.effects({}, replacements=docs)
                sharing.check_prefixes(docs)
        plan = dict(accepted=accepted, blocked=blocked, files=files, effects=effects,
                    versions=[r["tx"] for r in rows])
        library = existing_library_id(w.root, w.config.role_key)
        confirmation = digest([library, tx, whole, plan])
        if token is None:
            return dict(plan, token=confirmation)
        if token != confirmation or not changes:
            raise WriteError("conflict", "范围、原文或分享影响已变化，或没有可撤回内容。请重新预览。")
        return w._conclude(changes, dict(ok=True, accepted=accepted, blocked=blocked, effects=effects),
                           bin_actions=actions, history=dict(actor="变更审查", undo=accepted, reason="撤回"),
                           request_id=request_id, request_hash=stamp)
