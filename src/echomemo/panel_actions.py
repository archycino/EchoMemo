"""Local workbench actions. Review the same locked plan that the writer will publish."""
from contextlib import nullcontext
from dataclasses import asdict
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .config import DEFAULT_DETAIL_FOLDER, TOPIC_FOLDER
from .errors import WriteError
from .manage import MemoryManager
from .share_changes import sharing_effects
from .share_scope import digest
from .tokenizer import normalize_text


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Target(Input):
    library: str
    fingerprint: str


class Search(Target):
    text: str = Field(max_length=240)
    offset: int = Field(default=0, ge=0)


class Create(Target):
    request_id: str = Field(min_length=1)
    layer: Literal["L_topic", "L_detail"]
    title: str
    summary: str
    keywords: list[str]
    glossary_terms: list[str] = Field(default_factory=list)
    content: str
    node_id: str | None = None
    date: str | None = None
    folder: str = DEFAULT_DETAIL_FOLDER
    module: str = "general"
    group: str = ""
    topics: list[str] = Field(default_factory=list)
    token: str | None = None


class Organize(Target):
    action: Literal["retag", "merge", "group", "archive"]
    ids: list[str] = Field(min_length=1)
    unpin: bool = False
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)
    target: str = ""
    group: str = ""
    token: str | None = None


def catalog(service):
    data = service.manager.list_modules()
    folders = sorted(({DEFAULT_DETAIL_FOLDER, *data["folders"]} - {TOPIC_FOLDER}), key=str.casefold)
    return dict(folders=folders, modules=[
        dict(id=m["type_id"], label=m["label"], template="\n".join(m["template_sections"]))
        for m in data["modules"]])


def search(service, query):
    # Literal matches include archived notes, short Chinese terms and punctuation.
    # Keep bodies on the server. Only return a short matching passage per hit.
    terms = list(dict.fromkeys(query.text.casefold().split()))
    if not terms:
        return dict(hits=[], more=False)
    if len(terms) > 16:
        raise WriteError("invalid_arguments", "一次最多输入 16 个搜索词。")
    # Search inside the displayed names, including width variants, without
    # treating JSON delimiters or escaping as part of a name.
    needles = [normalize_text(term) for term in terms]

    def matches(glossary, keywords, *fields):
        text = "\n".join(fields).casefold()
        names = normalize_text("\n".join((*json.loads(keywords), *json.loads(glossary))))
        return all(term in text or needle in names for term, needle in zip(terms, needles))

    with service.writer.read_snapshot() as db:
        db.create_function("fold", 1, str.casefold, deterministic=True)
        db.create_function("matches", 7, matches, deterministic=True)
        rows = db.execute("""
            WITH page AS MATERIALIZED (
              SELECT node_id FROM nodes
              WHERE matches(glossary_json,keywords_json,title,node_id,rel_path,summary,body_markdown)
              ORDER BY (fold(node_id)=?) DESC, (instr(fold(title),?)>0) DESC, anchor_date DESC, node_id
              LIMIT 41 OFFSET ?
            )
            SELECT node_id, coalesce(nullif(summary,''),title), body_markdown, glossary_json
            FROM page JOIN nodes USING(node_id)
            ORDER BY (fold(node_id)=?) DESC, (instr(fold(title),?)>0) DESC, anchor_date DESC, node_id
        """, (query.text.strip().casefold(), terms[0], query.offset,
              query.text.strip().casefold(), terms[0])).fetchall()
    hits = []
    for node, summary, body, glossary in rows[:40]:
        text = " ".join(body.split())
        folded = text.casefold()
        pos = next((folded.index(t) for t in terms if t in folded), -1)
        start = max(0, pos - 18)
        if pos >= 0:
            excerpt = ("…" if start else "") + text[start:start+86]
        else:
            name = next((name for name in json.loads(glossary) if any(t in normalize_text(name) for t in needles)), "")
            excerpt = ("唤醒关键词 · " + name if name else summary)[:86]
        hits.append(dict(id=node, excerpt=excerpt))
    return dict(hits=hits, more=len(rows) > 40)


