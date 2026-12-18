import base64
from concurrent.futures import ThreadPoolExecutor
import ctypes
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
from threading import Event, Thread
from time import monotonic, sleep

from fastapi.testclient import TestClient
import httpx
import pytest

from echomemo import vector_settings
from echomemo.config import load_config
from echomemo.daemon import _CALL, _CONFIG_HEADER, _LIBRARY_HEADER, create_daemon_app
from echomemo.errors import WriteError
from echomemo.installer import create_profile
from echomemo.mcp_server import MCPDispatcher, compact_recall
from echomemo.modules import load_modules
from echomemo.recovery import existing_library_id, file_lock
from echomemo.service import EchoMemoService


def wait_for(predicate):
    deadline = monotonic() + 10
    while not predicate():
        assert monotonic() < deadline, "background index did not catch up"
        sleep(0.05)


def mock_provider(monkeypatch, respond):
    monkeypatch.setattr(httpx, "post", respond)
    post = httpx.Client.post

    def route(client, url, **kw):
        if httpx.URL(url).host == "example.invalid":
            return respond(url, follow_redirects=client.follow_redirects, **kw)
        return post(client, url, **kw)

    monkeypatch.setattr(httpx.Client, "post", route)


@pytest.fixture
def live_panel(tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "state"))
    config = load_config(create_profile(tmp_path / "home", "profiles", "north"))
    notes = config.memory.memory_dir / "02_Notes"
    notes.mkdir(exist_ok=True)
    (notes / "long.md").write_text("---\nid: long\ntitle: Old\n---\n" + "雨" * 900 + "终点", encoding="utf8")
    (notes / "other.md").write_text("---\nid: other\ntitle: Other\n---\nCloud", encoding="utf8")
    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin,
                    headers={"origin": origin, "x-echomemo-panel": "1"}) as client:
        role, = client.post("/panel/roles", json={}).json()
        binding = {k: role[k] for k in ("library", "fingerprint")}
        yield config, client, binding


@pytest.fixture
def panel(live_panel):
    config, client, binding = live_panel

    def post(action=None, **kw):
        path = "/panel/recall-settings"
        data = dict(binding)
        if action:
            path += "/save"
            data.update(action=action, revision="", url="https://example.invalid/v1/embeddings", model="sample")
        return client.post(path, json=data | kw)

    return config, post


@pytest.fixture
def requests_sent(monkeypatch):
    sent = []

    def embed(url, **kw):
        payload = kw["json"]
        sent.append(payload)
        rows = [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(payload["input"])]
        return httpx.Response(200, request=httpx.Request("POST", url), json={"data": rows})

    mock_provider(monkeypatch, embed)
    return sent


def test_failed_grant_save_keeps_current_model_and_cache(panel, monkeypatch, requests_sent):
    _, post = panel
    first = post("enable", authorized=True).json()

    def full(*args):
        raise OSError("private storage path")

    monkeypatch.setattr(vector_settings, "save_json", full)
    response = post("enable", revision=first["revision"], model="other", authorized=True)
    assert response.is_error and "private" not in response.text
    assert post().json() == first
    assert [p["input"] for p in requests_sent if p["model"] == "other"] == [["The library opens in spring."]]


def test_grant_survives_index_timeout_and_watcher_can_catch_up(panel, monkeypatch, requests_sent):
    config, post = panel

    def busy(*args, **kwargs):
        raise TimeoutError("private lock path")

    with monkeypatch.context() as blocked:
        blocked.setattr(vector_settings, "file_lock", busy)
        response = post("enable", authorized=True)
        assert [p["input"] for p in requests_sent] == [["The library opens in spring."]]
    saved = vector_settings.settings(vector_settings.directory(config))
    assert saved["enabled"]
    assert response.is_success, response.text
    state = response.json()
    assert state["enabled"] and state["revision"] == saved["revision"]
    assert not state["ready"] and "超时" in state["error"] and "private" not in response.text
    (config.memory.memory_dir / "02_Notes/new.md").write_text("---\nid: new\n---\nNew entry", encoding="utf8")
    # The previous two documents can be ready before the watcher sees the new file.
    wait_for(lambda: (s := post().json())["total"] == 3 and s["ready"])
    assert any("New entry" in text for p in requests_sent for text in p["input"])
    assert not post().json()["error"]


