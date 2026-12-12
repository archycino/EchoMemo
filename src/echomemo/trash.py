"""Explicit local recovery operations. Ordinary reads never consult the bin."""
from datetime import datetime
import json
from uuid import uuid4

from .errors import WriteError
from .markdown import original_body
from .recovery import FileMutation, TrashMove, content_hash, read_bytes, trash_path
from .share_changes import NEWLY_READABLE, sharing_effects
from .share_scope import digest


def _entry(db, entry_id):
    row = db.execute("SELECT metadata,restored_by FROM trash_entries WHERE entry_id=?", (entry_id,)).fetchone()
    if not row or row[1]:
        raise WriteError("conflict", "这篇已恢复。" if row else "本库没有这条回收记录。")
    return json.loads(row[0])


def _original(writer, entry):
    path = trash_path(writer.root, entry["entry_id"])
    raw = path.read_bytes() if path.is_file() else None
    if raw is None or content_hash(raw) != entry["content_hash"]:
        raise WriteError("conflict", f"原件缺失或内容已变化，请核对备份和 {path}")
    return raw


def _plan_move(w, db, node_id, expected_hash, reason, successor, actor, *, check_dependencies=True):
    found = w._find({node_id} | ({successor} if successor else set()), current_db=db)
    if node_id not in found:
        raise WriteError("conflict", "本库找不到这篇记忆，请刷新。")
    path, raw, doc = found[node_id]
    w._matches(content_hash(raw), expected_hash, node_id)
    if successor and (successor == node_id or successor not in found):
        raise WriteError("conflict", "请指定另一篇仍在本库的承接篇。")
    if db.execute("SELECT 1 FROM trash_entries WHERE node_id=? AND restored_by IS NULL",
                  (node_id,)).fetchone():
        raise WriteError("conflict", "回收站已有同编号原件，请先核对。")
    if check_dependencies:
        children = [r[0] for r in db.execute("SELECT child_id FROM node_topics WHERE topic_id=?", (node_id,))]
        if children:
            raise WriteError("conflict", "请先转移或解除主题挂载：" + "、".join(children[:12]))
    links = [list(r) for r in db.execute(
        "SELECT src_id,rel_type,dst_id FROM node_relations WHERE src_id=? OR dst_id=? ORDER BY 1,2,3",
        (node_id, node_id))]
    parents = [r[0] for r in db.execute("""
        SELECT n.node_id FROM nodes n JOIN node_topics t ON t.topic_id=n.node_id
        WHERE t.child_id=? AND n.layer='L_topic'""", (node_id,))]
    entry = dict(parents=parents, action="trash", entry_id=uuid4().hex, id=node_id, title=doc.title, rel_path=path,
                 content_hash=expected_hash, topics=list(doc.topics), pinned=doc.pinned, relations=links,
                 reason=reason.strip() or "移入回收站", successor=successor, actor=actor,
                 time=datetime.now(w.config.memory.timezone).isoformat(timespec="seconds"))
    change = TrashMove(path, expected_hash)
    return entry, doc, change


def _plan_restore(w, db, entry_id, expected_hash, *, check_dependencies=True):
    entry = _entry(db, entry_id)
    node_id, path = entry["id"], entry["rel_path"]
    w._matches(entry["content_hash"], expected_hash, node_id)
    raw = _original(w, entry)
    doc = w._parse(raw, path)
    if doc.id != node_id or w._find({node_id}, current_db=db) or read_bytes(w.root, path) is not None:
        raise WriteError("conflict", f"编号或原位置 {path} 已被占用或变化。请先核对，两份原文均保留。")
    if check_dependencies:
        for parent in entry.get("parents", []):
            if not db.execute("SELECT 1 FROM nodes WHERE node_id=? AND layer='L_topic'", (parent,)).fetchone():
                raise WriteError("conflict", f"请先找回原主题 {parent}，再恢复这篇记忆。")
    change = FileMutation(path, None, raw)
    return entry, doc, change


