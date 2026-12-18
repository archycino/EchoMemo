"""Machine-local grants, scoped to one library identity and location."""
import base64
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import logging
import os
import re
import sqlite3
from threading import Event, Thread
from uuid import uuid4

import httpx

from .errors import IndexErrorState, WriteError
from .recall_state import directory, settings
from .recovery import LibraryStateError, RecoveryPending, file_lock, library_lock
from .vectors import Endpoint, Unavailable, VectorIndex, encode, save_json


_INDEX_ERRORS = (Unavailable, OSError, ValueError, sqlite3.Error, IndexErrorState, RecoveryPending, WriteError)


def protect(value, *, decrypt=False):
    """Windows DPAPI, current user only. Never fall back to plaintext."""
    if not value:
        return ""
    if os.name != "nt":
        raise Unavailable("此平台暂只支持无需密钥的接口。")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(wintypes.BYTE))]

    try:
        raw = base64.b64decode(value, validate=True) if decrypt else value.encode()
    except ValueError:
        raise Unavailable("向量密钥格式无效。") from None
    buf = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(wintypes.BYTE)))
    dest = Blob()
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    description = ctypes.POINTER(wintypes.LPWSTR) if decrypt else wintypes.LPCWSTR
    fn.argtypes = (ctypes.POINTER(Blob), description, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   wintypes.DWORD, ctypes.POINTER(Blob))
    fn.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_void_p
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)):
        raise Unavailable("本机无法解密向量密钥。" if decrypt else "本机无法保护向量密钥。")
    try:
        data = ctypes.string_at(dest.data, dest.size)
        return data.decode() if decrypt else base64.b64encode(data).decode()
    except UnicodeError:
        raise Unavailable("向量密钥格式无效。") from None
    finally:
        free(ctypes.cast(dest.data, ctypes.c_void_p))


def current(folder, revision):
    state = settings(folder)
    if state["revision"] != revision:
        raise Unavailable("向量设置已变化。")
    return state


def cache(folder, state):
    return folder / (state["revision"] + ".json")


def old_caches(folder, state):
    # Only revision-named files in this library's vector directory belong to us.
    if not state["revision"]:
        return []
    active = cache(folder, state) if state["enabled"] else None
    return [path for path in folder.iterdir()
            if path != active and re.fullmatch(r"[0-9a-f]{32}\.json", path.name)]


def endpoint(state):
    try:
        return Endpoint(state["url"], state["model"], protect(state["secret"], decrypt=True))
    except (ValueError, httpx.InvalidURL):
        raise Unavailable("向量接口地址或本机凭据无效。") from None


def index_for(service, folder, state):
    def guard():
        try:
            authorized = directory(service.config) == folder and current(folder, state["revision"])["enabled"]
        except LibraryStateError:
            authorized = False
        if not authorized:
            raise Unavailable("本库向量授权已失效。")

    return VectorIndex(service, cache(folder, state), endpoint(state), prefix=state["prefix"], guard=guard)


def status(service):
    folder = directory(service.config)
    state = settings(folder)
    result = {k: state[k] for k in ("enabled", "revision", "url", "model", "prefix", "error")}
    result.update(indexed=0, total=0, ready=False, has_key=bool(state["secret"]))
    try:
        result["cleanup_pending"] = bool(old_caches(folder, state))
    except OSError:
        result["cleanup_pending"] = True
    if state["enabled"]:
        try:
            index = index_for(service, folder, state)
            with service.writer.read_snapshot() as db:
                source, docs = index.source(db)
            result["total"] = len(docs)
            if not index.cache.exists():
                return result
            old, vectors = index.load()
            if old["identity"] == source["identity"]:
                result["indexed"] = sum(k in vectors and old["hashes"].get(k) == v
                                        for k, v in source["hashes"].items())
            result["ready"] = old == source and vectors.keys() == docs.keys()
        except _INDEX_ERRORS as error:
            if not result["error"]:
                result["error"] = str(error) if isinstance(error, Unavailable) else "暂时无法读取索引状态，请稍后刷新。"
    return result