def test_index_failure_does_not_hide_grant_or_prevent_disable(panel, monkeypatch, requests_sent):
    from echomemo.writer import Writer

    _, post = panel

    def unavailable(*args, **kwargs):
        raise WriteError("lock_timeout", "private details")

    with monkeypatch.context() as blocked:
        blocked.setattr(Writer, "reconcile", unavailable)
        blocked.setattr(Writer, "read_snapshot", unavailable)
        state = post("enable", authorized=True).json()
        assert state["enabled"] and state["error"] and "private" not in state["error"]
        fresh = post().json()
        assert fresh["enabled"] and fresh["error"] and not fresh["ready"]
        assert not post("disable", revision=state["revision"]).json()["enabled"]
    assert len(requests_sent) == 1


@pytest.mark.parametrize("action", ["enable", "disable"])
def test_busy_old_cache_does_not_undo_grant_change(panel, monkeypatch, requests_sent, action):
    config, post = panel
    first = post("enable", authorized=True, key="old-key" if os.name == "nt" else "").json()
    folder = vector_settings.directory(config)
    old = vector_settings.cache(folder, first)
    other = folder / "other.json"
    other.touch()
    unlink = Path.unlink

    def busy(path, **kwargs):
        if path == old:
            raise PermissionError("busy")
        return unlink(path, **kwargs)

    with old.open("rb"), monkeypatch.context() as blocked:
        if os.name != "nt":  # Windows prevents unlink while the reader is open.
            blocked.setattr(Path, "unlink", busy)
        response = post(action, revision=first["revision"], model="second", authorized=True)
    saved = vector_settings.settings(folder)
    assert saved["enabled"] == (action == "enable") and saved["revision"] != first["revision"]
    assert response.is_success, response.text
    state = response.json()
    assert state["enabled"] == saved["enabled"] and state["revision"] == saved["revision"]
    assert state["cleanup_pending"] and post().json()["cleanup_pending"] and old.exists()
    if state["enabled"]:
        assert state["ready"] and state["model"] == requests_sent[-1]["model"] == "second"
    else:
        assert not saved["secret"] and not state["has_key"]
    before = len(requests_sent)
    assert post("cleanup", revision=first["revision"]).is_error
    cleaned = post("cleanup", revision=state["revision"]).json()
    assert not cleaned["cleanup_pending"] and not old.exists() and other.exists()
    assert cleaned["revision"] == saved["revision"] and len(requests_sent) == before
    assert cleaned["ready"] == state["enabled"]


