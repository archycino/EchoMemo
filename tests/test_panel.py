import re
import sqlite3
from contextlib import closing
from stat import S_IMODE

import pytest
from fastapi.testclient import TestClient

from echomemo.config import load_config
from echomemo.daemon import create_daemon_app
from echomemo.modules import load_modules
from echomemo.relations import RELATION_FIELDS


def test_panel_binding_snapshot_and_save(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    path = config.memory.memory_dir / "00_Topics" / "test.md"
    path.parent.mkdir()
    path.write_text("---\nid: test\nlayer: L_topic\ncustom: keep # comment\n---\n# Title\nOriginal\n")
    app = create_daemon_app(config, load_modules(config))
    origin = "http://127.0.0.1:9726"
    headers = {"origin": origin, "x-echomemo-panel": "1"}
    with TestClient(app, base_url=origin) as client:
        assert "EchoMemo" in client.get("/").text
        assert client.post("/panel/roles").status_code == 403
        for invalid in ({"origin": "https://elsewhere.example"}, {"host": "evil.example",
                                                                "origin": "http://evil.example"}):
            assert client.post("/panel/roles", headers=headers | invalid).status_code == 403
        client.headers.update(headers)
        role, = client.post("/panel/roles").json()
        target = {key: role[key] for key in ("library", "fingerprint")}
        def view(**extra):
            return client.post("/panel/view", json=target | extra)

        first = view().json()
        assert first["doc"]["body"].splitlines()[-1] == "Original"
        assert view(revision=first["revision"]).json() == {"revision": first["revision"]}
        from echomemo.service import EchoMemoService
        with EchoMemoService(config, load_modules(config)) as other:
            other.manager.dream_finish(processed={"test": first["doc"]["content_hash"]},
                                       guide_version=other.manager.dream_digest()["skill"]["version"])
        first = view(revision=first["revision"], directory_revision=first["revision"]).json()
        assert first["dream"]["pending"] == 0
        assert view(library="wrong").status_code == view(fingerprint="old").status_code == 409
        edit = dict(target, node="test", expected_hash=first["doc"]["content_hash"],
                    content="# Title\nNew\n", changes={"summary":"New", "keywords":["test"], "importance": 5, "pinned": "core"})
        assert client.post("/panel/save", json=dict(edit, changes={"layer": "L_detail"})).status_code == 422
        assert client.post("/panel/save", json=edit).status_code == 200
        assert client.post("/panel/save", json=edit).status_code == 409
        assert "custom: keep # comment" in path.read_text()
        second = view(revision=first["revision"]).json()
        assert second["doc"]["importance"] == 5
        assert second["doc"]["body"].splitlines()[-1] == "New"
        assert second["nodes"][0]["importance"] == 5
        assert second["nodes"][0]["pinned"] == "core"
        parts = client.post("/panel/briefing", json=target).json()
        assert "New" in next(p["text"] for p in parts if p["key"] == "core")
        assert all(p["bytes"] == len(p["text"].encode()) for p in parts)
        assert client.post("/panel/briefing", json=dict(target, fingerprint="old")).status_code == 409
        assert view(revision=second["revision"]).json() == {"revision": second["revision"]}

        def recall(**args):
            return client.post("/panel/recall", json=dict(target, arguments={"queries": ["New"], **args}))

        with closing(sqlite3.connect(config.data_dir / "index.sqlite")) as db:
            before = db.execute("SELECT * FROM usage_events").fetchall()
            assert [h["id"] for h in recall(scope="self").json()["hits"]] == ["test"]
            assert recall(scope="self").json()["hits"][0]["explanation"]["query"]["fields"] == [
                "summary_snapshot_headings", "body",
            ]
            assert client.post("/panel/inspect", json=target).json()["audit"]["orphan_details"] == []
            assert client.post("/panel/history", json=target).json()["available"] is False
            assert recall(layer="L_detail").status_code == 400
            assert recall(status=["archived"]).json()["hits"] == []
            assert recall(record_usage=True).status_code == 400
            assert recall(scope="self", owner="other").status_code == 400
            assert db.execute("SELECT * FROM usage_events").fetchall() == before

        assert "".join(p["text"] for p in parts).count("Title") == 1
        config.path.write_bytes(config.path.read_bytes() + b"max_recent_items = 8 # keep this comment\n")
        config.path.chmod(0o640)
        original_mode = S_IMODE(config.path.stat().st_mode)
        settings = dict(target, recent_window_days=7, max_recent_items=0, top_k_active_topics=2)
        assert client.post("/panel/selection", json=dict(settings, recent_window_days=0)).status_code == 422
        saved = client.post("/panel/selection", json=settings).json()
        assert (saved["recent_days"], saved["recent_limit"], saved["topic_limit"]) == (7, 0, 2)
        assert "# keep this comment" in config.path.read_text()
        assert S_IMODE(config.path.stat().st_mode) == original_mode
        assert load_config(config.path).memory.max_recent_items == 0
        assert client.post("/panel/selection", json=settings).status_code == 409
        assert view(fingerprint=saved["fingerprint"]).status_code == 200


def test_graph_relations_are_bounded_to_the_selected_library_and_ids(tmp_path, monkeypatch):
    from echomemo.installer import create_profile

    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    config = load_config(create_profile(tmp_path / "home", "profiles", "north"))
    root = config.memory.memory_dir
    notes = root / "02_Notes"
    notes.mkdir(exist_ok=True)
    (root / "00_Topics" / "outside.md").write_text("---\nid: outside\nlayer: L_topic\n---\n# Outside\n")
    ids = [f"n{i:02}" for i in range(12)]
    for key in ids:
        frontmatter = "topics: [outside]\nupdates: [n00, missing]\n" if key == "n01" else ""
        body = "[[n00]] [[outside]]" if key == "n01" else "Body"
        (notes / f"{key}.md").write_text(f"---\nid: {key}\nlayer: L_detail\n{frontmatter}---\n# {key}\n{body}\n")

    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin) as client:
        route = "/panel/graph-relations"
        assert client.post(route).status_code == 403
        client.headers.update({"origin": origin, "x-echomemo-panel": "1"})

        def binding(role):
            return {key: role[key] for key in ("library", "fingerprint")}

        north, = client.post("/panel/roles").json()
        target = binding(north)
        graph = {**target, "ids": ["missing", "n01", "n00", "n01"]}
        expected = {"relations": [["n01", "n00", "updates"], ["n01", "n00", "wikilink"]]}
        assert client.post(route, json=graph).json() == expected
        assert client.post(route, json=dict(graph, ids=graph["ids"] * 16)).json() == expected
        assert client.post(route, json=dict(graph, ids=[])).json() == {"relations": []}
        for invalid_ids in ("n00", [1], ["n00"] * 65):
            assert client.post(route, json=dict(graph, ids=invalid_ids)).status_code == 422
        for stale in ({"fingerprint": "old"}, {"library": "other"}):
            assert client.post(route, json=graph | stale).status_code == 409

        south = client.post("/panel/roles/create", json=dict(target, profile="south", name="South")).json()
        grant = dict(target, recipients=[south["library"]], nodes=["n00", "n01"])
        preview = client.post("/panel/sharing/batch", json=grant).raise_for_status().json()
        client.post("/panel/sharing/batch", json=dict(grant, token=preview["token"])).raise_for_status()
        recipient = binding(south)
        incoming, = client.post("/panel/sharing", json=recipient).json()["incoming"]
        assert {node["id"] for node in incoming["nodes"]} == {"n00", "n01"}
        assert client.post(route, json=graph | recipient).json() == {"relations": []}

        pairs = [(src, dst) for src in ids for dst in ids if src != dst]
        with closing(sqlite3.connect(config.data_dir / "index.sqlite")) as db, db:
            db.executemany("INSERT OR IGNORE INTO node_relations VALUES (?, ?, 'updates')", pairs)
            db.execute("INSERT INTO node_relations VALUES (?, ?, 'extends')", pairs[-1])
        assert client.post(route, json=dict(target, ids=ids)).json() == {"relations": [
            [*pairs[-1], "extends"],
            *[[src, dst, "updates"] for src, dst in pairs[:110]],
            ["n01", "n00", "wikilink"],
        ]}

        with closing(sqlite3.connect(config.data_dir / "index.sqlite")) as db, db:
            db.executemany("INSERT OR IGNORE INTO node_relations VALUES (?, ?, ?)",
                           ((src, dst, kind) for kind in RELATION_FIELDS for src in ids for dst in ids))
        expected = [[src, dst, kind] for kind in sorted(RELATION_FIELDS) for src, dst in pairs[:110]]
        assert client.post(route, json=dict(target, ids=ids)).json() == {"relations": expected}
        assert client.post(route, json=dict(target, ids=ids[::-1])).json() == {"relations": expected}


