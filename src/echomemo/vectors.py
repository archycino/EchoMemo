"""Derived self-library embeddings. The common scorer owns ranking and delivery."""
from contextlib import contextmanager, nullcontext
from functools import partial
from hashlib import sha256
from itertools import batched
import json
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from .indexer import search_fields
from .tokenizer import normalize_text
from .recall_state import Unavailable


def unit(values):
    if not isinstance(values, list) or not all(type(x) in (float, int) for x in values):
        raise Unavailable("向量数据格式无效。")
    length = math.hypot(*values)
    if not length or not math.isfinite(length):
        raise Unavailable("向量长度为零或非有限值。")
    return [x / length for x in values]


def encode(client, texts):
    try:
        rows = client(texts)
        if len(rows) != len(texts):
            raise Unavailable("向量响应的条数与请求不符。")
        return [unit(row) for row in rows]
    except Unavailable:
        raise
    # Provider bodies, URLs and exception text may contain credentials or memory.
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        reason = {401: "认证失败", 403: "拒绝访问", 429: "请求受限"}.get(status, "请求失败")
        raise Unavailable(f"向量接口{reason}（HTTP {status}）。") from None
    except httpx.TimeoutException:
        raise Unavailable("向量接口请求超时。") from None
    except httpx.HTTPError:
        raise Unavailable("与向量接口通信失败。") from None
    except (ValueError, TypeError, KeyError, OverflowError, IndexError, AttributeError):
        raise Unavailable("向量接口返回的数据格式无效。") from None


class Endpoint:
    def __init__(self, url, model, key=None):
        parsed = httpx.URL(url)
        if not parsed.host or (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.host in
                {"localhost", "127.0.0.1", "::1"})) or parsed.userinfo or parsed.query or parsed.fragment:
            raise ValueError("Use a credential-free HTTPS endpoint or loopback")
        self.identity = [url, model]
        self.key = key
        self.tokens = 0
        self.calls = 0

    def __call__(self, texts):
        post = partial(httpx.post, timeout=15, follow_redirects=False, trust_env=False)
        return self._send(post, texts)

    @contextmanager
    def session(self):
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
            yield partial(self._send, client.post)

    def _send(self, post, texts):
        url, model = self.identity
        self.calls += 1
        response = post(url, headers={"Authorization": "Bearer " + self.key} if self.key else {},
                        json=dict(model=model, input=texts, encoding_format="float"))
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise Unavailable("向量接口返回的数据格式无效。")
        if payload.get("model", model) != model:
            raise Unavailable("向量接口返回的模型与配置不符。")
        rows = sorted(payload["data"], key=lambda row: row["index"])
        if [r["index"] for r in rows] != list(range(len(texts))):
            raise Unavailable("向量响应的条目编号与请求不符。")
        usage = (payload.get("usage") or {}).get("total_tokens")
        self.tokens = self.tokens + usage if self.tokens is not None and isinstance(usage, int) else None
        return [r["embedding"] for r in rows]


def save_json(target, data):
    temp = NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf8")
    path = Path(temp.name)
    try:
        with temp:
            json.dump(data, temp)
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


def passages(text):
    start = 0
    while True:
        yield text[start:start + 360]
        if start + 360 >= len(text):
            return
        start += 320