def test_live_role_switches_without_reconnect(panel, monkeypatch):
    config, post = panel
    sent = []
    key = "test-private-value" if os.name == "nt" else ""

    def embed(url, **kw):
        assert not kw["follow_redirects"]
        if key:
            assert kw["headers"]["Authorization"] == "Bearer " + key
        rows = kw["json"]["input"]
        sent.append(rows)
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"data": [dict(index=i, embedding=[1, 0] if
                                    ("终点" in t or t == "destination") else [1, 1]) for i, t in enumerate(rows)]})

    mock_provider(monkeypatch, embed)
    with MCPDispatcher(config, load_modules(config), online=False) as dispatcher:
        def recall(**kw):
            return compact_recall(dispatcher.call("memory_recall", dict(queries=["destination"], method="vector") | kw))

        def check_boot():
            # Both searchable notes lack dates. Only the dated opening belongs in this briefing.
            before = datetime.now(UTC).date()
            boot = dispatcher.call("memory_boot", {})
            assert boot in {
                f"<inner_memory>\n{config.persona.opening}\n当前日期：{day}（UTC）\n</inner_memory>"
                for day in (before, datetime.now(UTC).date())
            }

        check_boot()
        assert not post().json()["enabled"]
        with pytest.raises(WriteError, match="^本角色未启用向量。$"):
            recall()
        invalid = post("enable", key="never-echo", authorized={"unexpected": "never-echo"})
        assert invalid.is_error and "never-echo" not in invalid.text
        assert post("enable", key=key).is_error and not sent
        assert post("test", key=key).json()["dimension"] == 2
        assert sent == [["The library opens in spring."]]
        response = post("enable", key=key, authorized=True)
        state = response.json()
        assert state["ready"] and state["indexed"] == 2, state
        if key:
            assert key not in response.text
            assert key not in (vector_settings.directory(config) / "settings.json").read_text()
        check_boot()
        before = len(sent)
        assert recall(method="keyword", queries=["Old"])["hits"][0]["node_id"] == "long"
        assert dispatcher.call("memory_browse", {"topics_only": False})["catalog"]
        with pytest.raises(WriteError):
            recall(scope="all")
        assert len(sent) == before
        first = recall(top_k=1)
        assert first["method"] == "vector" and first["hits"][0]["node_id"] == "long"
        assert "id" not in first["hits"][0] and "date" not in first["hits"][0]
        assert len(first["hits"]) == 1
        page = dict(top_k=1, offset=1, vector_page=first["vector_page"])
        assert recall(**page)["hits"][0]["node_id"] == "other"
        before = len(sent)
        for changed in (dict(queries=["renamed"]), dict(context_hints=["new clue"])):
            with pytest.raises(WriteError) as expired:
                recall(**(page | changed))
            assert expired.value.code == "vector_page_expired"
        assert len(sent) == before
        dispatcher.call("memory_read", {"node_id": "other"})
        assert recall(**page)["hits"][0]["node_id"] == "other"
        current = dispatcher.call("memory_read", {"node_id": "long"})
        assert recall(**page)["hits"][0]["node_id"] == "other"
        assert sent[before:] == [["destination"], ["destination"]]
        first_after_read = recall(top_k=1)
        assert first_after_read["vector_page"] == first["vector_page"]
        monkeypatch.setattr(httpx, "post", lambda *a, **kw: (_ for _ in ()).throw(httpx.ReadTimeout("secret")))
        with pytest.raises(WriteError) as temporary:
            recall(**page)
        assert temporary.value.code == "vector_unavailable"
        assert not post().json()["error"]
        monkeypatch.setattr(httpx, "post", embed)
        moved = dispatcher.call("memory_manage", dict(action="trash", node_id="long",
            expected_hash=current["content_hash"], reason="检查旧向量"))
        assert "long" not in {hit["node_id"] for hit in recall()["hits"]}
        dispatcher.call("memory_manage", dict(action="trash_restore", entry_id=moved["entry_id"],
            expected_hash=current["content_hash"]))
        wait_for(lambda: post().json()["ready"] and post().json()["indexed"] == 2)
        assert recall(top_k=1)["hits"][0]["node_id"] == "long"
        path = config.memory.memory_dir / "02_Notes/long.md"
        path.write_text("---\nid: long\ntitle: Old\n---\nChanged", encoding="utf8")
        wait_for(lambda: any("Changed" in t for batch in sent for t in batch) and post().json()["ready"])
        before = len(sent)
        with pytest.raises(WriteError) as expired:
            recall(**page)
        assert expired.value.code == "vector_page_expired"
        assert len(sent) == before
        assert recall()["method"] == "vector"
        assert sum("Changed" in t for batch in sent for t in batch) == 1
        current_page = recall(top_k=1)["next"]
        assert post("rebuild", revision=state["revision"]).json()["ready"]
        before = len(sent)
        with pytest.raises(WriteError) as expired:
            recall(top_k=1, **current_page)
        assert expired.value.code == "vector_page_expired" and len(sent) == before
        monkeypatch.setattr(httpx, "post", lambda *a, **kw: (_ for _ in ()).throw(httpx.ReadTimeout("secret")))
        with pytest.raises(WriteError) as failure:
            recall(queries=["Old"])
        assert failure.value.code == "vector_unavailable"
        assert str(failure.value) == "向量接口请求超时。"
        assert post().json()["error"]
        check_boot()
        assert recall(method="keyword", queries=["Old"])["hits"][0]["node_id"] == "long"
        monkeypatch.setattr(httpx, "post", embed)
        assert recall()["method"] == "vector"
        assert not post().json()["error"]
        assert post("disable").is_error
        assert not post("disable", revision=state["revision"]).json()["enabled"]
        check_boot()
        with pytest.raises(WriteError, match="^本角色未启用向量。$"):
            recall()
        with pytest.raises(WriteError) as expired:
            recall(**page)
        assert expired.value.code == "vector_page_expired"
        assert [p.name for p in vector_settings.directory(config).glob("*.json")] == ["settings.json"]