class ReviewNeeded(Exception):
    def __init__(self, preview):
        self.preview = preview


def check(request, rows, shares, hashes):
    preview = dict(rows=rows, shares=shares)
    token = digest([request.model_dump(exclude={"token"}), preview, hashes])
    if request.token != token:
        raise ReviewNeeded(dict(preview=preview, token=token, changed=request.token is not None))


def create(service, request):
    topic = request.layer == "L_topic"
    meta = dict(title=request.title, layer=request.layer, summary=request.summary.strip(), keywords=request.keywords)
    if request.glossary_terms:
        meta["glossary_terms"] = request.glossary_terms
    if request.date:
        meta["date"] = request.date
    if topic:
        if request.module not in service.modules.specs:
            raise WriteError("invalid_metadata", "主题类型已变化，请重新选择。")
        meta.update(module_type=request.module, group=request.group)
    else:
        meta.update(topics=list(dict.fromkeys(request.topics)))

    def review(doc):
        shares = sharing_effects(service.indexer, {}, doc)
        if shares or request.token:
            check(request, [dict(id=doc.id, title=doc.title, path=doc.rel_path, effect="新建")],
                  shares, {doc.id: doc.content_hash})

    try:
        return asdict(service.writer.create_reviewed(
            node_id=request.node_id, folder=TOPIC_FOLDER if topic else request.folder,
            content=request.content, request_id=request.request_id, metadata=meta, review=review))
    except ReviewNeeded as pending:
        return pending.preview