class VectorIndex:

    def __init__(self, service, cache: Path, client=None, *, prefix="", guard=lambda: None):
        self.service, self.cache, self.client = service, cache, client
        self.prefix = prefix
        self.guard = guard

    def embed(self, texts, *, client=None):
        self.guard()
        return encode(self.client if client is None else client, texts)

    def source(self, db):
        rows = db.execute("SELECT node_id,rel_path,content_hash,title,keywords_json,summary,snapshot,"
                          "headings_json,body_markdown FROM nodes ORDER BY node_id")
        docs, hashes = {}, {}
        for identifier, path, digest, title, keywords, summary, scene, headings, body in rows:
            fields = search_fields(title, json.loads(keywords), summary, scene, json.loads(headings), body)
            text = "\n".join(field.strip() for field in fields if field.strip())
            docs[identifier] = text
            hashes[identifier] = [path, digest, sha256(text.encode()).hexdigest()]
        revision, _ = self.service.indexer.revisions(connection=db)
        return dict(identity=self.identity(), hashes=hashes, revision=revision), docs

    def identity(self):
        return [str(self.service.writer.root.resolve()), self.client.identity, "passages-v3", self.prefix]

    def snapshot(self):
        return self.service.writer.read_snapshot()

    def load(self):
        try:
            data = json.loads(self.cache.read_text("utf8"))
            source = data["source"]
            if not isinstance(source["identity"], list) or not isinstance(source["hashes"], dict):
                raise ValueError("invalid index source")
            vectors = {k: [unit(v) for v in parts] for k, parts in data["vectors"].items()}
            if any(not parts or any(len(v) != data["dimension"] for v in parts) for parts in vectors.values()):
                raise Unavailable("向量维度不一致。")
            return source, vectors
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            raise Unavailable("向量索引缺失或损坏。") from None

    def build(self, *, rebuild=False, stopped=None):
        if self.client is None:
            raise Unavailable("disabled")
        with self.snapshot() as db:
            source, docs = self.source(db)
        vectors = {}
        if not rebuild:
            try:
                old, saved = self.load()
                if old == source and saved.keys() == docs.keys():
                    return dict(encoded=0, total=len(docs),
                                dimension=len(next(iter(saved.values()))[0]) if saved else 0)
                if old["identity"] == source["identity"]:
                    vectors = {k: saved[k] for k in docs if k in saved and
                               old["hashes"].get(k) == source["hashes"][k]}
            except Unavailable:
                pass
        pending = [k for k in docs if k not in vectors]
        # Cover the tail and overlap boundaries. Character counts are not token guarantees.
        if pending:
            chunks = ((key, part) for key in pending for part in passages(docs[key]))
            session = self.client.session() if isinstance(self.client, Endpoint) else nullcontext(self.client)
            with session as client:
                for batch in batched(chunks, 8):
                    if stopped is not None and stopped.is_set():
                        raise Unavailable("后台更新已停止。")
                    rows = self.embed([text for _, text in batch], client=client)
                    for (key, _), vector in zip(batch, rows, strict=True):
                        vectors.setdefault(key, []).append(vector)
        sizes = {len(v) for parts in vectors.values() for v in parts}
        if len(sizes) > 1:
            raise Unavailable("向量维度不一致。")
        data = dict(source=source, dimension=next(iter(sizes), 0), vectors=vectors)
        if stopped is not None and stopped.is_set():
            raise Unavailable("后台更新已停止。")
        # Even the initial build can overlap edits. Readers exclude obsolete
        # entries, and the queued update reuses the completed embeddings.
        self.publish(data)
        return dict(encoded=len(pending), total=len(docs), dimension=data["dimension"])

    def publish(self, data):
        self.guard()
        save_json(self.cache, data)
        try:
            self.guard()
        except Unavailable:
            # A revoked grant has a unique cache path, never reused by a later grant.
            self.cache.unlink(missing_ok=True)
            raise

    def prepare(self, vectors, request):
        terms = sorted({normalize_text(t) for t in request["queries"] + request["context_hints"]} - {""})
        queries = {}
        if vectors:
            rows = self.embed([self.prefix + t for t in terms])
            if any(len(q) != len(next(iter(vectors.values()))[0]) for q in rows):
                raise Unavailable("向量维度不一致。")
            queries = dict(zip(terms, rows, strict=True))

        def match(terms, candidates):
            scores, details = {}, {}
            for term in sorted(terms & queries.keys()):
                for key, parts in vectors.items():
                    if candidates is not None and key not in candidates:
                        continue
                    cosine = min(1.0, max(math.sumprod(queries[term], v) for v in parts))
                    # Positive similarity on the common 0–100 scale. No fitted cutoff.
                    if cosine * 100 > scores.get(key, 0):
                        scores[key] = cosine * 100
                        details[key] = dict(term=term, cosine=cosine)

            return scores, lambda page: {i: details[i] for i in page if i in details}

        return match
