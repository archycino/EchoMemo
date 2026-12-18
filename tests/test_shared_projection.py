from datetime import UTC, datetime
import json
import pytest

from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.indexer import Indexer
from echomemo.modules import load_modules
from echomemo.scorer import Scorer
from echomemo.shared_projection import SharedProjection, restrict


NOW = datetime(2026, 12, 4, 8, tzinfo=UTC)


def _note(node_id, metadata, body):
    return f"---\nid: {node_id}\n{metadata}\n---\n{body}".encode("utf-8")


def test_projection_excludes_hidden_relations_and_external_references(tmp_path, role_config_path, monkeypatch):
    config = load_config(role_config_path(tmp_path, vault=True))
    private = config.memory.memory_dir / "02_Notes" / "hidden-node.md"
    private.parent.mkdir()
    private.write_bytes(_note("hidden-node", "topics: [drawer]\nupdates: [visible-node]", "unsharedpomegranate"))
    external = config.memory.vault_dir / "external-note.md"
    external.write_text("externalcanary", encoding="utf-8")
    documents = {
        "00_Topics/drawer.md": _note("drawer", "title: Colour drawer", "Drawer body"),
        "02_Notes/visible.md": _note(
            "visible-node",
            "title: 仿真公开标记\ntopics: [hidden-drawer, drawer]\nupdates: [hidden-node]\n"
            "extends: [hidden-node]\nderives: [hidden-node]\nnote_refs: [external-note]\n"
            "status: unknown\nsummary: Shared evidence",
            "## Evidence\n正文 [[drawer]] 和 [[hidden-node]]。\n\n## Evidence\n第二段。\n",
        ),
    }
    for relative, raw in documents.items():
        path = config.memory.memory_dir / relative
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
    indexer = Indexer(config, load_modules(config))
    indexer.reconcile()
    with indexer.snapshot() as db:
        restrict(db, ["drawer", "visible-node"])
        visible = SharedProjection(indexer, db)
        result = visible.recall(queries=["仿真公开标记"], now=NOW)
        assert [hit["id"] for hit in result["hits"]] == ["visible-node"]
        explained = visible.recall(queries=["仿真公开标记"], explain=True, now=NOW)
        assert explained["ranking"]["total"] == 2
        assert explained["hits"][0]["explanation"]["query"]["fields"]
        assert "hidden-node" not in str(explained)
        assert result["hits"][0]["topics"] == ["drawer"]
        assert result["topic_overviews"][0]["child_count"] == 1
        assert not visible.recall(queries=["unsharedpomegranate", "externalcanary"], now=NOW)["hits"]
        assert not visible.recall(queries=[], active_files=[str(external)], now=NOW)["hits"]
        assert not visible.recall(queries=["仿真公开标记"], topics=["hidden-drawer"], now=NOW)["hits"]
        with pytest.raises(WriteError) as missing:
            visible.read("hidden-node")
        assert missing.value.code == "not_found"
        with pytest.raises(WriteError) as ambiguous:
            visible.read("visible-node", section="Evidence")
        assert ambiguous.value.code == "ambiguous_section"
        detail = visible.read("visible-node", section_idx=0)
        assert detail["body"] == "## Evidence\n正文 [[drawer]] 和 [[hidden-node]]。\n\n"
        assert detail["selected_section_idx"] == 0
        assert detail["wikilinks"] == [{"id": "drawer", "title": "Colour drawer", "date": "", "exists": True}]
        assert [child["id"] for child in visible.read("drawer")["children"]] == ["visible-node"]
        for field in ("updates", "extends", "derives", "superseded_by", "note_refs", "warnings", "warning_details"):
            assert detail[field] == []
        assert "rel_path" not in detail
        assert "hidden-node" not in json.dumps({key: value for key, value in detail.items() if key != "body"})
        assert "hidden-drawer" not in json.dumps(result)