def record_error(service, folder, state, message):
    if state["error"] == message:
        return
    try:
        with library_lock(service.writer.root, existing=True):
            if directory(service.config) != folder:
                return
            latest = settings(folder)
            if latest["revision"] == state["revision"]:
                save_json(folder / "settings.json", dict(latest, error=message))
    except (FileNotFoundError, LibraryStateError):
        # A late result for a removed role cannot recreate its lock or settings.
        return


def configure(service, edit):
    folder = directory(service.config)
    old = current(folder, edit.revision)
    if edit.action in ("test", "enable"):
        if not edit.model.strip() or not edit.url.strip():
            raise Unavailable("请填写完整接口地址和模型名。")
        state = dict(enabled=True, revision=uuid4().hex, url=edit.url.strip(), model=edit.model.strip(),
                     prefix=edit.prefix, secret=protect(edit.key.get_secret_value().strip()), error="")
        client = endpoint(state)
        if edit.action == "enable" and not edit.authorized:
            raise Unavailable("请先确认本角色的发送范围。")
        sample, = encode(client, ["The library opens in spring."])
        if edit.action == "test":
            return dict(dimension=len(sample))
    elif edit.action == "disable":
        state = dict(old, enabled=False, revision=uuid4().hex, secret="", error="")
    else:
        state = old
        if edit.action == "rebuild" and not state["enabled"]:
            raise Unavailable("请先启用向量。")
    if state is not old or edit.action == "cleanup":
        with library_lock(service.writer.root, existing=True):
            if directory(service.config) != folder:
                raise Unavailable("角色已变化，请刷新。")
            current(folder, edit.revision)
            if state is not old:
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                save_json(folder / "settings.json", state)
            # The grant is effective now. A busy old cache must not block a
            # new model or turn a completed revocation into a failed save.
            try:
                for path in old_caches(folder, state):
                    path.unlink(missing_ok=True)
            except OSError:
                pass  # status reports any remaining files for a later retry.
    issue = ""
    if state["enabled"] and edit.action != "cleanup":
        try:
            service.writer.reconcile()
            maintain(service, folder, state, rebuild=edit.action == "rebuild")
        except TimeoutError:
            issue = "等待向量索引更新超时，请稍后刷新状态。"
        except _INDEX_ERRORS:
            issue = "本轮索引更新未完成，请刷新状态或重建索引。"
    # The user can switch models or revoke from another window during a build.
    try:
        result = status(service)
    except _INDEX_ERRORS:
        raise WriteError("settings_unknown", "无法确认当前向量授权，请重新读取设置。") from None
    if issue and result["revision"] == state["revision"]:
        result["error"] = issue
    return result


def maintain(service, folder, state, *, rebuild=False, stopped=None):
    # A daemon, offline MCP and the panel may share one grant. Never hold the
    # library write lock over an embedding request.
    # A large initial build can exceed the interactive timeout. Keep the
    # background change queued until the builder finishes or the watcher stops.
    timeout = float("inf") if stopped is not None else 30.0
    with file_lock(folder / "update.lock", timeout=timeout, cancel=stopped):
        if stopped is not None and stopped.is_set():
            return
        state = current(folder, state["revision"])
        try:
            index = index_for(service, folder, state)
            index.guard()
            index.build(rebuild=rebuild, stopped=stopped)
            if stopped is not None and not stopped.is_set():
                published(service, index)  # Decode the replacement off the query path.
            message = ""
        except (Unavailable, OSError) as error:
            message = str(error) if isinstance(error, Unavailable) else "本机向量索引更新失败。"
        if stopped is None or not stopped.is_set():
            record_error(service, folder, state, message)


