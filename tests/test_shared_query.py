"""Exercise the public six-tool boundary with real, disposable libraries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import json
import sqlite3

import pytest

from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.installer import create_profile
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.share_scope import resolve_role
from echomemo.shared_access import SharedAccess
from echomemo.sharing import Sharing


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    monkeypatch.setattr("echomemo.share_store._default_state_dir", lambda: tmp_path / "state")
    home = tmp_path / "home"
    with ExitStack() as stack:
        def open_role(name):
            config = load_config(create_profile(home, "profiles", name))
            return stack.enter_context(EchoMemoService(config, load_modules(config), shared_enabled=True))

        a, b, c = map(open_role, ("alpha", "beta", "gamma"))
        for service, text in ((a, "I tested the compass at sea."), (b, "My local compass stayed home.")):
            service.memory_write("create", summary="记录摘要", keywords=["记录词"], layer="L_topic", node_id="atlas", title="Atlas", content="Atlas")
            service.memory_write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", node_id="same", title="Compass",
                                 content="## Field\n\n" + text, topics=["atlas"])
        a.memory_write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", node_id="private", title="HiddenCompass",
                       content="compass SECRET")
        yield Sharing(home), a, b, c


def grant(store, scope="topic", node="atlas", owner="alpha", recipient="beta"):
    args = owner, recipient, scope, node
    preview = store.preview(*args)
    return store.grant(*args, expected=preview["version"], preview_token=preview["preview_token"])["grant_id"]


def revoke(store, key):
    store.revoke(key, expected=store.list_grants()["version"])


def search(service, **options):
    return service.invoke("memory_recall", {"queries": ["compass"], **options})


def ref(item):
    return {"owner": item["owner"]}


def activity(service):
    with closing(sqlite3.connect(service.config.data_dir / "index.sqlite")) as db:
        return db.execute("SELECT * FROM usage_events").fetchall()


def test_catalog_pages_follow_visibility_without_recording_opens(libraries):
    store, a, b, _ = libraries
    grant_id = grant(store)
    before = activity(a), activity(b)

    def browse(**options):
        return b.invoke("memory_browse", options)

    assert [r["id"] for r in browse()["shared"][0]["catalog"]] == ["atlas"]
    first = browse(topics_only=False, top_k=1)["shared"][0]
    assert first["next"]["owner"] == first["owner"]
    second = browse(**first["next"])["shared"][0]
    assert {row["id"] for row in first["catalog"] + second["catalog"]} == {"atlas", "same"}
    assert second["next_offset"] is None
    assert all("summary" in row and row["owner"] == first["owner"] for row in first["catalog"])
    details = browse(topics=["atlas"])["shared"][0]
    assert [(r["id"], r["summary"]) for r in details["catalog"]] == [("same", "记录摘要")]
    assert "HiddenCompass" not in json.dumps(browse())
    meta = browse(include_meta=True, topics_only=False, top_k=1)["shared"][0]
    assert meta["next"]["include_meta"] is True
    tail = browse(**meta["next"])["shared"][0]
    assert tail["catalog"][0]["folder"] == "02_Notes"
    assert tail["catalog"][0]["owner"] == meta["owner"]
    assert "HiddenCompass" not in json.dumps([meta, tail])
    with pytest.raises(WriteError):
        browse(top_k=0)
    assert (activity(a), activity(b)) == before
    with pytest.raises(WriteError):
        browse(queries=["compass"])
    revoke(store, grant_id)
    assert browse(**first["next"])["shared"][0]["status"] == "unavailable"
    assert "Compass" not in json.dumps(browse(scope="shared"))


def test_shared_snapshot_releases_owner_lock_and_keeps_authorized_bytes(libraries):
    store, source, recipient, _ = libraries
    grant_id = grant(store)
    owner = resolve_role(store.home, "alpha").key
    access = SharedAccess(recipient.config)
    before = source.memory_read("same")["content_hash"]
    with ThreadPoolExecutor(max_workers=1) as worker:
        with access.snapshot(owner) as snapshot:
            revoke(store, grant_id)
            saved = worker.submit(source.memory_write, "append", node_id="same", expected_hash=before,
                                  content="Written after revocation.").result(timeout=10)
            assert saved["content_hash"] != before
            assert snapshot.view.read("same")["content_hash"] == before
            assert "after revocation" not in snapshot.view.read("same")["body"]
            with pytest.raises(WriteError) as denied:
                with access.snapshot(owner):
                    pytest.fail("A new query cannot use the revoked share")
            assert denied.value.code == "shared_unavailable"


def test_independent_identity_usage_and_nontransitive_read(libraries):
    store, a, b, c = libraries
    before = search(b)
    boot = b.memory_boot()
    original = activity(a)
    grant(store)
    grant(store, "library", "", "beta", "gamma")
    assert search(b, scope="self") == before
    result = search(b, top_k=1)
    assert result["hits"] == [before["hits"][0] | dict(source="self", owner_name="beta", writable=True)]
    group, = result["shared"]
    hit, = group["hits"]
    assert hit["id"] == "same" and hit["owner_name"] == "alpha" and not hit["writable"]
    assert ref(group["topic_overviews"][0]) == ref(hit)
    from echomemo.mcp_server import compact_read, compact_recall
    assert ref(compact_recall(result)["shared"][0]["topic_overviews"][0]) == ref(hit)
    assert "SECRET" not in json.dumps(result)
    assert "stayed home" in b.invoke("memory_read", {"node_id": "same"})["body"]
    remote = b.invoke("memory_read", dict(node_id="same", section="Field", **ref(hit)))
    assert "at sea" in remote["body"] and ref(remote) == ref(hit)
    assert ref(remote["topics"][0]) == ref(hit)
    wire = compact_read(remote)
    assert wire["topics"] == [dict(id="atlas", title="Atlas", status="active", **ref(hit))]
    assert wire["partial"] and "expected_hash" not in wire and "at sea" in wire["body"]
    assert "at sea" not in json.dumps(search(c))
    with pytest.raises(WriteError):
        c.memory_read("same", **ref(hit))
    for tool, args in [("memory_write", dict(mode="append", node_id="same", content="leak")),
                       ("memory_manage", dict(action="list_modules"))]:
        with pytest.raises(WriteError):
            b.invoke(tool, args | ref(hit))
    assert activity(a) == original
    assert b.memory_boot(refresh=True) == boot


def test_overlap_live_pages_and_late_delivery(libraries):
    store, a, b, _ = libraries
    a.memory_write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", node_id="second", title="Other compass",
                   content="compass", topics=["atlas"])
    drawer = grant(store)
    grant(store, "detail", "same")
    page = search(b, scope="shared", top_k=1)
    assert not page["hits"]
    first, = page["shared"]
    assert first["next_offset"] == 1
    follow = dict(top_k=1, offset=1, **ref(first))
    second, = search(b, **follow)["shared"]
    assert second["next_offset"] is None
    assert {first["hits"][0]["id"], second["hits"][0]["id"]} == {"same", "second"}
    late = b.memory_read("same", **ref(first))
    revoke(store, drawer)
    assert late["owner"] == first["owner"]
    assert not b.memory_read("same", **ref(first))["topics"]
    assert search(b, **follow)["shared"][0]["status"] == "ok"
    remaining, = search(b)["shared"]
    assert not remaining["topic_overviews"]
    assert not b.memory_read("same", **ref(remaining))["topics"]
    with pytest.raises(WriteError):
        b.memory_read("private", **ref(remaining))


def test_no_grant_and_offline_never_follow_external_reference(libraries):
    store, _, b, _ = libraries
    with EchoMemoService(b.config, b.modules) as offline:
        assert search(offline) == search(b)
        key = grant(store)
        hit = search(b)["shared"][0]["hits"][0]
        assert search(offline)["shared"] == [{"status": "unavailable"}]
        with pytest.raises(WriteError):
            offline.memory_read("same", **ref(hit))
        revoke(store, key)
        assert "shared" not in search(b)
        grant(store)
        assert b.memory_read("same", **ref(hit))["source"] == "shared"


def test_each_source_is_read_once_and_next_search_respects_revocation(libraries, monkeypatch):
    from echomemo.shared_access import SharedAccess
    store, _, b, c = libraries
    c.memory_write("create", summary="记录摘要", keywords=["记录词"], layer="L_topic", node_id="atlas", title="Compass", content="compass")
    first = grant(store)
    grant(store, owner="gamma")
    calls = []
    original = SharedAccess.snapshot

    from contextlib import contextmanager

    @contextmanager
    def track(access, owner, selection):
        with original(access, owner, selection) as result:
            calls.append(owner)
            if len(calls) == 2:
                revoke(store, first)
            yield result

    monkeypatch.setattr(SharedAccess, "snapshot", track)
    page = search(b)
    assert len(calls) == len(set(calls)) == 2
    assert {g["owner_name"] for g in page["shared"] if g["status"] == "ok"} == {"alpha", "gamma"}
    assert [g["owner_name"] for g in search(b)["shared"]] == ["gamma"]


def test_reciprocal_reads_while_local_usage_opens_and_closes_wal(libraries):
    from concurrent.futures import ThreadPoolExecutor

    store, a, b, _ = libraries
    grant(store)
    grant(store, owner="beta", recipient="alpha")

    def read(pair):
        service, expected = pair
        group, = search(service)["shared"]
        assert group["status"] == "ok" and group["owner_name"] == expected
        assert service.memory_read("same", **ref(group))["owner_name"] == expected
        # Exercise the local usage writer between shared reads of this same library.
        service.memory_read("same")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(read, [(a, "beta"), (b, "alpha")] * 4))


def test_repeated_search_reuses_source_index_without_opening_markdown(libraries, monkeypatch):
    from pathlib import Path
    store, a, b, _ = libraries
    grant(store)
    first, = search(b)["shared"]
    original = Path.open

    def guard(path, *args, **kwargs):
        if path.suffix == ".md" and path.is_relative_to(a.config.memory.memory_dir):
            pytest.fail("Unchanged shared Markdown was reopened")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", guard)
        again, = search(b)["shared"]
        assert again["hits"] == first["hits"]
        assert b.memory_read("same", **ref(again))["source"] == "shared"


def test_offline_source_excludes_new_hardlink_until_file_is_regular_again(libraries, tmp_path):
    store, source, reader, _ = libraries
    grant(store)
    who = ref(search(reader)["shared"][0])
    doc = source.memory_read("same")
    alias = tmp_path / "linked.md"
    alias.hardlink_to(source.writer.root / doc["rel_path"])
    with pytest.raises(WriteError) as denied:
        reader.memory_read("same", **who)
    assert denied.value.code == "shared_unavailable"
    assert reader.memory_read("atlas", **who)["children"] == []
    assert reader.memory_read("same")["body"] != doc["body"]
    alias.unlink()
    assert reader.memory_read("same", **who)["body"] == doc["body"]


def test_live_source_and_unrelated_grants_do_not_invalidate_read(libraries, monkeypatch):
    store, a, b, c = libraries
    grant(store, "detail", "same")
    b.shared_queries.access.live_index = lambda identity: a.indexer
    monkeypatch.setattr("echomemo.shared_access._refresh", lambda _: pytest.fail("live source rescanned"))
    first = search(b)["shared"][0]["hits"][0]
    original = b.memory_read("same", **ref(first))
    grant(store, "library", "", "beta", "gamma")
    a.memory_write("append", node_id="same", expected_hash=original["content_hash"], content="New finding")
    current = b.memory_read("same", **ref(first))
    assert "New finding" in current["body"]
    assert current["content_hash"] != original["content_hash"]


def test_semantic_trial_never_exports_mixed_scope(libraries, tmp_path, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from semantic_trial import Trial

    store, _, b, _ = libraries
    key = grant(store)
    trial = Trial(b, tmp_path / "unused", lambda texts: pytest.fail("unexpected export"))
    result = trial.search("compass", scope="all")
    assert result["mode"] == "literal"
    assert result["hits"][0]["id"] == result["shared"][0]["hits"][0]["id"] == "same"
    owner = result["shared"][0]["owner"]
    assert "sea" in b.memory_read("same", owner=owner)["body"]
    revoke(store, key)
    assert not trial.search("compass", scope="all").get("shared")
    with pytest.raises(WriteError):
        b.memory_read("same", owner=owner)
