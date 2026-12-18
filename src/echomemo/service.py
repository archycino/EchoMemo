"""Shared business operations for local callers and the loopback daemon."""

from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, datetime
from inspect import signature

from . import shared_query, vector_settings
from .vectors import Unavailable
from .shared_access import unavailable
from .briefing import Briefing
from .config import Config, is_valid_path_component
from .contracts import MANAGEMENT_ACTIONS, validate_arguments
from .manage import MemoryManager
from .lookup import browse
from .modules import ModuleRegistry
from .recovery import LibraryStateError, RecoveryPending
from .read_snapshot import read_snapshot
from .scorer import Scorer
from .watcher import MemoryWatcher
from .writer import WriteError, Writer


class EchoMemoService:
    """Use a single writer, scorer and Boot cache for all entry points."""

    def __init__(self, config: Config, modules: ModuleRegistry, *,
                 now: Callable[[], datetime] | None = None, watch: bool = False,
                 shared_enabled: bool = False, library_id: str | None = None, live_index=None):
        self.config = config
        self.modules = modules
        self.now = now or (lambda: datetime.now(UTC))
        self.writer = Writer(config, modules=modules,
                             today=lambda: self.now().astimezone(config.memory.timezone).date())
        self.shared_queries = shared_query.SharedQueries(config, library_id, live_index) if shared_enabled else None
        self.indexer = self.writer.indexer
        self.briefing = Briefing(self.writer, now=self.now)
        self.scorer = Scorer(self.indexer)
        self.manager = MemoryManager(self.writer, briefing=self.briefing)
        self.vector_request = nullcontext
        self.vector_cache = None
        self._vectors = None
        self._watcher = None
        if watch and self.writer.root.is_dir():
            self._vectors = vector_settings.Updates(self)
            self._watcher = MemoryWatcher(self.writer.root, self._vectors.reconcile)
            self._watcher.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None
        if self._vectors is not None:
            self._vectors.stop()
            self._vectors = None
        self.vector_cache = None
        self.briefing.close()

    def invoke(self, tool: str, arguments: Mapping[str, object], *, display_names=False) -> str | dict:
        validated = validate_arguments(tool, arguments)
        try:
            if tool == "memory_recall":
                return self._search(**validated)
            if tool == "memory_browse":
                return self._browse(validated, display_names=display_names)
            return getattr(self, tool)(**validated)
        except RecoveryPending as error:
            raise WriteError("recovery_pending", str(error), tx_id=error.tx_id) from error
        except TimeoutError as error:
            raise WriteError("lock_timeout", str(error)) from error

    def memory_boot(self, *, refresh: bool = False) -> str:
        return self.briefing.build(refresh=refresh).text

    def memory_browse(self, **arguments):
        return self._browse(validate_arguments("memory_browse", arguments))

    def _browse(self, request, *, display_names=False):
        scope = request.pop("scope", None) or "all"
        owner = request.pop("owner", None)
        request.setdefault("offset", 0)
        result = {}
        if owner is None and scope != "shared":
            with self.writer.read_snapshot() as db:
                result = browse(db, **request)
        elif self.shared_queries is None:
            raise unavailable()
        return self._pages(result, scope, owner, request, browsing=True, display_names=display_names)

    def memory_recall(self, *, record_usage=True, explain=False, **arguments):
        return self._search(**validate_arguments("memory_recall", arguments),
                            record_usage=record_usage, explain=explain)

    def _search(
        self, *, queries: Iterable[str], context_hints: Iterable[str] = (), active_files: Iterable[str] = (),
        topics: Iterable[str] = (), folder: str | None = None, status=(), date_from=None, date_to=None,
        layer=None, include_completed=True, intent: str = "auto", top_k: int = 8, offset: int = 0,
        record_usage: bool = True, explain: bool = False,
        scope: str | None = None, owner: str | None = None,
        method: str = "keyword", vector_page: str | None = None, display_names: bool = False,
    ) -> dict:
        if folder is not None and not is_valid_path_component(folder):
            raise WriteError("invalid_arguments", "Invalid memory folder")
        instant = self.now()
        # Materialize iterators once so every library receives the same filters.
        request = dict(queries=tuple(queries), context_hints=tuple(context_hints), active_files=tuple(active_files),
                       topics=tuple(topics), folder=folder, status=tuple(status), date_from=date_from, date_to=date_to,
                       intent=intent, top_k=top_k, offset=offset, now=instant)
        # Frozen experiments still exercise the old internal filters.
        if layer is not None:
            request["layer"] = layer
        if not include_completed:
            request["include_completed"] = False
        if explain:
            request["explain"] = True
        scope = scope or ("self" if method == "vector" and owner is None else "all")
        if method == "vector":
            if scope != "self" or owner is not None:
                raise WriteError("invalid_arguments", "向量仅查本库。不支持共享来源。")
            if not any(q.strip() for q in request["queries"]):
                raise WriteError("invalid_arguments", "请提供查询词。")
            if offset and not vector_page:
                raise WriteError("invalid_arguments", "向量续页缺少 vector_page。")
            try:
                result = vector_settings.recall(self, request, vector_page)
            except vector_settings.PageExpired as error:
                raise WriteError("vector_page_expired", str(error)) from error
            except (Unavailable, OSError, LibraryStateError) as error:
                reason = str(error) if isinstance(error, Unavailable) else "向量设置或缓存不可用。"
                raise WriteError("vector_unavailable", reason) from error
        else:
            result = self._literal_recall(request, scope, owner)
        if record_usage and result["hits"]:
            self.indexer.record_usage([hit["id"] for hit in result["hits"]], "recall_impression", now=instant)
        return self._pages(result, scope, owner, request, method=method, display_names=display_names)

    def _pages(self, result, scope, owner, request, *, browsing=False, method="keyword", display_names=False):
        if scope != "self":
            if self.shared_queries is None:
                result = shared_query.offline(self.config, result)
            else:
                result = self.shared_queries.recall(result, scope, owner, request, browsing=browsing,
                                                    display_names=display_names)
        if request.get("date_from") or request.get("date_to"):
            result["date_filter"] = "按事件区间相交，已排除无日期项。"
        if request.get("topics"):
            result["topics"] = list(request["topics"])
        for page in [result, *result.get("shared", [])]:
            if page.get("next_offset") is None:
                continue
            # Search continuations amend the original call without echoing queries, hints or file paths.
            more = dict(request) if browsing else {}
            more.update(offset=page["next_offset"], scope="self")
            if page.get("owner"):
                more.update(scope="shared", owner=page["owner"])
            if method == "vector":
                more.update(method=method, vector_page=page["vector_page"])
            page["next"] = more
        return result

    def _literal_recall(self, request, scope, owner):
        result = {"hits": [], "topic_overviews": []}
        if owner is None and scope != "shared":
            try:
                with self.writer.read_snapshot() as connection:
                    result = self.scorer.recall(**request, connection=connection, include_next_offset=True)
            except ValueError as error:
                raise WriteError("invalid_arguments", str(error)) from error
        elif self.shared_queries is None:
            raise unavailable()
        return result

    def memory_read(self, node_id: str, *, section_idx: int | None = None, section: str | None = None,
                    record_usage: bool = True,
                    owner: str | None = None, display_names: bool = False, include_wikilinks: bool = False) -> dict:
        if owner is not None:
            if self.shared_queries is None:
                raise unavailable()
            return self.shared_queries.read(owner, node_id, section_idx, section, display_names=display_names,
                                            include_wikilinks=include_wikilinks)
        with self.writer.read_snapshot() as connection:
            result = read_snapshot(connection, self.modules, node_id, section_idx, section)
            if include_wikilinks:
                result["wiki_targets"] = self.indexer.wikilink_targets(connection, result)
        if record_usage:
            self.indexer.record_usage([node_id], "read_open", now=self.now())
        return result

    def memory_write(self, mode: str, **arguments) -> dict:
        from .history import recording
        with recording("memory_write", operation=mode, **(arguments.pop("change", None) or {})):
            return asdict(self.writer.write(mode, **arguments))

    def memory_manage(self, action: str, **arguments) -> dict:
        if action not in MANAGEMENT_ACTIONS:
            raise WriteError("invalid_arguments", "Unknown memory management action")
        from .history import recording
        change = arguments.pop("change", None) or {}
        operation = getattr(self.manager, action)
        provided = {key: value for key, value in arguments.items() if value is not None}
        try:
            signature(operation).bind(**provided)
        except TypeError as error:
            raise WriteError("invalid_arguments", str(error)) from error
        with recording("memory_manage", operation=action, **change):
            result = operation(**provided)
        if action == "list_modules":
            for spec in result["modules"]:
                spec["dynamic_headings"] = list(spec["dynamic_headings"])
                spec["template_sections"] = list(spec["template_sections"])
        return result