class TrashActions:
    def trash_list(self, *, query="", offset=0):
        with self.writer.read_snapshot() as db:
            db.create_function("matches_trash", 1, lambda s: query.casefold() in s.casefold())
            rows = db.execute("""SELECT metadata FROM trash_entries WHERE restored_by IS NULL
                AND (matches_trash(node_id) OR matches_trash(json_extract(metadata,'$.title')))
                ORDER BY rowid DESC LIMIT 41 OFFSET ?""", (offset,)).fetchall()
        keys = ("entry_id", "id", "title", "time", "actor", "reason", "content_hash")
        return dict(entries=[{k: v for k, v in json.loads(row[0]).items() if k in keys} for row in rows[:40]],
                    next_offset=offset+40 if len(rows)>40 else None)

    def trash_read(self, *, entry_id, offset=0):
        with self.writer.read_snapshot() as db:
            entry = _entry(db, entry_id)
            text = _original(self.writer, entry).decode("utf-8-sig")
        end = offset + 12000
        return dict(**entry, markdown=text[offset:end], next_offset=end if end < len(text) else None)

    def trash_document(self, entry_id):
        # The local reader displays the complete article. Only MCP needs text pages.
        with self.writer.read_snapshot() as db:
            entry = _entry(db, entry_id)
            raw = _original(self.writer, entry)
        return dict(**entry, markdown=raw.decode("utf-8-sig"), body=original_body(raw))

    def trash(self, *, node_id, expected_hash, reason=None, successor=None, request_id=None):
        return self.change_trash("trash", expected_hash, node_id=node_id, reason=reason, successor=successor,
                                 request_id=request_id)

    def trash_restore(self, *, entry_id, expected_hash, request_id=None):
        return self.change_trash("trash_restore", expected_hash, entry_id=entry_id, request_id=request_id)

    def change_trash(self, action, expected_hash, *, node_id=None, entry_id=None, reason=None, successor=None,
                     request_id=None, panel=False, token=None):
        from .history import change_context, origin

        w = self.writer
        moving = action == "trash"
        history = dict(actor="工作台" if panel else "memory_manage", operation=action)
        history.update(origin.get() or {})
        context = change_context()
        if moving and reason is None:
            reason = context.get("reason")
            if reason is None and not panel:
                raise WriteError("invalid_arguments", "请提供移入回收站的理由。")
        request = dict(action=action, expected_hash=expected_hash, node_id=node_id, entry_id=entry_id,
                       reason=reason or "", successor=successor, change=context)
        stamp = digest(request)
        with w._change():
            if request_id:
                if receipt := w.store.receipt(request_id):
                    if receipt[0] != stamp:
                        raise WriteError("conflict", "请求编号已用于其他操作。")
                    return receipt[1]
                if failure := w.store.failed_request(request_id):
                    raise WriteError("conflict", "上次执行有冲突，请重新核对。", **failure)
            w.indexer.reconcile(force_hash=True)
            with w.indexer.snapshot() as db:
                if moving:
                    entry, doc, mutation = _plan_move(w, db, node_id, expected_hash, reason or "", successor,
                                                      history["actor"])
                    entry.update({key: context[key] for key in ("round_id", "item_id") if key in context})
                    history.setdefault("reason", entry["reason"])
                else:
                    entry, doc, mutation = _plan_restore(w, db, entry_id, expected_hash)
                node_id, path = entry["id"], entry["rel_path"]
                effects = sharing_effects(w.indexer, {}, None if moving else doc,
                                          removed=node_id if moving else None, current_db=db)
            plan = dict(id=node_id, title=doc.title, rel_path=path, content_hash=expected_hash, pinned=doc.pinned,
                        topics=list(doc.topics), relations=entry["relations"], effects=effects, successor=entry["successor"])
            confirmation = digest([action, entry_id, plan])
            if panel and token is None:
                return dict(plan, token=confirmation)
            if panel and token != confirmation:
                raise WriteError("conflict", "影响已变化，请重新预览。")
            if not panel and any(e["effect"] == NEWLY_READABLE for e in effects):
                raise WriteError("share_review_required", "会新增共享，请在工作台核对后确认。", effects=effects)
            result = dict(plan, ok=True, action=action, entry_id=entry["entry_id"])
            operation = entry if moving else dict(action=action, entry_id=entry_id)
            return w._conclude([mutation], result, bin_actions={path: operation}, history=history,
                               request_id=request_id, request_hash=stamp)