def test_edit_during_initial_build_reuses_completed_embeddings(panel, monkeypatch):
    config, post = panel
    batches = []
    with EchoMemoService(config, load_modules(config)) as editor:
        def embed(url, **kw):
            texts = kw["json"]["input"]
            batches.append(texts)
            if len(batches) == 2:  # The sample succeeded. The first document batch is in flight.
                editor.memory_write("create", title="Added", summary="New note",
                                    keywords=["addition"], content="Written during indexing")
            return httpx.Response(200, request=httpx.Request("POST", url), json={
                "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
            })

        mock_provider(monkeypatch, embed)
        state = post("enable", authorized=True).json()
        assert not state["error"]
        wait_for(lambda: post().json()["ready"])
        assert len(batches) == 3
        assert len(batches[-1]) == 1 and "Written during indexing" in batches[-1][0]


def test_slow_background_update_never_blocks_search_or_reuses_changed_text(panel, monkeypatch):
    config, post = panel
    started, release = Event(), Event()
    sent = []

    def embed(url, **kw):
        texts = kw["json"]["input"]
        sent.append(texts)
        if any("Replacement" in t for t in texts):
            started.set()
            assert release.wait(15)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    assert post("enable", authorized=True).json()["ready"]
    with EchoMemoService(config, load_modules(config), watch=True) as service:
        def search(**kw):
            return service.memory_recall(**(dict(method="vector", queries=["query"], record_usage=False) | kw))

        assert len(search()["hits"]) == 2
        old_page = search(top_k=1)["next"]
        path = config.memory.memory_dir / "02_Notes/long.md"
        try:
            path.write_text("---\nid: long\ntitle: Old\n---\nReplacement", encoding="utf8")
            assert started.wait(10)  # No query or panel refresh initiated the update.
            new = service.memory_write("create", title="New", summary="Added", keywords=["new"], content="Fresh")
            before = len(sent)
            with pytest.raises(WriteError) as expired:
                search(top_k=1, **old_page)
            assert expired.value.code == "vector_page_expired" and len(sent) == before
            result = search()
            assert sent[before:] == [["query"]]
            assert "vector_notice" in result
            assert [h["id"] for h in result["hits"]] == ["other"]
            assert service.memory_recall(queries=["Fresh"])["hits"][0]["id"] == new["id"]
        finally:
            release.set()
        wait_for(lambda: post().json()["ready"])
        result = search()
        assert "vector_notice" not in result
        assert {h["id"] for h in result["hits"]} == {"long", "other", new["id"]}
        before = len(sent)
        path.unlink()
        wait_for(lambda: (s := post().json())["total"] == 2 and s["ready"])
        assert len(sent) == before
        assert "long" not in {h["id"] for h in search()["hits"]}


def test_damaged_index_does_not_block_settings_or_revoke(panel, monkeypatch):
    config, post = panel

    def embed(url, **kw):
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(kw["json"]["input"])]
        })

    mock_provider(monkeypatch, embed)
    state = post("enable", authorized=True).json()
    assert state["ready"]
    folder = vector_settings.directory(config)
    cache = vector_settings.cache(folder, state)
    # Keep the startup worker from repairing the fixture before the panel sees it.
    # Neither status nor revocation should need the index builder's lock.
    with file_lock(folder / "update.lock"):
        cache.write_text('{"source": {}, "vectors": {}}', encoding="utf8")
        status = post().json()
        assert status["enabled"] and not status["ready"] and "损坏" in status["error"]
        assert not post("disable", revision=state["revision"]).json()["enabled"]
        assert not cache.exists()


