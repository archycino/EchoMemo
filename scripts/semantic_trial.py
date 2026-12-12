"""Disposable benchmark adapter around the product vector index."""
from echomemo.indexer import read_open_counts
from echomemo.vectors import Endpoint, Unavailable, VectorIndex

__all__ = ["Endpoint", "Trial", "Unavailable"]


class Trial(VectorIndex):
    pages = None

    def snapshot(self):
        # These isolated trials edit Markdown directly without a watcher.
        self.service.writer.reconcile()
        return super().snapshot()

    def publish(self, data):
        # A fixed benchmark must compare the same corpus throughout a run.
        with self.snapshot() as db:
            if self.source(db)[0] != data["source"]:
                raise Unavailable("建立向量索引期间原文已变化。")
        super().publish(data)

    def clear(self):
        self.pages = None
        self.cache.unlink(missing_ok=True)

    def search(self, query, *, limit=5, offset=0, scope="self", owner=None, literal=False,
               context_hints=(), active_files=(), topics=(), folder=None, layer=None,
               include_completed=True, intent="auto", explain=False):
        queries = (query,) if isinstance(query, str) else tuple(query)
        if limit < 1 or offset < 0 or not any(q.strip() for q in queries):
            raise ValueError("Expected query and valid page")
        request = dict(queries=queries, context_hints=tuple(context_hints), active_files=tuple(active_files),
                       topics=tuple(topics), folder=folder, layer=layer, include_completed=include_completed,
                       intent=intent, explain=explain)
        if scope != "self" or owner is not None:
            reason = "shared scope has no export grant"
        elif self.client is None or literal:
            reason = "disabled" if self.client is None else "explicit literal"
        else:
            try:
                return self.semantic(request, limit, offset)
            except Unavailable as error:
                reason = str(error)
        self.pages = None
        if offset and not literal:
            raise ValueError("Restart search after mode or snapshot change")
        self.service.writer.reconcile()
        result = self.service._search(**request, scope=scope, owner=owner,
                                      top_k=limit, offset=offset, record_usage=False)
        return dict(result, mode="literal", reason=reason)

    def semantic(self, request, limit, offset):
        with self.snapshot() as db:
            source, _ = self.source(db)
        if offset:
            if not self.pages or self.pages[:2] != (source, request):
                raise ValueError("Restart search after mode or snapshot change")
            _, _, match, now, opens = self.pages
        else:
            self.pages = None
            old, vectors = self.load()
            if old != source or vectors.keys() != source["hashes"].keys():
                raise Unavailable("向量索引已过期或不完整。")
            match = self.prepare(vectors, request)
            now = self.service.now()
        with self.snapshot() as db:
            if self.source(db)[0] != source:
                raise Unavailable("changed during search")
            current = read_open_counts(db, now)
            if offset and current != opens:
                raise ValueError("Restart search after ranking changed")
            result = self.service.scorer.recall(**request, connection=db, content_match=match,
                                          top_k=limit, offset=offset, now=now, include_next_offset=True)
        self.pages = source, request, match, now, current
        return dict(result, mode="semantic")
