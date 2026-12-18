"""Same-origin local workbench. Each request names its own fixed library."""
from ipaddress import ip_address
import json
import logging
import os
from pathlib import Path
import sqlite3
from stat import S_IMODE
import subprocess
import sys
import tomllib

from typing import Literal
from pydantic import SecretStr
from .atomic import replacement
from . import dreaming, vector_settings, history as audit
from .vectors import Unavailable
from urllib.parse import quote

import tomlkit
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from .config import nonempty_string
from .contracts import validate_arguments
from .errors import IndexErrorState, WriteError
from .panel_actions import Create, Input, Organize, Search, Target, catalog, create, organize, search, save_document
from . import reading_store, panel_history, panel_sharing as shares
from .panel_delete import DeleteRole, delete_role
from .read_snapshot import read_snapshot
from .relations import RELATION_FIELDS
from .roles import checked_settings
from .role_registry import existing_role
from .recovery import existing_library_id, library_lock


class GuideEdit(Target):
    revision: int = Field(ge=0)
    expected_version: str
    text: str | None


class ServiceLogQuery(Input):
    export: bool = False


class TrashQuery(Target):
    action: Literal["trash_list", "trash_read", "trash", "trash_restore"]
    query: str = ""
    offset: int = Field(0, ge=0)
    entry_id: str | None = None
    node_id: str | None = None
    expected_hash: str = ""
    reason: str = ""
    token: str | None = None
    request_id: str | None = None


class History(Target):
    path: str | None = None


class ReviewChange(Target):
    action: Literal["list", "detail", "mark", "undo", "git_mark"]
    tx: str = ""
    versions: list[str] = Field(default_factory=list)
    reviewed: bool = False
    whole: bool = False
    token: str | None = None
    request_id: str | None = None
    path: str = ""


class SharedRead(Target):
    owner: str
    node: str


class View(Target):
    directory_revision: int | None = None
    node: str | None = None
    revision: int | None = None


class GraphRelations(Target):
    ids: list[str] = Field(max_length=64)


class NewRole(Target):
    profile: str
    name: str
    user: str = ""
    timezone: str = "UTC"
    vault_dir: str = ""


class AttachRole(Target):
    path: str


class RecallSettings(Target):
    action: Literal["test", "enable", "disable", "rebuild", "cleanup"]
    revision: str
    url: str = ""
    model: str = ""
    prefix: str = ""
    key: SecretStr = SecretStr("")
    authorized: bool = False


class ReadingSettings(Target):
    revision: int = Field(ge=0)
    enabled: bool
    minimum: int = Field(ge=1, le=2)
    limit: int = Field(ge=0, le=2)
    clear: bool = False


class Selection(Target):
    self_name: str | None = None
    user_label: str | None = None
    opening_note: str | None = None
    recent_window_days: int = Field(ge=1)
    max_recent_items: int = Field(ge=0)
    top_k_active_topics: int = Field(ge=0)


def _role(library, config, fingerprint):
    return dict(library=library, fingerprint=fingerprint, profile=config.profile,
                environment=config.environment, name=config.persona.self_name,
                memory_path=str(config.memory.memory_dir), timezone=config.memory.timezone.key,
                user=config.persona.address, opening=config.persona.opening_template, recent_days=config.memory.recent_window_days,
                recent_limit=config.memory.max_recent_items, topic_limit=config.memory.top_k_active_topics)


def _save_settings(path, original, values):
    text = original.decode("utf-8")
    doc = tomlkit.parse(text)
    expected = tomllib.loads(text)
    for section, changes in values.items():
        if changes:
            if section not in doc:
                doc[section] = tomlkit.table()
            doc[section].update(changes)
            expected.setdefault(section, {}).update(changes)
    updated = tomlkit.dumps(doc)
    if tomllib.loads(updated) != expected:
        raise WriteError("settings_failed", "无法保留原配置，请检查 config.toml。")
    with replacement(path, updated.encode("utf-8")) as temporary:
        temporary.chmod(S_IMODE(path.stat().st_mode))
        if path.read_bytes() != original:
            raise WriteError("conflict", "配置已变化，请重新载入设置后核对。")


class Recall(Target):
    arguments: dict


class Changes(Input):
    topics: list[str] | None = None
    updates: list[str] | None = None
    extends: list[str] | None = None
    derives: list[str] | None = None
    caused_by: list[str] | None = None
    succeeds_topic: list[str] | None = None
    title: str | None = None
    summary: str | None = None
    group: str | None = None
    keywords: list[str] | None = None
    glossary_terms: list[str] | None = None
    importance: int | None = Field(None, ge=1, le=5)
    pinned: Literal["false", "pinned", "core"] | None = None
    status: Literal["active", "paused", "completed", "archived"] | None = None