def test_failed_background_batch_keeps_old_entries_and_manual_rebuild_recovers(panel, monkeypatch):
    config, post = panel
    batches = []
    offline = Event()

    def embed(url, **kw):
        texts = kw["json"]["input"]
        batches.append(texts)
        if offline.is_set() and any("Updated" in t for t in texts):
            raise httpx.ReadTimeout("private")
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    state = post("enable", authorized=True).json()
    offline.set()
    path = config.memory.memory_dir / "02_Notes/other.md"
    path.write_text("---\nid: other\ntitle: Updated\n---\nNew body", encoding="utf8")
    wait_for(lambda: "超时" in post().json()["error"])
    with EchoMemoService(config, load_modules(config)) as reader:
        before = len(batches)
        result = reader.memory_recall(method="vector", queries=["query"])
        assert batches[before:] == [["query"]]
        assert [h["id"] for h in result["hits"]] == ["long"]
        assert "vector_notice" in result and "超时" in post().json()["error"]
        offline.clear()
        rebuilt = post("rebuild", revision=state["revision"]).json()
        assert rebuilt["ready"] and not rebuilt["error"]
        result = reader.memory_recall(method="vector", queries=["query"])
        assert len(result["hits"]) == 2 and "vector_notice" not in result

        def unexpected(*args, **kwargs):
            pytest.fail("warm search must not scan files, load the index again or rebuild it")

        with monkeypatch.context() as check:
            check.setattr(reader.writer, "reconcile", unexpected)
            for name in ("load", "source", "build"):
                check.setattr(vector_settings.VectorIndex, name, unexpected)
            assert len(reader.memory_recall(method="vector", queries=["query"])["hits"]) == 2


def test_disable_during_background_batch_stops_later_sends(panel, monkeypatch):
    config, post = panel
    started, release, finished = Event(), Event(), Event()
    sent = []
    build = vector_settings.VectorIndex.build

    def observe(*args, **kwargs):
        try:
            return build(*args, **kwargs)
        finally:
            finished.set()

    def embed(url, **kw):
        texts = kw["json"]["input"]
        sent.append(texts)
        if any("Pending" in t for t in texts):
            started.set()
            assert release.wait(15)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    state = post("enable", authorized=True).json()
    monkeypatch.setattr(vector_settings.VectorIndex, "build", observe)
    path = config.memory.memory_dir / "02_Notes/other.md"
    path.write_text("---\nid: other\ntitle: Pending\n---\n" + "x" * 4000, encoding="utf8")
    try:
        assert started.wait(10)
        finished.clear()
        count = len(sent)
        assert not post("disable", revision=state["revision"]).json()["enabled"]
    finally:
        release.set()
    assert finished.wait(10)
    assert len(sent) == count
    assert not vector_settings.cache(vector_settings.directory(config), state).exists()


@pytest.mark.parametrize("change", ["config", "delete", "disable"])
def test_in_flight_query_releases_role_and_discards_invalid_result(live_panel, panel, monkeypatch, change):
    config, client, binding = live_panel
    _, post = panel
    started, release = Event(), Event()
    sent = []

    def embed(url, **kw):
        texts = kw["json"]["input"]
        if texts == ["blocked query"]:
            sent.append(texts)
            started.set()
            assert release.wait(15)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    state = post("enable", authorized=True, key="private-key" if os.name == "nt" else "").json()
    assert state["ready"]
    folder = vector_settings.directory(config)
    request = client.build_request("POST", _CALL,
        headers={_LIBRARY_HEADER: binding["library"], _CONFIG_HEADER: binding["fingerprint"]},
        json=dict(tool="memory_recall", arguments=dict(queries=["blocked query"], method="vector")))
    del request.headers["origin"]
    with ThreadPoolExecutor(max_workers=2) as workers:
        deferred = workers.submit(client.send, request)
        try:
            assert started.wait(5)
            view = workers.submit(client.post, "/panel/view", json=dict(binding, node="long"))
            assert view.result(timeout=5).json()["doc"]["id"] == "long"
            if change == "config":
                original = config.path.read_text(encoding="utf8")
                revised = original.replace('self_name = "north"', 'self_name = "North revised"')
                assert revised != original
                config.path.write_text(revised, encoding="utf8")
            elif change == "delete":
                deleted = client.post("/panel/roles/delete", json=dict(binding, name="north"))
                assert deleted.is_success and not deleted.json()["warning"]
                assert not folder.exists() and not config.path.exists()
            else:
                assert not post("disable", revision=state["revision"]).json()["enabled"]
                assert not vector_settings.cache(folder, state).exists()
        finally:
            release.set()
        response = deferred.result(timeout=10)
    error = response.json()["error"]
    assert error["code"] == ("vector_unavailable" if change == "disable" else "binding_unavailable")
    assert "value" not in response.json() and sent == [["blocked query"]]
    if change == "delete":
        assert not folder.exists() and not config.path.exists()
    if change == "disable":
        assert not vector_settings.cache(folder, state).exists()
        assert not vector_settings.settings(folder)["secret"]