def test_projection_matches_visible_ranking_and_exposes_only_current_page(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    modules = load_modules(config)
    documents = {
        "00_Topics/drawer.md": _note("drawer", "title: 配方抽屉\ndate: 2026-12-02", "抽屉"),
        "02_Notes/new.md": _note(
            "new", "keywords: [配方]\nupdates: [old]\ndate: 2026-12-04", "第二份配方",
        ),
        "02_Notes/old.md": _note(
            "old", "keywords: [配方]\ntopics: [drawer]\ndate: 2026-12-03", "第一份配方",
        ),
    }
    for relative, raw in documents.items():
        path = config.memory.memory_dir / relative
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
    indexer = Indexer(config, modules)
    indexer.reconcile()
    arguments = dict(queries=["配方"], layer="L_detail", intent="current", now=NOW)
    with indexer.snapshot() as connection:
        expected = Scorer(indexer).recall(connection=connection, **arguments)
    with indexer.snapshot() as db:
        restrict(db, ["drawer", "new", "old"])
        visible = SharedProjection(indexer, db)
        whole = visible.recall(**arguments)
        assert whole == {**expected, "next_offset": None}
        assert "supplements" not in whole
        first = visible.recall(top_k=1, **arguments)
        assert [hit["id"] for hit in first["hits"]] == ["new"]
        assert "supplements" not in first
        assert first["next_offset"] == 1
        assert first["topic_overviews"] == []
        second = visible.recall(top_k=1, offset=first["next_offset"], **arguments)
        assert [hit["id"] for hit in second["hits"]] == ["old"]
        assert [(s["id"], s["date"]) for s in second["supplements"]] == [("new", "2026-12-04")]
        assert [topic["id"] for topic in second["topic_overviews"]] == ["drawer"]
        assert second["next_offset"] is None
        assert visible.read("old")["superseded_by"][0]["id"] == "new"


def test_literal_han_section_and_scoped_followup(tmp_path, role_config_path):
    from echomemo.service import EchoMemoService
    from echomemo.mcp_server import compact_recall

    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as service:
        old = service.memory_write("create", title="海边", summary="散步记录", keywords=["海岸"],
                                   content="## 散步\n沿木栈道返回。", date="2026-12-02")
        new = service.memory_write("create", title="绕行", summary="入口调整", keywords=["入口"],
                                   content="改从北门进。", updates=[old["id"]], date="2026-12-03..2026-12-04")
        page = compact_recall(service.memory_recall(queries=["道"], scope="self"))
        hit, = page["hits"]
        assert hit["node_id"] == old["id"]
        assert hit["section_idx"] == 0 and "栈道" in hit["snippet"]
        assert hit["related"][0]["id"] == new["id"]
        assert hit["related"][0]["status"] == "active"
        assert hit["version_warnings"] == ["partial_update"]
        assert json.dumps(hit).count(new["id"]) == 1
        assert page["supplements"] == [
            dict(id=new["id"], title="绕行", status="active", summary="入口调整", date="2026-12-03..2026-12-04",
                 links=[dict(via=old["id"], reason="latest_update")])
        ]
        detail = service.memory_read(old["id"], section_idx=0)
        assert detail["related"][0]["summary"] == "入口调整"
        assert "supplements" not in detail
        with service.writer.read_snapshot() as db:
            restrict(db, [old["id"]])
            projected = SharedProjection(service.indexer, db)
            filtered = projected.recall(queries=["道"], now=NOW)
            assert "related" not in filtered["hits"][0]
            assert "supplements" not in filtered
            assert new["id"] not in str(filtered)
            assert "related" not in projected.read(old["id"])


def test_each_hit_keeps_all_direct_paths_and_read_adds_summaries(tmp_path, role_config_path):
    from echomemo.service import EchoMemoService
    from echomemo.mcp_server import compact_recall

    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as service:
        def add(key, **links):
            service.memory_write("create", node_id=key, title=key, summary="概要 " + key,
                                 keywords=[key], content="正文 " + key, **links)

        add("alpha")
        add("beta", extends=["alpha"])
        add("later", updates=["alpha"], extends=["alpha", "beta"])
        add("extra", derives=["alpha"])
        add("another", extends=["alpha"])
        add("indirect", updates=["later"], date="2026-12-04")
        page = compact_recall(service.memory_recall(queries=["alpha", "beta"], scope="self"))
        hits = {h["node_id"]: h for h in page["hits"]}
        links = hits["alpha"]["related"]
        assert {r["id"] for r in links} == {"beta", "later", "extra", "another"}
        assert links[0] == dict(id="later", title="later", status="active", relation="updated_by",
                                also_relations=["extended_by"])
        assert hits["alpha"]["latest_ids"] == ["indirect"]
        assert {r["id"] for r in hits["beta"]["related"]} == {"alpha", "later"}
        assert all("summary" not in r for r in links)
        read = service.memory_read("alpha")["related"]
        assert read == [dict(r, summary="概要 " + r["id"]) for r in links]
        supplement = dict(id="indirect", title="indirect", status="active", summary="概要 indirect", date="2026-12-04",
                          links=[dict(via="alpha", reason="latest_update")])
        assert page["supplements"] == [supplement]
        assert service.memory_read("alpha")["supplements"] == [supplement]
        history = service.memory_recall(queries=["alpha"], intent="history", top_k=1, scope="self")
        assert compact_recall(history)["supplements"] == [supplement]
        both = service.memory_recall(queries=["alpha", "indirect"], scope="self")
        assert both["supplements"] == [dict(id="indirect", links=supplement["links"])]
        assert "supplements" not in service.memory_read("later")
        assert "supplements" not in service._search(queries=["alpha"], top_k=0, scope="self")
        assert "supplements" not in service.memory_browse(scope="self")


def test_terminal_paths_stay_inside_filters_and_grants(tmp_path, role_config_path):
    from echomemo.mcp_server import compact_recall

    config = load_config(role_config_path(tmp_path))
    for key, updates, topic in [("start", "", "public"), ("middle", "start", "private"),
                                ("end", "middle", "public")]:
        path = config.memory.memory_dir / "02_Notes" / (key + ".md")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(_note(key, f"title: {key}\ntopics: [{topic}]\nupdates: [{updates}]\nsummary: {key}", key))
    indexer = Indexer(config, load_modules(config))
    indexer.reconcile()
    with indexer.snapshot() as db:
        view = SharedProjection(indexer, db)
        query = dict(queries=["start"], now=NOW)
        full = view.recall(**query)
        assert full["supplements"][0]["summary"] == "end"
        filtered = view.recall(**query, topics=["public"])
        assert "supplements" not in filtered
        assert not filtered["hits"][0]["evolution"]["latest_candidates"]
        assert filtered["hits"][0]["score"] == full["hits"][0]["score"]
        restrict(db, ["start", "end"])
        group = compact_recall(dict(shared=[view.recall(**query)]))["shared"][0]
        assert "supplements" not in group
        assert "latest_ids" not in group["hits"][0]
        assert "supplements" not in view.read("start")


def test_terminal_preview_budget_and_merged_paths(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    links = {"first": "", "second": "", "bridge": "first, second"}
    links.update({f"leaf{i}": "bridge" for i in range(10)})
    for key, updates in links.items():
        path = config.memory.memory_dir / "02_Notes" / (key + ".md")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(_note(key, f"title: {key}\nupdates: [{updates}]\nsummary: {'长' * 180}", key))
    indexer = Indexer(config, load_modules(config))
    indexer.reconcile()
    with indexer.snapshot() as db:
        restrict(db, links)
        view = SharedProjection(indexer, db)
        page = view.recall(queries=["first", "second", "bridge"], now=NOW, top_k=3)
        cards = page["supplements"]
        assert len(cards) == 10
        assert all({link["via"] for link in c["links"]} == {"first", "second", "bridge"} for c in cards)
        assert all("date" not in c for c in cards)
        assert all(c["summary"] == "长" * 159 + "…" for c in cards[:8])
        assert all(c["summary_omitted"] for c in cards[8:])
        assert view.read(cards[-1]["id"])["summary"] == "长" * 180