def test_panel_role_and_owner_controls(tmp_path, monkeypatch):
    from echomemo.installer import create_profile

    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    config = load_config(create_profile(tmp_path / "home", "profiles", "north"))
    path = config.memory.memory_dir / "00_Topics" / "field.md"
    path.write_text("---\nid: field\nlayer: L_topic\n---\n# Field\nPrivate text\n")
    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin) as client:
        client.headers.update({"origin": origin, "x-echomemo-panel": "1"})

        def post(route, **values):
            return client.post("/panel/" + route, json=values)

        def binding(role):
            return {k: role[k] for k in ("library", "fingerprint")}

        first, = post("roles").json()
        assert first["memory_path"] == str(config.memory.memory_dir)
        import os
        import subprocess
        opened = []
        with monkeypatch.context() as patch:
            patch.setattr(os, "startfile", opened.append, raising=False)
            patch.setattr(subprocess, "Popen", lambda args: opened.append(args[-1]))
            assert post("roles/open-folder", **binding(first)).is_success
        assert list(map(str, opened)) == [first["memory_path"]]
        assert post("roles/open-folder", **binding(first), path="elsewhere").status_code == 422
        settings = dict(binding(first), self_name="北站", user_label="旅人", opening_note="欢迎回来。",
                        recent_window_days=10, max_recent_items=4, top_k_active_topics=3)
        renamed = post("selection", **(settings | {"opening_note": first["opening"]})).json()
        assert renamed["opening"] == "你是「{角色名}」。你称呼对方为「{用户称呼}」。\n以下是你的记忆。"
        assert load_config(config.path).persona.opening_note is None
        template = renamed["opening"].replace("以下是你的记忆。", "想想上回的约定。")
        edited = post("selection", **(settings | binding(renamed) | {"opening_note": template})).json()
        relabeled = post("selection", **(settings | binding(edited) | {
            "self_name": "南风", "user_label": "师父", "opening_note": template,
        })).json()
        assert relabeled["opening"] == load_config(config.path).persona.opening_note == template
        date_line = r"当前日期：\d{4}-\d{2}-\d{2}（UTC）\n\n"
        assert re.fullmatch("<inner_memory>\n你是「南风」。你称呼对方为「师父」。\n想想上回的约定。\n" + date_line,
                            post("briefing", **binding(relabeled)).json()[0]["text"])
        settings.update(binding(relabeled))
        source = binding(post("selection", **settings).json())
        saved, = post("roles").json()
        assert saved["opening"] == "欢迎回来。"
        assert re.fullmatch("<inner_memory>\n欢迎回来。\n" + date_line, post("briefing", **source).json()[0]["text"])
        assert load_config(config.path).persona.opening_note == "欢迎回来。"
        assert post("roles/create", **source, profile="../bad", name="bad").status_code == 400
        new = post("roles/create", **source, profile="south", name="南站").json()
        recipient = binding(new)
        assert post("view", **recipient).json()["nodes"] == []
        del client.headers["origin"]
        response = client.post("/_echomemo/v10/call", json={"tool": "memory_boot", "arguments": {}},
                                   headers={"X-EchoMemo-Library": new["library"],
                                            "X-EchoMemo-Configuration": new["fingerprint"]})
        client.headers["origin"] = origin
        assert response.json() == {"code": "daemon_mismatch"}
        assert post("roles/create", **source, profile="south", name="重复").status_code == 400
        assert post("view", **source).json()["tokens"] == (path.stat().st_size + 2) // 3

        def batch(target, **values):
            return post("sharing/batch", **target, **values)

        proposal = dict(recipients=[new["library"]], nodes=["field"])
        preview = batch(source, **proposal).json()
        assert preview["texts"][0]["id"] == "field"
        assert "markdown" not in preview["texts"][0]

        def change_index(text):
            doc = post("view", **source, node="field").json()["doc"]
            assert post("save", **source, node="field", expected_hash=doc["content_hash"],
                        content=doc["body"] + text, changes={"summary":"Field", "keywords":["field"]}).status_code == 200

        change_index("Changed")
        assert batch(source, **proposal, token=preview["token"]).status_code == 409

        def apply(**values):
            plan = batch(source, **values).json()
            assert batch(source, **values, token=plan["token"]).status_code == 200
            return plan

        apply(**proposal)
        grant, = post("sharing", **source).json()["rows"]
        incoming, = post("sharing", **recipient).json()["incoming"]
        assert incoming["nodes"][0]["id"] == "field"
        read = dict(**recipient, owner=incoming["owner_key"], node="field")
        shared = post("sharing/read", **read).json()
        assert shared["id"] == "field" and not shared["writable"] and "rel_path" not in shared
        revoke = dict(remove=[grant["id"]])
        assert batch(recipient, **revoke).status_code == 409
        previous = batch(source, **revoke).json()
        change_index("Changed after review")
        assert batch(source, **revoke, token=previous["token"]).status_code == 409
        public = apply(public=True, library_wide=True, except_roles=["south"])
        south = next(g for g in public["changes"] if "south" in g["people"])
        assert public["whole"] and public["texts"] == []
        assert south["counts"] == [0, 0, 1]
        whole = next(r for r in post("sharing", **source).json()["rows"] if r["whole"])
        assert whole["count"] == 1 and whole["members"] == []
        narrower = batch(source, edit=whole["id"], **proposal).json()
        assert not narrower["whole"] and [n["id"] for n in narrower["texts"]] == ["field"]
        apply(**revoke)
        assert post("sharing", **recipient).json()["incoming"] == []
        assert post("sharing/read", **read).status_code in (400, 404, 409)
        later = post("roles/create", **source, profile="later", name="后来者").json()
        incoming, = post("sharing", **binding(later)).json()["incoming"]
        assert incoming["whole"] and incoming["count"] == 1 and not incoming["nodes"]
        assert post("recall", **binding(later), arguments={"queries": ["Private"], "scope": "shared"}).json()["shared"][0]["hits"]
        apply(recipients=[new["library"], later["library"]], nodes=["field"])
        rows = post("sharing", **source).json()["rows"]
        assert len(rows) == 2
        group = next(r for r in rows if not r["whole"])
        assert set(group["recipients"]) == {"south", "later"}
        assert group["nodes"] == ["field"] and group["count"] == 1
        # A second operation may overlap without taking ownership of the first.
        apply(recipients=[new["library"]], nodes=["field"])
        overlap = post("sharing", **recipient).json()["incoming"]
        assert len(overlap) == 2
        extra = next(r["id"] for r in overlap if r["id"] != group["id"])
        preview = batch(source, remove=[extra]).json()
        assert preview["changes"][0]["retained"]["field"] == [group["id"]]
        apply(remove=[extra])
        apply(edit=group["id"], recipients=[later["library"]], nodes=["field"])
        assert post("sharing", **recipient).json()["incoming"] == []
        apply(remove=[g["id"] for g in rows])
        assert post("sharing", **source).json()["rows"] == []

        root = config.path.parent
        unrelated = root / "personal.txt"
        unrelated.write_text("keep")
        apply(public=True, library_wide=True)
        assert post("roles/delete", **source, name="north").status_code == 409
        assert post("roles/delete", **binding(first), name="北站").status_code == 409
        doc = post("view", **source, node="field").json()["doc"]
        args = dict(source, action="trash", node_id="field", expected_hash=doc["content_hash"])
        preview = post("trash", **args).json()
        moved = post("trash", **args, token=preview["token"]).json()
        assert post("roles/delete", **source, name="北站").status_code == 409
        trash_dir = config.data_dir / "trash"
        hidden = config.data_dir / "misplaced"
        trash_dir.rename(hidden)
        try:
            assert post("roles/delete", **source, name="北站").status_code == 409
        finally:
            hidden.rename(trash_dir)
        assert not post("trash", **recipient, action="trash_list").json()["entries"]
        restore = dict(source, action="trash_restore", entry_id=moved["entry_id"], expected_hash=doc["content_hash"])
        preview = post("trash", **restore).json()
        assert any(row["effect"] == "新增可读" for row in preview["effects"])
        assert post("trash", **restore, token=preview["token"]).status_code == 200
        assert path.exists()
        from echomemo.recall_state import directory
        vectors = directory(config)
        vectors.mkdir(parents=True, exist_ok=True)
        (vectors / "settings.json").write_text("private")
        sibling = vectors.parent / "another-role"
        sibling.mkdir()
        orphan = trash_dir / "orphan.md"
        orphan.write_text("untracked")
        assert post("roles/delete", **source, name="北站").status_code == 409
        assert orphan.exists() and vectors.exists()
        orphan.unlink()
        assert post("roles/delete", **source, name="北站").json() == {"warning": ""}
        assert not vectors.exists() and sibling.exists()
        assert unrelated.read_text() == "keep"
        assert not path.exists() and not config.path.exists() and not config.data_dir.exists()
        assert post("view", **source).status_code == 409
        assert post("sharing", **binding(later)).json()["incoming"] == []