def test_copy_move_and_return_keep_vector_grant_at_original_library_path(tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "state"))
    config = load_config(create_profile(tmp_path / "home", "profiles", "north"))
    role = config.path.parent
    notes = config.memory.memory_dir / "02_Notes"
    notes.mkdir(exist_ok=True)
    (notes / "entry.md").write_text("---\nid: entry\n---\nOriginal", encoding="utf8")
    sent = []

    def embed(url, **kw):
        texts = kw["json"]["input"]
        sent.extend(texts)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin,
                    headers={"origin": origin, "x-echomemo-panel": "1"}) as client:
        selected, = client.post("/panel/roles", json={}).json()
        enabled = client.post("/panel/recall-settings/save", json=dict(
            library=selected["library"], fingerprint=selected["fingerprint"], action="enable",
            revision="", authorized=True, url="https://example.invalid/embed", model="sample",
        )).json()
        assert enabled["ready"]

    folder = vector_settings.directory(config)
    copy = tmp_path / "copy" / "profiles" / "north"
    move = tmp_path / "move" / "profiles" / "north"
    shutil.copytree(role, copy)
    move.parent.mkdir(parents=True)
    role.rename(move)
    for path in (copy, move):
        relocated = load_config(path / "config.toml")
        identity = existing_library_id(relocated.memory.memory_dir, relocated.role_key)
        assert identity == selected["library"]
        assert vector_settings.directory(relocated) != folder
        with EchoMemoService(relocated, load_modules(relocated)) as reader:
            assert reader.memory_read("entry")["body"] == "Original"
            assert not vector_settings.status(reader)["enabled"]
            with pytest.raises(WriteError, match="本角色未启用向量"):
                reader.memory_recall(queries=["Original"], method="vector")
    move.rename(role)
    with EchoMemoService(config, load_modules(config)) as reader:
        assert vector_settings.status(reader)["ready"]
        assert folder.is_dir()
        with monkeypatch.context() as redirected:
            for name in ("LOCALAPPDATA", "XDG_STATE_HOME"):
                redirected.setenv(name, str(tmp_path / "other-state"))
            assert not vector_settings.status(reader)["enabled"]
    assert len(sent) == 2


def test_deleting_role_during_rebuild_does_not_publish_late_cache(live_panel, panel, monkeypatch):
    config, client, binding = live_panel
    _, post = panel
    (config.memory.memory_dir / "02_Notes" / "long.md").write_text(
        "---\nid: long\ntitle: Old\n---\n" + "x" * 4000, encoding="utf8")
    blocked, release = Event(), Event()
    batches = []
    rebuild = False

    def embed(url, **kw):
        texts = kw["json"]["input"]
        if rebuild:
            batches.append(texts)
            blocked.set()
            assert release.wait(15)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    state = post("enable", authorized=True, key="private-key" if os.name == "nt" else "").json()
    assert state["ready"]
    folder = vector_settings.directory(config)
    settings_path = folder / "settings.json"
    cache_path = vector_settings.cache(folder, state)
    rebuild = True
    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = workers.submit(post, "rebuild", revision=state["revision"])
        try:
            assert blocked.wait(5)
            deleted = workers.submit(client.post, "/panel/roles/delete", json=dict(binding, name="north"))
            response = deleted.result(timeout=5)
            assert response.is_success and not config.path.exists()
            # The update lock may still be open while the provider is blocked.
            assert not settings_path.exists() and not cache_path.exists()
        finally:
            release.set()
        assert pending.result(timeout=10).is_error
    assert not settings_path.exists() and not cache_path.exists()
    assert not config.path.exists() and len(batches) == 1


