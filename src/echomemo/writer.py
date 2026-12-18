"""Conflict-checked Markdown mutations and their recoverable publication."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
from typing import Callable

from .config import Config, DEFAULT_DETAIL_FOLDER, TOPIC_FOLDER, folder_layer, is_valid_path_component
from .errors import WriteError
from .markdown import (
    MarkdownError, append_body, normalize_pin_mode, parse_date_range, parse_markdown, patch_body, patch_frontmatter,
    render_markdown, replace_body,
)
from .models import Layer, MemoryDocument, PinMode
from .modules import LIFECYCLE_STATUSES, ModuleRegistry, load_modules
from .relations import WRITTEN_RELATIONS
from .recovery import (
    FileMutation, RecoveryPending, RecoveryStore, UnsafePath, checked_file, content_hash, read_bytes,
    fits_filename_limits, resolve_memory_spelling, unique_index_entry,
)
from .share_changes import NEWLY_READABLE, sharing_effects
from .tokenizer import normalize_text


LIST_FIELDS = {"topics", "keywords", "glossary_terms", "note_refs"} | WRITTEN_RELATIONS
META_FIELDS = LIST_FIELDS | {"title", "layer", "group", "module_type", "status", "pinned", "summary", "importance", "date"}
ARCHIVED_PIN_WARNING = "archived_still_pinned"
_MAX_NODE_ID_LENGTH = 128


@dataclass(frozen=True, slots=True)
class WriteResult:
    ok: bool
    id: str
    rel_path: str
    content_hash: str
    tx_id: str | None
    auto_filled: dict
    similar_hints: list[dict]
    warnings: list[str]
    layer: Layer
    folder: str
    pinned: PinMode
    unchanged: bool = False


def _metadata(updates: Mapping[str, object]) -> dict:
    if updates.keys() - META_FIELDS:
        raise WriteError("invalid_metadata", "One or more metadata fields are not writeable")
    values = {name: value for name, value in updates.items() if value is not None}
    for name in values.keys() & LIST_FIELDS:
        value = values[name]
        if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) for item in value):
            raise WriteError("invalid_metadata", f"{name} must be a list of strings")
        values[name] = list(value)
    if "importance" in values and type(values["importance"]) is not int:
        raise WriteError("invalid_metadata", "importance must be an integer")
    for name in values.keys() - LIST_FIELDS - {"pinned", "importance"}:
        if not isinstance(values[name], str):
            raise WriteError("invalid_metadata", f"{name} must be a string")
    if "status" in values and values["status"] not in LIFECYCLE_STATUSES:
        raise WriteError("invalid_metadata", "Invalid lifecycle status")
    if "layer" in values and values["layer"] not in {"L_topic", "L_detail"}:
        raise WriteError("invalid_metadata", "layer must be L_topic or L_detail")
    if "pinned" in values:
        mode = normalize_pin_mode(values["pinned"])
        if mode is None:
            raise WriteError("invalid_metadata", "pinned must be false, pinned, or core")
        values["pinned"] = False if mode == "false" else mode
    if "importance" in values and not 1 <= values["importance"] <= 5:
        raise WriteError("invalid_metadata", "importance must be an integer from 1 to 5")
    if "date" in values and not parse_date_range(values["date"])[0]:
        raise WriteError("invalid_metadata", "date must be a valid YYYY-MM-DD day or an ordered YYYY-MM-DD..YYYY-MM-DD range")
    return values


def _keyword_names(values):
    """Index spellings by the same identity used for exact lookup and briefing."""
    names = {}
    for value in values:
        if key := normalize_text(value):
            names.setdefault(key, value.strip())
    return names


def _normalize_keywords(metadata: dict, previous: MemoryDocument | None = None) -> dict:
    """Synchronize an explicit edit without migrating untouched imported headers."""
    edit_words = "keywords" in metadata
    edit_wake = "glossary_terms" in metadata
    if not (edit_words or edit_wake):
        return metadata

    old_words = previous.keywords if previous else ()
    old_wake = previous.glossary_terms if previous else ()
    words = _keyword_names(metadata.get("keywords", old_words))
    wake = _keyword_names(metadata.get("glossary_terms", old_wake))
    result = metadata.copy()
    if edit_wake:
        if not edit_words and previous:
            # Turning off a legacy wake-only name must leave it searchable.
            for key, name in _keyword_names(old_wake).items():
                words.setdefault(key, name)
        if words or (previous and not edit_words):
            # Do not fill a missing required create field or an explicitly empty list.
            for key, name in wake.items():
                words.setdefault(key, name)
    elif old_wake:
        original = _keyword_names(old_words)
        wake = {key: name for key, name in wake.items() if key in words or key not in original}

    if edit_words or list(words.values()) != list(old_words):
        result["keywords"] = list(words.values())
    selected = [words.get(key, name) for key, name in wake.items()]
    if tuple(selected) != old_wake:
        result["glossary_terms"] = selected
    else:
        result.pop("glossary_terms", None)
    return result


def _relation_targets(changes) -> dict[str, list[str]]:
    if changes is None:
        return {}
    if not isinstance(changes, Mapping) or not changes or changes.keys() - WRITTEN_RELATIONS:
        raise WriteError("invalid_arguments", "请按可写的关系类型提供目标 ID 列表。")
    targets = {}
    for kind, ids in changes.items():
        if (not isinstance(ids, (list, tuple)) or not ids
                or any(not isinstance(key, str) or not key.strip() for key in ids)):
            raise WriteError("invalid_arguments", f"{kind} 请提供非空的目标 ID 列表。")
        targets[kind] = [key.strip() for key in ids]
    return targets


def _require_content(doc, previous=None, *, touched=()):
    missing = set(doc.missing_fields)
    if previous is not None:
        missing -= set(previous.missing_fields) - set(touched)
    if missing:
        labels = {"summary": "摘要", "keywords": "关键词", "content": "正文"}
        raise WriteError("missing_fields", "请补全" + "、".join(labels[k] for k in labels if k in missing)
                         + "。正文不能只有标题。", fields=sorted(missing))


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _candidate_name(title: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title.strip()).rstrip(". ")[:120].rstrip(". ")
    if not is_valid_path_component(value):
        raise WriteError("invalid_path", "The title does not form a valid Markdown filename")
    return value


def _layout_metadata(layer: Layer, metadata: dict, warnings: tuple[str, ...] = ()) -> dict:
    if metadata.get("layer", layer) != layer:
        raise WriteError("layer_folder_mismatch", "The requested layer does not match the containing folder")
    if layer == "L_topic":
        nested = metadata.get("topics", "topic_nesting_forbidden" in warnings)
        if nested:
            raise WriteError("topic_nesting_forbidden", "An L_topic drawer cannot be attached to other drawers")
        return metadata
    if metadata.get("group", "").strip() or metadata.get("module_type", "").strip():
        raise WriteError("invalid_metadata", "Only topics in 00_Topics can have group or module_type")
    return {key: value for key, value in metadata.items() if key not in ("group", "module_type")}


def _fingerprint(payload: dict) -> str:
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Writer:
    """Apply changes through one shared filesystem and SQLite publication lock."""

    def __init__(self, config: Config, indexer=None, *, modules: ModuleRegistry | None = None,
                 today: Callable[[], date] | None = None, checkpoint=None):
        if indexer is None:
            from .indexer import Indexer

            modules = modules or load_modules(config)
            indexer = Indexer(config, modules)
        self.config = config
        self.root = config.memory.memory_dir.resolve()
        self.modules = modules or getattr(indexer, "modules", None)
        self.today = today or (lambda: datetime.now(config.memory.timezone).date())
        self.indexer = indexer
        self.store = RecoveryStore(Path(indexer.database), self.root, role=config.role_key, publish=self._publish,
                                   hints=self._hints, checkpoint=checkpoint)
        with self._change():
            if self.root.is_dir():
                self.indexer.reconcile(force_hash=False)

    def _publish(self, db, paths):
        self.indexer.reconcile(paths, force_hash=True, connection=db)

    def _hints(self, db, query):
        return self.indexer.similar_hints(query["node_id"], query["title"], tuple(query["keywords"]), connection=db)

    @contextmanager
    def _change(self):
        try:
            with self.store.lock():
                self.store.recover_locked()
                yield
        except RecoveryPending as error:
            raise WriteError("recovery_pending", str(error), tx_id=error.tx_id) from error
        except UnsafePath as error:
            raise WriteError("invalid_path", str(error)) from error
        except MarkdownError as error:
            raise WriteError("invalid_markdown", str(error)) from error
        except TimeoutError as error:
            raise WriteError("lock_timeout", str(error)) from error

    def reconcile(self, paths=None, *, force_hash: bool = True):
        """Recover all pending writes before rebasing the index on the disk state."""
        with self._change():
            return self.indexer.reconcile(paths, force_hash=force_hash)

    def rebuild(self):
        """Recover pending mutations before rebuilding the derived index."""
        with self._change():
            return self.indexer.rebuild()

    def read_snapshot(self, *, keep_lock: bool = False, refresh: bool = False):
        before_read = (lambda _: self.indexer.reconcile(force_hash=True)) if refresh else self._refresh_parser
        return self.store.read_snapshot(keep_lock=keep_lock, before_read=before_read)

    def _refresh_parser(self, db) -> None:
        if self.root.is_dir() and not self.indexer.parser_is_current(db):
            self.indexer.reconcile()

    def transaction_status(self, tx_id: str) -> dict | None:
        with self.store.lock():
            try:
                self.store.recover_locked()
            except RecoveryPending:
                # The caller can still inspect a journal that needs intervention.
                pass
            return self.store.status(tx_id)

    def _parse(self, raw: bytes, rel_path: str):
        folder = rel_path.partition("/")[0]
        return parse_markdown(raw, rel_path, self.modules, folder_policy=self.config.folder_policy(folder),
                              today=self.today())

    def _automatic_id(self, request_id: str | None) -> str:
        # The same reviewed request must propose the same ID at confirmation.
        seed = (request_id or secrets.token_hex(16)).encode()
        start = int.from_bytes(sha256(seed).digest()[:8]) % 1_000_000_000
        with self.indexer.snapshot() as db:
            for offset in range(1_000_000_000):
                candidate = f"m{(start + offset) % 1_000_000_000:09d}"
                # Leave unresolved references available for their original targets.
                if not db.execute("""
                    SELECT 1 FROM nodes WHERE node_id=?1
                    UNION ALL SELECT 1 FROM trash_entries WHERE node_id=?1 AND restored_by IS NULL
                    UNION ALL SELECT 1 FROM node_topics WHERE topic_id=?1
                    UNION ALL SELECT 1 FROM node_relations WHERE dst_id=?1
                    UNION ALL SELECT 1 FROM index_issues WHERE code='duplicate_id' AND detail=?1
                    LIMIT 1
                """, (candidate,)).fetchone():
                    return candidate
        raise WriteError("conflict", "No automatic memory ID is available")

    def _check_new_relations(self, doc, previous=None, *, current_db=None):
        # Imported loops remain editable until the owner repairs them.
        if doc.id in doc.updates and (previous is None or doc.id not in previous.updates):
            raise WriteError("invalid_metadata", "updates must point to a different, older memory. "
                             "Omit updates when editing the same memory. Check its event date before retrying.")
        added = set(doc.succeeds_topic) - set(previous.succeeds_topic if previous else ())
        if not added:
            return
        targets = self._find(added, current_db=current_db)
        if (doc.layer != "L_topic" or doc.id in added or targets.keys() != added
                or any(other.layer != "L_topic" for _, _, other in targets.values())):
            raise WriteError("invalid_metadata", "succeeds_topic requires distinct existing topics")

    def _find(self, node_ids: set[str], *, current_db=None, verify_missing: bool = False) -> dict:
        """Resolve requested IDs. Refresh once if any requested ID has no matching file."""
        for attempt in range(2):
            with (nullcontext(current_db) if current_db is not None else self.indexer.snapshot()) as db:
                paths = dict(db.execute(
                    "SELECT node_id,rel_path FROM nodes WHERE node_id IN (SELECT value FROM json_each(?))",
                    (json.dumps(sorted(node_ids)),)))
                duplicates = {detail for detail, in db.execute(
                    "SELECT detail FROM index_issues WHERE code='duplicate_id'")}
            if duplicates & node_ids:
                raise WriteError("conflict", "Duplicate memory ID", id=min(duplicates & node_ids))
            found = {}
            for node_id, path in paths.items():
                raw = read_bytes(self.root, path)
                if raw is None:
                    continue
                doc = self._parse(raw, path)
                if doc.id == node_id:
                    found[node_id] = path, raw, doc
            if current_db is not None or attempt or found.keys() == node_ids:
                return found
            self.indexer.reconcile(force_hash=verify_missing)

    @contextmanager
    def locked_documents(self, node_ids: set[str]):
        """Read current Markdown under the same lock as a related state change."""
        with self._change():
            yield {node_id: entry[2] for node_id, entry in self._find(node_ids).items()}

    @staticmethod
    def _matches(old_hash, expected, node_id):
        if expected is None:
            raise WriteError("expected_hash_required", "An expected hash is required for existing files", id=node_id)
        if old_hash != expected:
            raise WriteError("conflict", "The Markdown file changed", id=node_id, current_hash=old_hash)

    def _require_sharing_review(self, changes, created=None, *, expected_hashes=None, current_db=None):
        effects = sharing_effects(self.indexer, changes, created, expected_hashes=expected_hashes, current_db=current_db)
        if any(row["effect"] == NEWLY_READABLE for row in effects):
            raise WriteError("share_review_required", "这次写入会让其他角色读到原先不可读的记忆。请在工作台核对分享影响后确认。")

    def _conclude(self, changes, response, **options):
        from .history import origin
        options.setdefault("history", origin.get())
        tx_id, result = self.store.prepare_locked(tuple(changes), response, **options)
        if result["state"] == "conflict":
            conflicts = result["conflicts"]
            if len(changes) == 1 and (trash := options.get("bin_actions", {}).get(changes[0].rel_path)):
                raise WriteError("conflict", "原文已变化或被占用，请重新核对。若已移出，原件保留在 "
                                 f".data/trash/{trash['entry_id']}.md", tx_id=tx_id, conflicts=conflicts,
                                 applied=result["applied"], backups=result["backups"])
            message = ("写入遇到冲突，已有内容写入。请先核对变更历史，避免重复提交。" if result["applied"]
                       else "原文已变化或无法写入，请核对后重试。")
            if result["backups"]:
                message += "另存的版本在 Memory 下的 " + "、".join(result["backups"].values())
            raise WriteError("conflict", message, tx_id=tx_id,
                             conflicts=conflicts, applied=result["applied"], backups=result["backups"],
                             current_hash=next(iter(conflicts.values())) if len(changes) == 1 else None)
        return result["response"]

    def _response(self, document, metadata, auto_filled, *, previous=None):
        warnings = list(document.warnings)
        warnings.extend(f"missing_{field}" for field in document.missing_fields)
        if (document.status == "archived" and document.pinned != "false"
                and (previous is None or previous.status != document.status or previous.pinned != document.pinned)):
            warnings.append(ARCHIVED_PIN_WARNING)
        if (document.layer == "L_topic" and "module_type" in metadata and self.modules
                and document.module_type not in self.modules.specs):
            warnings.append("unknown_module_type")
        unchanged = previous is not None and previous.content_hash == document.content_hash
        return {"ok": True, "id": document.id, "rel_path": document.rel_path, "content_hash": document.content_hash,
                "layer": document.layer, "folder": document.folder, "pinned": document.pinned,
                "unchanged": unchanged, "auto_filled": {} if unchanged else auto_filled,
                "similar_hints": [], "warnings": warnings}

    def _replay(self, request_id, receipt, payload) -> WriteResult:
        saved_hash, response = receipt
        if saved_hash != _fingerprint(payload):
            raise WriteError("conflict", "The request ID already belongs to a different creation", request_id=request_id)
        # A retry can precede the watcher's notification. Check the original
        # path, but keep the original receipt after legitimate in-place edits.
        self.indexer.reconcile([response["rel_path"]], force_hash=True)
        with self.indexer.snapshot() as db:
            current = unique_index_entry(db, response["id"])
        if not current or current[0] != response["rel_path"]:
            raise WriteError("conflict", "这次新建已有记录，但当前编号重复、缺失或位置已变。请核对原文，勿重复新建。",
                             id=response["id"], rel_path=response["rel_path"], tx_id=response["tx_id"],
                             request_id=request_id)
        return WriteResult(**response)

    def write(self, mode: str, *, node_id: str | None = None, folder: str | None = None,
              sub_folder: str | None = None, content: str | None = None, old_text: str | None = None,
              new_text: str | None = None, expected_hash: str | None = None, request_id: str | None = None,
              add_relations: Mapping[str, list[str]] | None = None, remove_relations: Mapping[str, list[str]] | None = None,
              allow_shrink: bool = False, **fields) -> WriteResult:
        if mode not in {"create", "append", "patch", "update"}:
            raise WriteError("invalid_mode", "Unsupported write mode")
        if any(value is not None and not isinstance(value, str) for value in (content, old_text, new_text)):
            raise WriteError("invalid_content", "Markdown content and patch operands must be strings")
        metadata = _metadata(fields)
        if mode == "create":
            if add_relations is not None or remove_relations is not None:
                raise WriteError("invalid_arguments", "新建时直接填写关系字段，add_relations 和 remove_relations 仅用于编辑。")
            if old_text is not None or new_text is not None or expected_hash is not None:
                raise WriteError("invalid_content", "Creation uses content and optional metadata")
            with self._change():
                return self._create(node_id, folder, sub_folder, content or "", request_id, metadata)
        if request_id is not None or folder is not None or sub_folder is not None:
            raise WriteError("invalid_mode", "Path and request key options apply to creation")
        if not isinstance(node_id, str) or not node_id:
            raise WriteError("id_required", "An existing node ID is required")
        if mode != "patch" and (old_text is not None or new_text is not None) or mode == "patch" and content is not None:
            raise WriteError("invalid_content", "The requested mode does not accept those content arguments")
        with self._change():
            return self._edit(mode, node_id, content, old_text, new_text, expected_hash, allow_shrink, metadata,
                              add_relations=add_relations, remove_relations=remove_relations)

    def create_reviewed(self, *, node_id, folder, content, request_id, metadata, review):
        """Check the proposed document under the write lock, after receipt replay."""
        with self._change():
            return self._create(node_id, folder, None, content, request_id, _metadata(metadata), review)

    def _create(self, node_id, folder, sub_folder, body, request_id, meta, review=None):
        from .history import change_context

        if folder is None:
            folder = TOPIC_FOLDER if meta.get("layer") == "L_topic" else DEFAULT_DETAIL_FOLDER
        if not is_valid_path_component(folder):
            raise WriteError("invalid_path", "Expected a valid top-level memory directory")
        layer = folder_layer(folder)
        if layer == "L_topic":
            folder = TOPIC_FOLDER
        policy = self.config.folder_policy(folder)
        supplied_title = meta.get("title", "").strip()
        if not supplied_title:
            raise WriteError("invalid_metadata", "Creation requires a title")
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
            raise WriteError("invalid_request_id", "request_id must be a nonempty string")
        if sub_folder is not None and not is_valid_path_component(sub_folder):
            raise WriteError("invalid_path", "Expected a single optional subfolder")
        body = _normalize_newlines(body)
        meta = {**meta, "title": supplied_title}
        request = {"id": node_id, "folder": folder, "sub_folder": sub_folder, "body": body, "metadata": meta}
        # Keep the original request fingerprint even when omitting empty topic fields on disk.
        meta = _layout_metadata(layer, meta)
        if context := change_context():
            request["change"] = context
        if request_id and (receipt := self.store.receipt(request_id)):
            return self._replay(request_id, receipt, request)
        if request_id and (failed := self.store.failed_request(request_id)):
            raise WriteError("conflict", "这次新建已记录冲突。请先核对原文和变更历史，避免重复新建。",
                             request_id=request_id, **failed)
        meta = _normalize_keywords(meta)
        today = self.today().isoformat()
        date_value = meta.get("date", today)
        anchor = parse_date_range(date_value)[1] if layer == "L_detail" and policy.monthly_archive else ""
        effective_id = self._automatic_id(request_id) if node_id is None else node_id
        if (not isinstance(effective_id, str) or len(effective_id) > _MAX_NODE_ID_LENGTH
                or not re.fullmatch(r"[\w][\w.-]*", effective_id)):
            raise WriteError("invalid_metadata", "The new node ID is invalid")

        with self.indexer.snapshot() as db:
            if db.execute("SELECT 1 FROM trash_entries WHERE node_id=? AND restored_by IS NULL",
                          (effective_id,)).fetchone():
                raise WriteError("conflict", "编号仍在回收站，请恢复原篇或使用其他编号。")
        auto_filled = {"updated": today}
        if node_id is None:
            auto_filled["id"] = effective_id
        if "date" not in meta:
            auto_filled["date"] = today
        destination = folder
        if anchor:
            if sub_folder is not None and sub_folder != anchor[:7]:
                raise WriteError("invalid_path", "The archive subfolder must match the event month")
            destination += f"/{anchor[:7]}"
            name = f"{anchor} {_candidate_name(supplied_title)}"
        else:
            if sub_folder is not None:
                if layer == "L_topic":
                    raise WriteError("invalid_path", "Topic drawers are created directly under 00_Topics")
                destination += f"/{sub_folder}"
            name = _candidate_name(supplied_title)
        relative = f"{destination}/{name}.md"
        if not fits_filename_limits(relative):
            raise WriteError("invalid_path", "目录名或文件名过长，请缩短后重试。")
        path = resolve_memory_spelling(self.root, relative)
        checked_file(self.root, path)
        if (existing := read_bytes(self.root, path)) is not None:
            raise WriteError("conflict", "A file already exists at the target path", current_hash=content_hash(existing))
        # A hand-picked ID may already occur in an external edit with the same
        # timestamp and size. Automatic IDs stay on the ordinary indexed path.
        if node_id is not None and self._find({effective_id}, verify_missing=True):
            raise WriteError("conflict", "The node ID is already in use", id=effective_id)

        raw = render_markdown({**meta, "layer": layer, "id": effective_id, "date": date_value, "updated": today},
                              body)
        doc = self._parse(raw, path)
        _require_content(doc)
        self._check_new_relations(doc)
        if review:
            parents = self._find(set(doc.topics)) if doc.topics else {}
            if any(t not in parents or parents[t][2].layer != "L_topic" for t in doc.topics):
                raise WriteError("not_found", "所选主题已变化，请重新选择。")
            review(doc)
        else:
            self._require_sharing_review({}, doc)
        response = self._response(doc, meta, auto_filled)
        return WriteResult(**self._conclude([FileMutation(path, None, raw)], response, request_id=request_id,
                                           request_hash=_fingerprint(request), hint_query={"node_id": doc.id, "title": doc.title,
                                           "keywords": list(doc.keywords[:3])}))

    def update_reviewed(self, *, node_id, content, expected_hash, allow_shrink, metadata, review):
        """Commit text and property changes together after checking selected targets."""
        with self._change():
            return self._edit("update", node_id, content, None, None, expected_hash, allow_shrink,
                              _metadata(metadata), review)

    def _same_metadata(self, previous, old, metadata):
        # An imported header can serialize differently without changing any requested value.
        proposed = patch_frontmatter(old, metadata) if metadata else old
        if proposed == old:
            return True
        if "note_refs" in metadata:
            # Reading combines header references with links in the body. An inline link
            # must not hide the removal of an identical explicit reference.
            previous = self._parse(replace_body(old, ""), previous.rel_path)
            proposed = replace_body(proposed, "")
        parsed = self._parse(proposed, previous.rel_path)
        return (parsed.warnings == previous.warnings
                and all(getattr(parsed, key) == getattr(previous, key) for key in metadata))

    def _edited_document(self, previous, old, metadata, today, *, body_edit=None):
        if body_edit is None and self._same_metadata(previous, old, metadata):
            return old, previous
        raw = patch_frontmatter(old if body_edit is None else body_edit,
                                {**metadata, "layer": previous.layer, "id": previous.id, "updated": today})
        return raw, self._parse(raw, previous.rel_path)

    def _edit(self, mode, node_id, content, old_text, new_text, expected_hash, allow_shrink, metadata, review=None,
              *, add_relations=None, remove_relations=None):
        if not (found := self._find({node_id}).get(node_id)):
            raise WriteError("not_found", "The memory node was not found", id=node_id)
        path, old, previous = found
        expected = content_hash(old)
        self._matches(expected, expected_hash, node_id)
        additions = _relation_targets(add_relations)
        removals = _relation_targets(remove_relations)
        for kind in dict.fromkeys((*additions, *removals)):
            if kind in metadata:
                raise WriteError("invalid_arguments", f"{kind} 不能同时整表替换和按 ID 增删。")
            add = additions.get(kind, ())
            remove = set(removals.get(kind, ()))
            if remove.intersection(add):
                raise WriteError("invalid_arguments", f"{kind} 不能同时新增和移除同一目标。")
            existing = getattr(previous, kind)
            merged = tuple(dict.fromkeys(key for key in (*existing, *add) if key not in remove))
            if merged != existing:
                metadata[kind] = list(merged)
        if mode == "update" and content is None and not (metadata or additions or removals):
            raise WriteError("invalid_content", "Update requires content or metadata")
        metadata = _layout_metadata(previous.layer, metadata, previous.warnings)
        metadata = _normalize_keywords(metadata, previous)
        # A plain note has no header yet. Establish the boundary before an edit
        # can introduce a leading Markdown rule or a YAML example into its body.
        before = old
        if "missing_id" in previous.warnings and (mode == "patch" or content is not None):
            before = patch_frontmatter(old, {"layer": previous.layer, "id": previous.id})
        body_edit = None
        if mode == "append":
            if not content or not content.strip():
                raise WriteError("invalid_content", "Append requires content")
            body_edit = append_body(before, content)
        elif mode == "patch":
            if not old_text or new_text is None:
                raise WriteError("invalid_content", "Patch requires a nonempty old fragment and a replacement")
            patched = patch_body(before, old_text, new_text)
            if _normalize_newlines(old_text) != _normalize_newlines(new_text):
                body_edit = patched
        elif content is not None:
            policy = self.config.folder_policy(previous.folder)
            original, replacement = _normalize_newlines(previous.body), _normalize_newlines(content)
            if policy.protect_shrink and not allow_shrink and len(replacement) < len(original) * 0.7:
                raise WriteError("journal_shrink", "Confirm this full replacement with allow_shrink")
            if replacement != original:
                body_edit = replace_body(before, content)

        today = self.today().isoformat()
        raw, document = self._edited_document(previous, old, metadata, today, body_edit=body_edit)
        # Keep untouched legacy omissions editable. A full rewrite still requires every field.
        touched = set(metadata)
        if document.body != previous.body:
            touched.add("content")
        _require_content(document, None if mode == "update" and content is not None else previous, touched=touched)
        self._check_new_relations(document, previous)
        if review:
            parents = set(document.topics) - set(previous.topics)
            added = {target for field in WRITTEN_RELATIONS
                     for target in set(getattr(document, field)) - set(getattr(previous, field))}
            targets = self._find(parents | added) if parents or added else {}
            if any(t not in targets or targets[t][2].layer != "L_topic" for t in parents):
                raise WriteError("not_found", "新增的所属主题已变化，请重新选择。")
            if node_id in added or not added.issubset(targets):
                raise WriteError("invalid_relation_target", "请选择本库中的其他记忆作为关系目标。")
            review(previous, document)
        elif previous.topics != document.topics:
            self._require_sharing_review({node_id: {"topics": document.topics}}, expected_hashes={node_id: expected})
        response = self._response(document, metadata, {"updated": today}, previous=previous)
        if response["unchanged"]:
            return WriteResult(**response, tx_id=None)
        return WriteResult(**self._conclude([FileMutation(path, expected, raw)], response))

    def patch_metadata(self, node_id: str, updates: Mapping[str, object], *, expected_hash: str) -> WriteResult:
        with self._change():
            return self._edit("update", node_id, None, None, None, expected_hash, False, _metadata(updates))

    def batch_patch_frontmatter(self, changes: Mapping[str, Mapping[str, object]], *,
                                expected_hashes: Mapping[str, str]) -> dict:
        """Apply reviewed YAML patches and publish one index state for the batch."""
        ids = set(changes)
        if not ids or ids != set(expected_hashes):
            raise WriteError("expected_hash_required", "Provide a hash for every batch target and no extra targets")
        return self.plan_batch_frontmatter(ids, lambda _: changes,
                                          expected_hashes=expected_hashes)

    def plan_batch_frontmatter(
        self, node_ids: set[str],
        plan: Callable[[Mapping[str, MemoryDocument]], Mapping[str, Mapping[str, object]]], *,
        expected_hashes: Mapping[str, str], merge_source: str | None = None, review=None,
        include_archive_members: bool = False,
    ) -> dict:
        """Determine which files to change and publish their updates under one lock."""
        with self._change(), ExitStack() as snapshots:
            db = None
            if merge_source is not None or include_archive_members:
                # Merge discovers its own targets. A missed member never gets a version check.
                self.indexer.reconcile(force_hash=True)
                db = snapshots.enter_context(self.indexer.snapshot())
            if merge_source is not None:
                node_ids = node_ids | {i for i, in db.execute(
                    "SELECT child_id FROM node_topics WHERE topic_id=?", (merge_source,))}
            if include_archive_members:
                # Evaluate the whole selection under the write lock on both preview and apply.
                node_ids = node_ids | {i for i, in db.execute("""
                    WITH selected(id) AS (SELECT value FROM json_each(?)),
                    closing(id) AS (SELECT node_id FROM nodes JOIN selected ON node_id=id
                                   WHERE layer='L_topic' AND status!='archived')
                    SELECT DISTINCT link.child_id FROM node_topics link
                    JOIN closing ON link.topic_id=closing.id
                    JOIN nodes child ON child.node_id=link.child_id
                    WHERE child.layer='L_detail'""", (json.dumps(sorted(node_ids)),))}
            found = self._find(node_ids, current_db=db)
            documents = {node_id: entry[2] for node_id, entry in found.items()}
            changes = plan(documents)
            if review:
                # The reviewer checks its preview token against this exact locked plan.
                changes, expected_hashes = review(documents, changes, current_db=db)
            ids = set(changes)
            if not ids or ids != set(expected_hashes):
                raise WriteError("expected_hash_required", "Provide a hash for every batch target and no extra targets",
                                 missing_hashes=sorted(ids - expected_hashes.keys()),
                                 unexpected_hashes=sorted(expected_hashes.keys() - ids))
            if missing := ids - set(found):
                raise WriteError("not_found", "Some batch targets were not found", ids=sorted(missing))
            conflicts = {key: content_hash(found[key][1]) for key in ids
                         if content_hash(found[key][1]) != expected_hashes[key]}
            if conflicts:
                raise WriteError("conflict", "One or more Markdown files changed", conflicts=conflicts)
            mutations = []
            results = {}
            changed_topics = {}
            today = self.today().isoformat()
            ordered_targets = sorted(ids, key=lambda node_id: found[node_id][0])
            for node_id in ordered_targets:
                path, raw, previous = found[node_id]
                metadata = _layout_metadata(previous.layer, _metadata(changes[node_id]), previous.warnings)
                metadata = _normalize_keywords(metadata, previous)
                new, result = self._edited_document(previous, raw, metadata, today)
                _require_content(result, previous, touched=metadata)
                self._check_new_relations(result, previous, current_db=db)
                if not review and previous.topics != result.topics:
                    changed_topics[node_id] = {"topics": result.topics}
                results[node_id] = self._response(result, metadata, {"updated": today}, previous=previous)
                if not results[node_id]["unchanged"]:
                    mutations.append(FileMutation(path, expected_hashes[node_id], new))
            if changed_topics:
                self._require_sharing_review(changed_topics, expected_hashes=expected_hashes, current_db=db)
            snapshots.close()
            if not mutations:
                return {"ok": True, "nodes": results, "unchanged": True, "tx_id": None}
            return self._conclude(mutations, {"ok": True, "nodes": results, "unchanged": False})