class Updates:
    """Reuse the watcher's startup scan and committed revisions. Coalesce bursts."""

    def __init__(self, service):
        self.service = service
        self.revision = None
        self.pending = Event()
        self.stopped = Event()
        self.thread = None

    def reconcile(self, paths):
        revision = self.service.writer.reconcile(paths).index_revision
        if revision == self.revision:
            return
        self.revision = revision
        try:
            if not settings(directory(self.service.config))["enabled"]:
                self.service.vector_cache = None
                return
            if self.thread is None:
                self.thread = Thread(target=self.run, name="echomemo-vectors", daemon=True)
                self.thread.start()
            self.pending.set()
        except (Unavailable, OSError):
            logging.getLogger(__name__).warning("Cannot read local vector settings")

    def run(self):
        while self.pending.wait():
            self.pending.clear()
            if self.stopped.is_set():
                return
            try:
                folder = directory(self.service.config)
                state = settings(folder)
                if state["enabled"]:
                    maintain(self.service, folder, state, stopped=self.stopped)
            except Exception:
                # Optional maintenance must not stop later updates or log private text.
                if not self.stopped.is_set():
                    logging.getLogger(__name__).warning("Background vector update failed")

    def stop(self):
        # An in-flight HTTP request may finish. The guard prevents another batch.
        self.stopped.set()
        self.pending.set()


class _CacheMissing(Unavailable):
    pass


def _cache_version(index, missing_reason=""):
    try:
        stat = index.cache.stat()
    except FileNotFoundError:
        raise _CacheMissing(missing_reason or "本库尚无已建好的向量索引。") from None
    return str(index.cache), stat.st_mtime_ns, stat.st_size, stat.st_ino


def published(service, index, *, missing_reason=""):
    """Reuse the decoded immutable snapshot until the atomic cache file changes."""
    stamp = _cache_version(index, missing_reason)
    cached = service.vector_cache
    if cached is None or cached[0] != stamp:
        source, vectors = index.load()
        if source["identity"] != index.identity() or vectors.keys() != source["hashes"].keys():
            raise Unavailable("向量索引与本库不符或不完整。")
        cached = (stamp, (source, vectors))
        service.vector_cache = cached
    return cached


class PageExpired(Unavailable):
    def __init__(self):
        super().__init__("查询、记忆库或向量索引已变化，请从首页重新查询。")


def recall(service, request, page):
    """Search the published snapshot. Only the query goes to the provider here."""
    folder = directory(service.config)
    state = settings(folder)
    if not state["enabled"]:
        service.vector_cache = None
        if request["offset"]:
            raise PageExpired()
        raise Unavailable("本角色未启用向量。")
    try:
        index = index_for(service, folder, state)
        version, (source, vectors) = published(service, index, missing_reason=state["error"])
        args = {k: v for k, v in request.items() if k not in ("offset", "top_k", "now")}

        def page_token(revision):
            stamp = [state["revision"], version, revision, args]
            return sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()

        if request["offset"]:
            with service.writer.read_snapshot() as db:
                revision, _ = service.indexer.revisions(connection=db)
                if page != page_token(revision):
                    raise PageExpired()

        with service.vector_request():
            match = index.prepare(vectors, request)
        index.guard()
        with service.writer.read_snapshot() as db:
            revision, _ = service.indexer.revisions(connection=db)
            if request["offset"] and (page != page_token(revision) or version != _cache_version(index)):
                raise PageExpired()
            lagging = source.get("revision") != revision
            if lagging:
                # Only compare existing SQLite metadata while behind. Never read
                # Markdown, recompute hashes or wait for a document embedding.
                valid = {key for key, path, digest in db.execute(
                    "SELECT node_id, rel_path, content_hash FROM nodes"
                ) if source["hashes"].get(key, [])[:2] == [path, digest]}

                def current_match(terms, candidates):
                    return match(terms, valid if candidates is None else valid & candidates)

            result = service.scorer.recall(**request, connection=db,
                                           content_match=current_match if lagging else match,
                                           include_next_offset=True)
            if lagging:
                result["vector_notice"] = "向量索引尚未同步，新增或修改的记忆可能未命中。"
            # The workbench can page backwards from the last page as well.
            if request["offset"] or result.get("next_offset") is not None:
                result["vector_page"] = page_token(revision)
        index.guard()
        if not lagging:
            record_error(service, folder, state, "")
        return dict(result, method="vector")
    except PageExpired:
        raise
    except (Unavailable, OSError) as error:
        if request["offset"] and isinstance(error, _CacheMissing):
            raise PageExpired() from None
        message = str(error) if isinstance(error, Unavailable) else "本机向量缓存不可用。"
        if not request["offset"]:
            record_error(service, folder, state, message)
        raise Unavailable(message) from None