def organize(service, request):
    def review(documents, changes, *, current_db):
        # Avoid touching updated dates on already matching members in a mixed batch.
        proposed = changes
        changes = {key: patch for key, patch in proposed.items()
                   if any(getattr(documents[key], field) != (tuple(value) if isinstance(value, list) else value)
                          for field, value in patch.items())}
        with (nullcontext(current_db) if current_db is not None else service.indexer.snapshot()) as db:
            titles = dict(db.execute("SELECT node_id,title FROM nodes WHERE layer='L_topic'"))
        titles.update({key: doc.title for key, doc in documents.items() if doc.layer == "L_topic"})

        def labels(ids):
            return "、".join(f"{titles[key]}（{key}）" if key in titles else key for key in ids) or "未挂载"

        rows = []
        for key in sorted(proposed, key=lambda k: (k not in changes, k)):
            doc, patch = documents[key], proposed[key]
            pin_after = patch.get("pinned", doc.pinned)
            unpinned = doc.pinned != "false" and pin_after == "false"
            still_pinned = patch.get("status", doc.status) == "archived" and pin_after != "false"
            if key not in changes:
                effect = "保持原样"
            elif "topics" in patch:
                effect = labels(doc.topics) + " → " + labels(patch["topics"])
            elif "group" in patch:
                effect = (doc.group or "未分组") + " → " + (patch["group"] or "未分组")
            elif "succeeds_topic" in patch:
                effect = "目标主题 · 保留正文，承接来源主题"
            else:
                effect = "归档，保留原文" + ("，取消常驻" if unpinned else "")
            if still_pinned:
                effect += " · 归档后仍" + ("全文" if pin_after == "core" else "概要") + "常驻"
            if request.action == "archive" and key in changes and key not in request.ids:
                effect = "随主题归档（没有其他未归档主题） · " + effect
            # Keep the human-readable audit text, and expose exact differences for the panel.
            badges = []
            if "topics" in patch:
                for parent in doc.topics:
                    kind = "neutral" if parent in patch["topics"] else "remove"
                    badges.append((kind, titles.get(parent, parent)))
                for parent in patch["topics"]:
                    if parent not in doc.topics:
                        badges.append(("add", titles.get(parent, parent)))
                if not badges:
                    badges.append(("neutral", "未挂载"))
            elif "group" in patch:
                if key in changes:
                    badges.extend([("remove", doc.group or "未分组"), ("add", patch["group"] or "未分组")])
                else:
                    badges.append(("neutral", doc.group or "未分组"))
            elif "succeeds_topic" in patch:
                for parent in patch["succeeds_topic"]:
                    badges.append(("neutral" if parent in doc.succeeds_topic else "add", "承接自 " + titles.get(parent, parent)))
            else:
                if doc.status == "archived":
                    badges.append(("neutral", "已归档"))
                elif key not in changes:
                    badges.append(("neutral", "保留 · 仍有其他主题"))
                else:
                    badges.append(("archive", "随主题归档" if key not in request.ids else "归档"))
                if unpinned:
                    badges.append(("remove", "取消常驻"))
                badges.extend(("neutral", titles.get(parent, parent)) for parent in doc.topics)
            if still_pinned:
                badges.append(("warning" if key in changes else "neutral",
                               "仍全文常驻" if pin_after == "core" else "仍概要常驻"))
            rows.append(dict(id=key, title=doc.title, path=doc.rel_path, effect=effect,
                             layer=doc.layer, badges=badges, unchanged=key not in changes))
        hashes = {key: doc.content_hash for key, doc in documents.items()}
        shares = sharing_effects(service.indexer, proposed, expected_hashes=hashes, current_db=current_db)
        check(request, rows, shares, hashes)
        if not changes:
            raise WriteError("unchanged", "所选内容没有变化，无需写入。")
        return changes, {key: hashes[key] for key in changes}

    manager = MemoryManager(service.writer, review=review)
    try:
        if request.action == "archive":
            def plan(documents):
                if not set(request.ids).issubset(documents):
                    raise WriteError("not_found", "待归档的记忆已变化，请重新选择。")
                patch = {"status": "archived"}
                if request.unpin:
                    patch["pinned"] = "false"
                # Include retained members in the locked review, but never unpin or write them.
                selected = set(request.ids)
                with service.indexer.snapshot() as db:
                    remaining = {i for i, in db.execute(
                        "SELECT node_id FROM nodes WHERE layer='L_topic' AND status!='archived'")} - selected
                return {key: patch if key in selected or (
                    doc.status != "archived" and remaining.isdisjoint(doc.topics)) else {}
                        for key, doc in documents.items()}
            return service.writer.plan_batch_frontmatter(set(request.ids), plan, expected_hashes={}, review=review,
                                                         include_archive_members=True)
        if request.action == "merge":
            if len(request.ids) != 1:
                raise WriteError("invalid_arguments", "每次合并一个来源主题。")
            return manager.topic_merge(source_topic=request.ids[0], target_topic=request.target, expected_hashes={})
        if request.action == "group":
            return manager.topic_group(topic_ids=request.ids, group=request.group, expected_hashes={})
        if not (request.add or request.remove) or set(request.add) & set(request.remove):
            raise WriteError("invalid_arguments", "请分别选择要挂入或移出的主题。")
        return manager.topic_retag(node_ids=request.ids, add_topics=request.add, remove_topics=request.remove,
                                   expected_hashes={})
    except ReviewNeeded as pending:
        return pending.preview



def save_document(service, request):
    patch = request.changes.model_dump(exclude_none=True)

    def review(previous, document):
        if previous.layer == "L_topic" and previous.status != "archived" and document.status == "archived":
            raise WriteError("invalid_arguments", "请从整理页归档主题，以便核对一同归档的记忆。")
        if previous.topics == document.topics:
            return
        hashes = {previous.id: previous.content_hash}
        shares = sharing_effects(service.indexer, {document.id: {"topics": document.topics}}, expected_hashes=hashes)
        if shares or request.token:
            check(request, [], shares, hashes)

    try:
        return asdict(service.writer.update_reviewed(
            node_id=request.node, content=request.content, expected_hash=request.expected_hash,
            allow_shrink=request.allow_shrink, metadata=patch, review=review))
    except ReviewNeeded as pending:
        return pending.preview