class Save(Target):
    token: str | None = None
    node: str
    expected_hash: str = Field(min_length=1)
    content: str | None = None
    changes: Changes
    allow_shrink: bool = False


def _link(root, relative):
    if not root:
        return None
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path.suffix.lower() != ".md":
        return None
    return "obsidian://open?path=" + quote(str(path), safe="")


def _view(service, query):
    with service.writer.read_snapshot() as db:
        revision, _ = service.indexer.revisions(connection=db)
        # Both counters only increase. A review refreshes the panel without invalidating content caches.
        progress = db.execute("SELECT value FROM meta_state WHERE key='dream_revision'").fetchone()
        revision += int(progress[0]) if progress else 0
        if revision == query.revision:
            return {"revision": revision}
        result = {"revision": revision}
        selected = query.node
        if query.directory_revision != revision or selected is None:
            nodes = [dict(id=i, title=t, path=p, group=g, status=s, pinned=k, layer=l, date=d, anchor=a, importance=importance)
                     for i, t, p, g, s, k, l, d, a, importance in db.execute("""
                         SELECT node_id,title,rel_path,topic_group,status,pinned,layer,raw_date,anchor_date,importance FROM nodes
                         ORDER BY layer DESC,topic_group,title,node_id""")]
            result["nodes"] = nodes
            size = db.execute("SELECT coalesce(sum(file_size), 0) FROM nodes").fetchone()[0]
            result["tokens"] = (size + 2) // 3
            result["dream"] = service.manager.progress(db)
            result["links"] = db.execute("SELECT child_id,topic_id FROM node_topics ORDER BY sort_order").fetchall()
            if selected is None and nodes:
                selected = nodes[0]["id"]
        doc = None
        if db.execute("SELECT 1 FROM nodes WHERE node_id=?", (selected,)).fetchone():
            doc = read_snapshot(db, service.modules, selected, None, None)
            doc["wiki_targets"] = service.indexer.wikilink_targets(db, doc)
            doc["module_label"] = service.modules.get(doc["module_type"]).label
            doc["topic_ids"] = [t["id"] for t in doc["topics"]]
            memory = service.config.memory
            doc["url"] = _link(memory.memory_dir, doc["rel_path"])
            for ref in doc["note_refs"]:
                ref["url"] = _link(memory.vault_dir, ref["path"]) if ref["exists"] else None
        return dict(result, selected=selected, doc=doc)


def _graph_relations(service, query):
    if len(query.ids) < 2:
        return {"relations": []}
    limit = 110
    by_type = {kind: [] for kind in sorted(RELATION_FIELDS)}
    capped = []
    with service.writer.read_snapshot() as db:
        ids = [node for node, in db.execute("""
            SELECT node_id FROM nodes WHERE node_id IN (SELECT value FROM json_each(?)) ORDER BY node_id
        """, (json.dumps(query.ids),))]
        visible = json.dumps(ids)
        for src in ids:
            # Probe only visible pairs using the relation primary key. Visit them in
            # order so dense types can be capped without sorting all their edges.
            for row in db.execute("""
                SELECT src_id, dst_id, rel_type
                FROM json_each(?2) AS dst CROSS JOIN node_relations
                WHERE src_id=?1 AND dst_id=dst.value AND dst.value!=?1
                  AND rel_type NOT IN (SELECT value FROM json_each(?3))
                ORDER BY dst_id, rel_type
            """, (src, visible, json.dumps(capped))):
                rows = by_type[row[2]]
                if len(rows) < limit:
                    rows.append(row)
            capped = [kind for kind, rows in by_type.items() if len(rows) == limit]
            if len(capped) == len(by_type):
                break
    return {"relations": [row for rows in by_type.values() for row in rows]}


