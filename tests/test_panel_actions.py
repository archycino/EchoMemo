from contextlib import contextmanager
import os
import sqlite3

from fastapi.testclient import TestClient
import pytest

from echomemo.config import load_config
from echomemo.daemon import create_daemon_app
from echomemo.errors import WriteError
from echomemo.installer import create_profile
from echomemo.modules import load_modules
from echomemo.recovery import existing_library_id, library_lock
from echomemo.share_store import ShareStore
from echomemo.sharing import Sharing
from echomemo.writer import Writer


@contextmanager
def panel(config):
    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin,
                    headers={"origin": origin, "x-echomemo-panel": "1"}) as client:
        identity = existing_library_id(config.memory.memory_dir, config.role_key)
        role, = [item for item in client.post("/panel/roles").json() if item["library"] == identity]
        target = {key: role[key] for key in ("library", "fingerprint")}

        def post(route, status=200, **payload):
            response = client.post("/panel/" + route, json=target | payload)
            assert response.status_code == status, response.text
            return response.json()
        yield post


def new(key, *parents, topic=False):
    return dict(summary="记录摘要", keywords=["记录词"], request_id="make-" + key, layer="L_topic" if topic else "L_detail", node_id=key,
                title=key, topics=list(parents), content="海鸟 Blue-Grey 100%_# " + key, date="2026-10-15")