def test_legacy_gaps_are_visible(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    root = config.memory.memory_dir
    topics = root / "00_Topics"
    topics.mkdir()
    topic = topics / "field.md"
    topic.write_text("---\nid: field\nlayer: L_topic\n---\n# Field\n")
    notes = root / "02_Notes"
    notes.mkdir()
    for key in ("one", "two"):
        (notes / f"{key}.md").write_text(f"---\nid: {key}\nlayer: L_detail\ntopics: [field]\n---\n# {key}\n")
    origin = "http://127.0.0.1:9726"
    app = create_daemon_app(config, load_modules(config))
    with TestClient(app, base_url=origin, headers={"origin": origin, "x-echomemo-panel": "1"}) as client:
        role, = client.post("/panel/roles").json()
        target = {key: role[key] for key in ("library", "fingerprint")}
        audit = client.post("/panel/inspect", json=target).json()["audit"]
        assert len(audit["missing_fields"]) == 3
        assert set(audit["missing_fields"][0]["fields"]) == {"summary", "keywords", "content"}
        assert client.post("/panel/view", json=target).json()["dream"]["pending"] == 3


def test_delete_role_blocks_prepared_changes_and_restores_staged_files_on_failure(tmp_path, monkeypatch):
    from echomemo.installer import create_profile
    from echomemo.recall_state import directory
    from echomemo.service import EchoMemoService
    from echomemo.share_store import ShareStore

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    home = tmp_path / "home"
    path = create_profile(home, "profiles", "reader", name="Reader")
    vault = home / "Notes"
    vault.mkdir()
    external = vault / "personal.md"
    external.write_bytes(b"external original\n")
    path.write_bytes(path.read_bytes() + b'\n[memory]\nvault_dir = "../../Notes"\n')
    config = load_config(path)
    note = config.memory.memory_dir / "00_Topics" / "example.md"
    note.write_bytes(b"---\nid: example\nlayer: L_topic\n---\n# Example\n")
    modules = load_modules(config)
    app = create_daemon_app(config, modules)
    with EchoMemoService(config, modules):
        pass
    database = config.data_dir / "index.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO mutation_log VALUES ('interrupted', 'prepared', '{}')")

    origin = "http://127.0.0.1:9726"
    with TestClient(app, base_url=origin, headers={"origin": origin, "x-echomemo-panel": "1"}) as client:
        role, = client.post("/panel/roles").json()
        target = {key: role[key] for key in ("library", "fingerprint")}
        delete = target | {"name": "Reader"}
        vectors = directory(config, role["library"])
        vectors.mkdir(parents=True)
        secret = vectors / "settings.json"
        secret.write_bytes(b"key material")

        def snapshot():
            marker = path.parent / ".echomemo-initialized"
            return [item.read_bytes() for item in (path, note, marker, external, secret)]

        original = snapshot()
        blocked = client.post("/panel/roles/delete", json=delete)
        assert blocked.status_code == 409 and "未完成" in blocked.json()["message"]
        assert snapshot() == original
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DELETE FROM mutation_log WHERE tx_id='interrupted'")
            schema = list(db.execute(
                "SELECT sql FROM sqlite_schema WHERE tbl_name='trash_entries' AND sql IS NOT NULL ORDER BY type DESC"
            ))
            db.execute("DROP TABLE trash_entries")
        blocked = client.post("/panel/roles/delete", json=delete)
        assert blocked.status_code == 409 and "恢复记录" in blocked.json()["message"]
        assert snapshot() == original
        # Opening a damaged journal must not synthesize an empty replacement.
        with pytest.raises(ValueError, match="恢复记录"):
            EchoMemoService(config, modules)
        with closing(sqlite3.connect(database)) as db, db:
            assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='trash_entries'").fetchone()
            for statement, in schema:
                db.execute(statement)

        def fail_cleanup(store, key):
            assert not path.exists() and not note.exists()
            raise OSError("sharing storage unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(ShareStore, "forget_library", fail_cleanup)
            failed = client.post("/panel/roles/delete", json=delete)
        assert failed.json()["code"] == "delete_failed"
        assert snapshot() == original and database.is_file()
        assert list(path.parent.parent.glob(".removing-*")) == []
        assert client.post("/panel/view", json=target).json()["doc"]["id"] == "example"

        assert client.post("/panel/roles/delete", json=delete).json() == {"warning": ""}
        assert not path.exists() and not vectors.exists()
        assert external.read_bytes() == b"external original\n"


def test_delete_unopened_role_checks_its_empty_journal_and_orphans(tmp_path, monkeypatch):
    from echomemo.installer import create_profile

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = create_profile(tmp_path / "home", "dev", "unopened")
    config = load_config(path)
    app = create_daemon_app(config, load_modules(config))
    with closing(sqlite3.connect(config.data_dir / "index.sqlite")) as db:
        assert db.execute("SELECT count(*) FROM mutation_log").fetchone() == (0,)
    origin = "http://127.0.0.1:9726"
    with TestClient(app, base_url=origin, headers={"origin": origin, "x-echomemo-panel": "1"}) as client:
        role, = client.post("/panel/roles").json()
        delete = {key: role[key] for key in ("library", "fingerprint", "name")}
        trash = config.data_dir / "trash"
        trash.mkdir()
        orphan = trash / "orphan.md"
        orphan.write_bytes(b"untracked original\n")
        blocked = client.post("/panel/roles/delete", json=delete)
        assert blocked.status_code == 409 and "无法核对" in blocked.json()["message"]
        assert orphan.read_bytes() == b"untracked original\n"
        orphan.unlink()
        assert client.post("/panel/roles/delete", json=delete).json() == {"warning": ""}
        assert client.post("/panel/roles").json() == []
    assert not path.exists()


def test_vector_cleanup_preserves_unrecognized_files_and_reports_incomplete_removal(tmp_path):
    import pytest
    from echomemo.panel_delete import _remove_vectors
    (tmp_path / "settings.json").write_text("key")
    (tmp_path / ("a" * 32 + ".json")).write_text("cache")
    (tmp_path / "personal.json").write_text("keep")
    with pytest.raises(OSError):
        _remove_vectors(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["personal.json"]


def test_previous_daemon_route_cannot_apply_writes(tmp_path, role_config_path):
    from echomemo.identity import settings_fingerprint
    from echomemo.recovery import existing_library_id

    config = load_config(role_config_path(tmp_path))
    modules = load_modules(config)
    root = config.memory.memory_dir
    with TestClient(create_daemon_app(config, modules)) as client:
        headers = {"X-EchoMemo-Library": existing_library_id(root, config.role_key),
                   "X-EchoMemo-Configuration": settings_fingerprint(config, modules)}
        payload = dict(tool="memory_write", arguments=dict(mode="create", title="Gate", summary="Gate",
                                                            keywords=["gate"], content="Keep this record"))
        assert client.post("/_echomemo/v9/call", headers=headers, json=payload).status_code == 404
        assert not list(root.rglob("*.md"))
        assert client.post("/_echomemo/v10/call", headers=headers, json=payload).status_code == 200
        assert len(list(root.rglob("*.md"))) == 1