def install(app, routes, error_status, *, connections, service_log, managed=None):
    panel = FastAPI(openapi_url=None)

    @panel.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.url.hostname
        try:
            local = host == "localhost" or ip_address(host).is_loopback
        except ValueError:
            local = False
        origin = request.headers.get("origin")
        if not local or (origin and origin != "http://" + request.headers["host"]):
            return JSONResponse({"code": "origin"}, 403)
        if request.method == "POST" and (not origin or request.headers.get("x-echomemo-panel") != "1"):
            return JSONResponse({"code": "origin"}, 403)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; "
                                       "frame-ancestors 'none'; form-action 'none'",
        })
        return response

    @panel.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        if request.url.path.endswith("/recall-settings/save"):
            return JSONResponse({"message": "请检查召回设置。"}, 422)
        if request.url.path.endswith("/roles/create"):
            return JSONResponse({"message": "请检查新角色的设置。"}, 422)
        return await request_validation_exception_handler(request, error)

    @panel.exception_handler(WriteError)
    async def failed(request, error):
        status = error_status(error)
        if service_log is not None and status >= 500:
            endpoint = getattr(request.scope.get("endpoint"), "__name__", "request")
            service_log.event(f"Workbench operation unavailable in {endpoint} ({error.code}).",
                              level=logging.WARNING)
        return JSONResponse(error.as_dict(), status)

    panel.post("/connections")(connections)

    from .update_control import attach
    check_updates = attach(panel, managed)

    @panel.post("/service-log")
    def logs(query: ServiceLogQuery):
        if service_log is None:
            return {"managed": False, "text": "", "truncated": False}
        try:
            return {"managed": True, **service_log.read(export=query.export)}
        except OSError:
            return JSONResponse({"message": "暂时无法读取后台日志，请稍后重试。"}, status_code=503)

    @panel.post("/roles")
    def roles():
        routes.refresh()
        result = []
        for library, slot in routes.snapshot():
            try:
                config, fingerprint = slot.listing()
            except WriteError:
                config, fingerprint = slot.config, None
            result.append(_role(library, config, fingerprint))
        return result

    @panel.post("/selection")
    def selection(edit: Selection):
        slot = routes.get(edit.library)
        if not slot:
            raise WriteError("conflict", "角色已变化，请重新选择。")
        try:
            with slot.lock, library_lock(slot.config.memory.memory_dir, existing=True):
                path = slot.config.path
                original = path.read_bytes()
                config, _, fingerprint = checked_settings(slot.config, edit.library, slot.module_path)
                if fingerprint != edit.fingerprint:
                    raise WriteError("conflict", "配置已变化，请重新载入设置后核对。")
                changes = {"memory": {}, "persona": {}}
                for key, value in edit.model_dump(exclude={"library", "fingerprint"}, exclude_none=True).items():
                    section = "memory"
                    if isinstance(value, str):
                        section = "persona"
                        if key != "opening_note":
                            value = value.strip()
                        elif value == config.persona.opening_template:
                            continue
                        if key == "user_label" and not value:
                            value = "用户"
                        nonempty_string(value, key)
                    if getattr(getattr(config, section), key) != value:
                        changes[section][key] = value
                if any(changes.values()):
                    _save_settings(path, original, changes)
                    slot.stamp = None
                    config, _, fingerprint = checked_settings(slot.config, edit.library, slot.module_path)
                return _role(edit.library, config, fingerprint)
        except (OSError, TimeoutError, ValueError, tomlkit.exceptions.TOMLKitError) as error:
            raise WriteError("settings_failed", f"无法保存角色设置。{error}") from error

    def run(target, action):
        slot = routes.get(target.library)
        if slot:
            with slot.acquire(target.fingerprint) as service:
                if service:
                    with audit.recording("工作台"):
                        return action(service)
        raise HTTPException(409, "角色或配置已变化，请保留草稿并重新打开工作台。")

    @panel.post("/dream-guide")
    def guide(target: Target):
        return run(target, lambda service: dreaming.read(service.writer))

    @panel.post("/dream-guide/save")
    def save_guide(edit: GuideEdit):
        return run(edit, lambda service: dreaming.save(
            service.writer, revision=edit.revision, expected_version=edit.expected_version, text=edit.text
        ))

    @panel.post("/recall-settings")
    def recall_settings(target: Target):
        try:
            return run(target, vector_settings.status)
        except (Unavailable, OSError):
            raise WriteError("settings_failed", "无法读取本机向量设置。") from None

    @panel.post("/recall-settings/save")
    def save_recall_settings(edit: RecallSettings):
        # A full build may take minutes. Release the role slot before network I/O.
        from .service import EchoMemoService
        config, modules = run(edit, lambda svc: (svc.config, svc.modules))
        try:
            with EchoMemoService(config, modules) as service:
                if existing_library_id(service.writer.root, config.role_key) != edit.library:
                    raise WriteError("conflict", "角色已变化，请刷新。")
                return vector_settings.configure(service, edit)
        except Unavailable as error:
            raise WriteError("settings_failed", str(error)) from None
        except (OSError, ValueError):
            raise WriteError("settings_failed", "无法完成向量配置，请检查本机存储和接口。") from None

    @panel.post("/reading-paths")
    def reading_paths(target: Target):
        return run(target, lambda svc: reading_store.settings(svc.config, target.library))

    @panel.post("/reading-paths/save")
    def save_reading_paths(edit: ReadingSettings):
        return run(edit, lambda svc: reading_store.settings(svc.config, edit.library, edit))

    @panel.post("/roles/open-folder")
    def open_folder(query: Target):
        path = run(query, lambda service: service.config.memory.memory_dir)
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except OSError as error:
            raise WriteError("open_failed", "无法打开文件夹，请复制路径后手动打开。") from error
        return {"ok": True}

    @panel.post("/roles/delete")
    def remove_role(edit: DeleteRole):
        return delete_role(routes, edit)

    @panel.post("/roles/create")
    def new_role(edit: NewRole):
        def add(_service):
            vault = edit.vault_dir.strip().strip('"')
            config, identity = routes.create(edit.profile.strip(), name=edit.name.strip(),
                                             user_label=edit.user.strip() or None,
                                             timezone=edit.timezone.strip(), vault_dir=Path(vault) if vault else None)
            _, _, fingerprint = checked_settings(config, identity)
            return _role(identity, config, fingerprint)
        try:
            return run(edit, add)
        except (OSError, ValueError, IndexErrorState, sqlite3.Error) as error:
            raise WriteError("create_failed", f"无法创建角色。{error}") from error

    @panel.post("/roles/attach")
    def attach_role(edit: AttachRole):
        def attach(_service):
            try:
                config, identity = existing_role(Path(edit.path.strip().strip('"')))
                if routes.get(identity) is not None:
                    raise WriteError("already_attached", "这个库已经接入，请在顶栏选择它。")
                _, _, fingerprint = checked_settings(config, identity)
                routes.add(config, identity)
                return _role(identity, config, fingerprint)
            except (OSError, ValueError, IndexErrorState, sqlite3.Error) as error:
                raise WriteError("attach_failed", f"无法接入，请选择已初始化的角色文件夹或 config.toml。{error}") from error
        return run(edit, attach)

    @panel.post("/sharing")
    def grants(query: Target):
        return run(query, lambda service: shares.manage(service, query))

    @panel.post("/sharing/read")
    def shared_read(query: SharedRead):
        return run(query, lambda service: service.memory_read(query.node, owner=query.owner, record_usage=False,
                                                               display_names=True, include_wikilinks=True))

    @panel.post("/sharing/batch")
    def batch(query: shares.Batch):
        return run(query, lambda service: shares.manage(service, query))

    @panel.post("/view")
    def view(query: View):
        return run(query, lambda service: _view(service, query))

    @panel.post("/graph-relations")
    def graph_relations(query: GraphRelations):
        return run(query, lambda service: _graph_relations(service, query))

    @panel.post("/briefing")
    def briefing(query: Target):
        parts = run(query, lambda service: service.briefing.preview())
        return [dict(key=k, text=v, bytes=len(v.encode("utf-8"))) for k, v in parts.items()]

    @panel.post("/browse")
    def browse(query: Recall):
        return run(query, lambda service: service.invoke("memory_browse", query.arguments, display_names=True))

    @panel.post("/recall")
    def recall(query: Recall):
        args = validate_arguments("memory_recall", query.arguments)
        return run(query, lambda service: service._search(**args, record_usage=False, explain=True,
                                                       display_names=True))

    @panel.post("/inspect")
    def inspect_library(query: Target):
        return run(query, lambda service: service.manager.inspect_library())

    @panel.post("/history")
    def history(query: History):
        return run(query, lambda service: panel_history.inspect(service.writer, query.path))

    @panel.post("/changes")
    def changes(query: ReviewChange):
        def apply(service):
            w = service.writer
            if query.action == "list":
                return audit.summary(w)
            if query.action == "detail":
                return audit.detail(w, query.tx)
            if query.action == "mark":
                return audit.mark(w, query.tx, query.versions, query.reviewed)
            if query.action == "git_mark":
                return panel_history.mark(w, query.path, query.token, query.reviewed)
            return audit.undo(w, query.tx, whole=query.whole, token=query.token, request_id=query.request_id)
        return run(query, apply)

    @panel.post("/catalog")
    def options(query: Target):
        return run(query, catalog)

    @panel.post("/search")
    def find(query: Search):
        return run(query, lambda service: search(service, query))

    @panel.post("/create")
    def new_memory(query: Create):
        return run(query, lambda service: create(service, query))

    @panel.post("/organize")
    def arrange(query: Organize):
        return run(query, lambda service: organize(service, query))

    @panel.post("/trash")
    def trash(query: TrashQuery):
        def apply(service):
            manager = service.manager
            if query.action == "trash_list":
                return manager.trash_list(query=query.query, offset=query.offset)
            if query.action == "trash_read":
                return manager.trash_document(query.entry_id)
            return manager.change_trash(query.action, query.expected_hash, panel=True, node_id=query.node_id,
                                        entry_id=query.entry_id, reason=query.reason, token=query.token,
                                        request_id=query.request_id)
        return run(query, apply)

    @panel.post("/save")
    def save(edit: Save):
        return run(edit, lambda service: save_document(service, edit))

    panel.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    app.mount("/panel", panel)

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/panel/")

    # The parent daemon owns the ASGI lifespan, including the optional one-off check.
    return check_updates