def test_vector_paging_uses_current_scores_after_reading_a_tied_item(panel, monkeypatch):
    config, post = panel
    sent = []

    def embed(url, **kw):
        texts = kw["json"]["input"]
        sent.append(texts)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [dict(index=i, embedding=[1, 0]) for i, _ in enumerate(texts)]
        })

    mock_provider(monkeypatch, embed)
    state = post("enable", authorized=True).json()
    assert state["ready"]
    with EchoMemoService(config, load_modules(config)) as service:
        query = dict(queries=["query"], top_k=1)
        first = service.memory_recall(**query, method="vector")
        assert [hit["id"] for hit in first["hits"]] == ["long"]
        before = len(sent)
        service.memory_read("other")
        live_page = service.memory_recall(**query, **first["next"])
        assert [hit["id"] for hit in live_page["hits"]] == ["long"]
        assert "next" not in live_page and live_page["vector_page"] == first["vector_page"]
        assert sent[before:] == [["query"]]
        # A grant can stay enabled while its published cache is removed.
        vector_settings.cache(vector_settings.directory(config), state).unlink()
        before = len(sent)
        with pytest.raises(WriteError) as error:
            service.memory_recall(**query, **first["next"])
        assert error.value.code == "vector_page_expired"
        with pytest.raises(WriteError) as error:
            service.memory_recall(**query, method="vector")
        assert error.value.code == "vector_unavailable"
        assert len(sent) == before


def test_build_reuses_one_http_connection_for_multiple_batches(panel):
    config, post = panel
    (config.memory.memory_dir / "02_Notes" / "long.md").write_text(
        "---\nid: long\ntitle: Old\n---\n" + "x" * 6200, encoding="utf8")
    batches = []

    class Provider(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            batches.append((self.client_address[1], request["input"]))
            payload = json.dumps(dict(model=request["model"], data=[
                dict(index=i, embedding=[1, 0]) for i, _ in enumerate(request["input"])
            ])).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            state = post("enable", authorized=True, url=f"http://127.0.0.1:{server.server_port}/embed").json()
            assert state["ready"]
        finally:
            server.shutdown()
            worker.join(timeout=5)
    sample, *build = batches
    assert sample[1] == ["The library opens in spring."]
    assert [len(texts) for _, texts in build] == [8, 8, 5]
    assert len({port for port, _ in build}) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_dpapi_round_trips_unicode_and_rejects_damaged_ciphertext_without_disclosure():
    key = "private-向量-key"
    cipher = vector_settings.protect(key)
    assert key not in cipher and vector_settings.protect(cipher, decrypt=True) == key
    assert ctypes.sizeof(ctypes.c_void_p) in (4, 8)
    binary = bytearray(base64.b64decode(cipher))
    binary[len(binary) // 2] ^= 1
    corrupted = base64.b64encode(binary).decode()
    for invalid in (corrupted, key):
        with pytest.raises(vector_settings.Unavailable) as error:
            vector_settings.protect(invalid, decrypt=True)
        assert key not in str(error.value) and invalid not in str(error.value)


def test_unsafe_destination_and_invalid_combination(panel):
    config, post = panel
    for url in ("http://example.org/embed", "https://user:secret@example.org/embed", "https://example.org/?key=secret"):
        response = post("test", url=url)
        assert response.is_error and "secret" not in response.text
    with MCPDispatcher(config, load_modules(config), online=False) as dispatcher:
        with pytest.raises(WriteError):
            dispatcher.call("memory_recall", dict(queries=[], catalog="titles", method="vector"))


@pytest.mark.parametrize(("status", "body", "reason"), [
    (401, {}, "认证失败（HTTP 401）"),
    (429, {}, "请求受限（HTTP 429）"),
    (503, {}, "请求失败（HTTP 503）"),
    (200, {"model": "private", "data": [{"index": 0, "embedding": [1, 0]}]}, "模型与配置不符"),
    (200, {}, "数据格式无效"),
])
def test_provider_failure_reports_only_safe_reason(monkeypatch, status, body, reason):
    from echomemo.vectors import Endpoint, Unavailable, encode

    request = httpx.Request("POST", "https://example.invalid/private")
    response = httpx.Response(status, request=request, json=dict(body, detail="private"))
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: response)
    with pytest.raises(Unavailable) as failure:
        encode(Endpoint(str(request.url), "sample"), ["private"])
    assert reason in str(failure.value)
    assert "private" not in str(failure.value)