def test_creation_search_timeline_and_review(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with panel(config) as post:
        assert any(m["template"] for m in post("catalog")["modules"])
        post("create", **new("a", topic=True))
        post("create", **new("b", topic=True))
        first = post("create", **new("bird", "a"))
        assert post("create", **new("bird", "a"))["tx_id"] == first["tx_id"]
        assert first["rel_path"].startswith("03_Journal/2026-10/")
        post("create", 404, **new("missing", "ghost"))
        post("create", 400, **dict(new("escape"), folder="../outside"))
        post("create", **dict(new("field"), folder="Field notes"))
        assert "Field notes" in post("catalog")["folders"]
        assert all(n["anchor"] == "2026-10-15" for n in post("view")["nodes"])
        assert [h["id"] for h in post("search", text="海鸟 BLUE-grey bird %_#")["hits"]] == ["bird"]
        assert not post("search", text="%_missing")["hits"]
        with sqlite3.connect(config.data_dir / "index.sqlite") as db:
            assert db.execute("SELECT count(*) FROM usage_events").fetchone()[0] == 0

        move = dict(action="retag", ids=["bird", "field"], add=["b"], remove=["a"])
        preview = post("organize", **move)
        assert preview["preview"]["rows"][0]["badges"] == [["remove", "a"], ["add", "b"]]
        assert post("view")["links"] == [["bird", "a"]]
        post("organize", **move, token=preview["token"])
        assert sorted(post("view")["links"]) == [["bird", "b"], ["field", "b"]]
        group = dict(action="group", ids=["a", "b"], group="海岸")
        post("organize", **group, token=post("organize", **group)["token"])
        assert post("view", node="a")["doc"]["group"] == "海岸"

        merge = dict(action="merge", ids=["b"], target="a")
        old = post("organize", **merge)
        assert next(r for r in old["preview"]["rows"] if r["id"] == "b")["badges"] == [["archive", "归档"]]
        post("create", **new("late", "b"))
        changed = post("organize", **merge, token=old["token"])
        assert changed["changed"] and len(changed["preview"]["rows"]) == 5
        assert post("view", node="b")["doc"]["status"] == "active"
        post("organize", **merge, token=changed["token"])
        assert post("view", node="a")["doc"]["succeeds_topic"][0]["id"] == "b"
        assert post("view", node="b")["doc"]["status"] == "archived"
        assert ["late", "a"] in post("view")["links"]

        doc = post("view", node="bird")["doc"]
        post("save", node="bird", expected_hash=doc["content_hash"], changes={"pinned": "core"})
        archive = dict(action="archive", ids=["bird"])
        pinned = post("organize", **archive)
        assert "仍全文常驻" in pinned["preview"]["rows"][0]["effect"]
        assert ["warning", "仍全文常驻"] in pinned["preview"]["rows"][0]["badges"]
        revised = post("organize", **archive, unpin=True, token=pinned["token"])
        assert revised["changed"]
        assert "取消常驻" in revised["preview"]["rows"][0]["effect"]
        assert ["remove", "取消常驻"] in revised["preview"]["rows"][0]["badges"]
        post("organize", **archive, unpin=True, token=revised["token"])
        doc = post("view", node="bird")["doc"]
        assert (doc["pinned"], doc["status"]) == ("false", "archived")
        assert post("search", text="bird")["hits"][0]["id"] == "bird"


def test_glossary_panel_search_and_edit_preserve_terms_and_keywords(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with panel(config) as post:
        terms = ["雾礁 Ａ７", '东岸,西岸，灯塔、"北"']
        post("create", **new("other"))
        note = post("create", **new("watch"), glossary_terms=terms)
        doc = post("view", node="watch")["doc"]
        assert doc["glossary_terms"] == terms
        assert doc["keywords"] == ["记录词", *terms]
        assert post("search", text="雾礁 a7")["hits"] == [{"id": "watch", "excerpt": "唤醒关键词 · 雾礁 Ａ７"}]
        assert post("search", text='东岸,西岸，灯塔、"北"')["hits"][0]["id"] == "watch"
        assert [hit["id"] for hit in post("search", text='"')["hits"]] == ["watch"]
        assert post("search", text="海鸟 礁")["hits"][0]["id"] == "watch"
        assert not post("search", text="海鸟 礁 不存在")["hits"]
        assert post("recall", arguments={"queries": ["雾礁"]})["hits"]
        assert post("recall", arguments={"queries": ["雾礁 a7"]})["hits"][0]["id"] == "watch"

        saved = post("save", node="watch", expected_hash=note["content_hash"], changes={"summary": "巡查手记"})
        assert post("view", node="watch")["doc"]["glossary_terms"] == terms
        revised = [terms[1], "断桥"]
        saved = post("save", node="watch", expected_hash=saved["content_hash"], changes={"glossary_terms": revised})
        assert post("view", node="watch")["doc"]["glossary_terms"] == revised
        same = post("save", node="watch", expected_hash=saved["content_hash"], changes={"glossary_terms": revised})
        assert same["unchanged"] and same["tx_id"] is None and same["content_hash"] == saved["content_hash"]
        assert post("search", text="雾礁 a7")["hits"]
        assert post("recall", arguments={"queries": ["雾礁 a7"]})["hits"]
        assert post("recall", arguments={"queries": ["断桥"]})["hits"][0]["id"] == "watch"
        post("save", node="watch", expected_hash=saved["content_hash"], changes={"glossary_terms": []})
        doc = post("view", node="watch")["doc"]
        assert doc["glossary_terms"] == []
        assert doc["keywords"] == ["记录词", *terms, "断桥"]
        assert post("search", text="断桥")["hits"]
        assert post("recall", arguments={"queries": ["断桥"]})["hits"]
        assert "glossary" not in {part["key"] for part in post("briefing")}
        with sqlite3.connect(config.data_dir / "index.sqlite") as db:
            assert db.execute("SELECT count(*) FROM usage_events").fetchone()[0] == 0


def test_glossary_preview_keeps_first_unarchived_spelling(tmp_path, role_config_path):
    with panel(load_config(role_config_path(tmp_path))) as post:
        def glossary():
            return next(part["text"] for part in post("briefing") if part["key"] == "glossary").splitlines()[1]

        first = post("create", **new("a"), glossary_terms=["东港 Ａ７", "北灯"])
        post("create", **new("b", topic=True), glossary_terms=["东港 a7", "南灯"])
        assert glossary() == "东港 Ａ７ · 北灯 · 南灯"
        post("save", node="a", expected_hash=first["content_hash"], changes={"status": "archived"})
        assert glossary() == "东港 a7 · 南灯"
        assert {hit["id"] for hit in post("search", text="东港")["hits"]} == {"a", "b"}


def test_share_union_new_visibility_and_stale_confirmation(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr("echomemo.share_store._default_state_dir", lambda: tmp_path / "state")
    for name in ("owner", "reader"):
        config = load_config(create_profile(home, "profiles", name))
        Writer(config, modules=load_modules(config))
    owner = load_config(home / "profiles/owner/config.toml")
    sharing = Sharing(home)

    def grant(kind, key):
        args = ("owner", "reader", kind, key)
        preview = sharing.preview(*args)
        sharing.grant(*args, expected=preview["version"], preview_token=preview["preview_token"])

    with panel(owner) as post:
        post("create", **new("shared", topic=True))
        grant("topic", "shared")
        proposal = dict(new("note", "shared"), folder="03_Journal")
        offline = Writer(owner)
        with pytest.raises(WriteError) as error:
            offline.write("create", **proposal)
        assert error.value.code == "share_review_required"
        preview = post("create", **proposal)
        assert preview["preview"]["shares"][0]["effect"] == "新增可读"
        assert post("view", node="note")["doc"] is None
        accepted = post("create", **proposal, token=preview["token"])
        assert offline.write("create", **proposal).tx_id == accepted["tx_id"]
        move = dict(action="retag", ids=["note"], remove=["shared"])
        old = post("organize", **move)
        assert old["preview"]["shares"][0]["effect"] == "失去访问"
        grant("detail", "note")
        revised = post("organize", **move, token=old["token"])
        assert revised["changed"] and revised["preview"]["shares"][0]["effect"] == "仍可读"
        assert post("view")["links"] == [["note", "shared"]]
        post("organize", **move, token=revised["token"])
        assert not post("view")["links"]

        # A combined body + membership edit must wait for share confirmation.
        current = post("view", node="note")
        edit = dict(node="note", expected_hash=current["doc"]["content_hash"],
                    content="Combined edit", changes={"topics": ["shared"], "keywords": ["coast"]})
        assert post("save", 400, **edit)["code"] == "journal_shrink"
        edit["allow_shrink"] = True
        review = post("save", **edit)
        assert review["preview"]["shares"][0]["effect"] == "仍可读"
        assert post("view", node="note")["doc"]["body"] != "Combined edit"
        post("save", **edit, token=review["token"])
        saved = post("view", node="note", directory_revision=current["revision"])
        assert saved["links"] == [["note", "shared"]]
        assert saved["doc"]["topic_ids"] == ["shared"]
        assert saved["doc"]["keywords"] == ["coast"]
        assert saved["doc"]["body"].strip() == "Combined edit"
        partial = post("view", node="shared", directory_revision=saved["revision"])
        assert "nodes" not in partial and "links" not in partial
        assert partial["selected"] == "shared"
        post("save", 409, **edit, token=review["token"])
        post("save", 404, node="note", expected_hash=saved["doc"]["content_hash"],
             changes={"topics": ["missing"]}, content="Must not be written")
        assert post("view", node="note")["doc"]["body"].strip() == "Combined edit"

        automatic = dict(new("automatic", "shared"), node_id=None)
        preview = post("create", **automatic)
        proposed = preview["preview"]["rows"][0]["id"]
        saved = post("create", **automatic, token=preview["token"])
        assert saved["id"] == proposed
        assert post("create", **automatic, token=preview["token"])["id"] == proposed

        post("create", **new("source", topic=True))
        post("create", **new("source-member", "source"))
        merge = dict(action="merge", ids=["source"], target="shared")
        preview = post("organize", **merge)
        assert any(row["id"] == "source-member" and row["effect"] == "新增可读" for row in preview["preview"]["shares"])
        assert "source-member" not in {n["id"] for n in sharing.effective("owner", "reader")["nodes"]}
        post("organize", **merge, token=preview["token"])
        assert "source-member" in {n["id"] for n in sharing.effective("owner", "reader")["nodes"]}


def test_sharing_commit_checks_source_under_the_library_lock(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr("echomemo.share_store._default_state_dir", lambda: tmp_path / "state")
    owner = load_config(create_profile(home, "profiles", "owner"))
    Writer(owner)
    with panel(owner) as post:
        note = post("create", **new("first"))
        grant = dict(public=True, library_wide=True)
        first = post("sharing/batch", **grant)
        path = owner.memory.memory_dir / note["rel_path"]
        stamp = path.stat()
        path.write_bytes(path.read_bytes().replace(b"Blue-Grey", b"Blue-Gold"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert post("sharing/batch", 409, token=first["token"], **grant)["code"] == "conflict"

        original_batch = ShareStore.batch

        def check_lock(store, *args):
            with pytest.raises(TimeoutError):
                with library_lock(owner.memory.memory_dir, timeout=0, existing=True):
                    pass
            return original_batch(store, *args)

        monkeypatch.setattr(ShareStore, "batch", check_lock)
        token = post("sharing/batch", **grant)["token"]
        post("sharing/batch", token=token, **grant)
        new_note = new("future")
        preview = post("create", **new_note)
        assert preview["preview"]["shares"] == [dict(recipient="未来角色", effect="新增可读", id="future", title="future")]
        assert post("create", **new_note, token=preview["token"])["id"] == "future"


def test_virtual_drawer_and_unchanged_batch_members(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    writer = Writer(config, modules=load_modules(config))
    writer.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", node_id="child", folder="Notes", title="Child", topics=["virtual"])
    with panel(config) as post:
        assert post("view")["links"] == [["child", "virtual"]]
        post("create", **new("virtual", topic=True))
        assert post("view", node="virtual")["doc"]["children"][0]["id"] == "child"
        post("create", **new("second", topic=True))
        first = post("view", node="virtual")["doc"]
        post("save", node="virtual", expected_hash=first["content_hash"], changes={"group": "Coast"})
        before = post("view", node="virtual")["doc"]["content_hash"]
        group = dict(action="group", ids=["virtual", "second"], group="Coast")
        preview = post("organize", **group)
        assert [(r["id"], r["unchanged"]) for r in preview["preview"]["rows"]] == [
            ("second", False), ("virtual", True)]
        assert preview["preview"]["rows"][1]["badges"] == [["neutral", "Coast"]]
        second = post("view", node="second")["doc"]
        post("save", node="second", expected_hash=second["content_hash"], content="Changed", changes={})
        revised = post("organize", **group, token=preview["token"])
        assert revised["changed"]
        post("organize", **group, token=revised["token"])
        assert post("view", node="virtual")["doc"]["content_hash"] == before
        same = post("organize", **group)
        assert all(r["unchanged"] for r in same["preview"]["rows"])
        assert post("organize", 400, **group, token=same["token"])["code"] == "unchanged"


def test_archive_whole_selection_and_recheck_members(role_config_path, tmp_path):
    with panel(load_config(role_config_path(tmp_path))) as post:
        for key in ("a", "b", "old", "live"):
            post("create", **new(key, topic=True))
        old = dict(action="archive", ids=["old"])
        post("organize", **old, token=post("organize", **old)["token"])
        for key, parents in [("single", ["a"]), ("both", ["a", "b"]), ("past", ["b", "old"]),
                             ("shared", ["a", "live"]), ("free", []), ("explicit", ["live"])]:
            post("create", **new(key, *parents))
        batch = dict(action="archive", ids=["a", "b", "explicit"])
        first = post("organize", **batch)
        assert {r["id"] for r in first["preview"]["rows"] if not r["unchanged"]} == {"a", "b", "single", "both", "past", "explicit"}
        assert next(r for r in first["preview"]["rows"] if r["id"] == "both")["badges"][0] == ["archive", "随主题归档"]
        kept = next(r for r in first["preview"]["rows"] if r["id"] == "shared")
        assert kept["unchanged"] and ["neutral", "live"] in kept["badges"]
        post("create", **new("late", "b"))
        revised = post("organize", **batch, token=first["token"])
        assert revised["changed"] and post("view", node="a")["doc"]["status"] != "archived"
        post("organize", **batch, token=revised["token"])
        assert {n["id"] for n in post("view")["nodes"] if n["status"] == "archived"} == {
            "a", "b", "old", "single", "both", "past", "explicit", "late"}


def test_preview_preserves_context_without_rewriting_unchanged_members(role_config_path, tmp_path):
    with panel(load_config(role_config_path(tmp_path))) as post:
        for key in ("a", "b", "c"):
            post("create", **new(key, topic=True))
        post("create", **new("move", "a", "b"))
        post("create", **new("stay", "b", "c"))
        before = post("view", node="stay")["doc"]["content_hash"]
        batch = dict(action="retag", ids=["move", "stay"], remove=["a"], add=["c"])
        preview = post("organize", **batch)
        move, stay = preview["preview"]["rows"]
        assert move["badges"] == [["remove", "a"], ["neutral", "b"], ["add", "c"]]
        assert stay["unchanged"] and stay["badges"] == [["neutral", "b"], ["neutral", "c"]]
        result = post("organize", **batch, token=preview["token"])
        assert set(result["nodes"]) == {"move"}
        assert post("view", node="stay")["doc"]["content_hash"] == before

def test_missing_summary_uses_title_only_in_standalone_preview(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    path = config.memory.memory_dir / "02_Notes" / "legacy.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("---\nid: legacy\ntitle: Lantern\n---\nOnly in the body.", encoding="utf8")
    with panel(config) as post:
        assert post("search", text="Lantern")["hits"] == [{"id": "legacy", "excerpt": "Lantern"}]
        overview = post("browse", arguments={})
        assert overview["catalog"] == [] and "topics_only=false" in overview["guide"]
        row, = post("browse", arguments={"topics_only": False})["catalog"]
        assert (row["title"], row["summary"]) == ("Lantern", "")
        assert post("view", node="legacy")["doc"]["summary"] == ""
        assert post("recall", arguments={"queries": ["body"]})["hits"][0]["summary"] == ""
