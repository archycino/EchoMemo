"""Check both lookup routes against the same visible records."""
import pytest

from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.mcp_server import compact_read, compact_recall
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.shared_projection import SharedProjection, restrict


def test_lookup_ranges_and_virtual_navigation(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    for key, folder, fields in [
        ("real", "00_Topics", ""),
        ("span", "02_Notes", "topics: [real, missing]\nstatus: archived\ndate: 2026-03-01..2026-03-05"),
        ("undated", "02_Notes", "topics: [real]"),
        ("alone", "02_Notes", ""),
    ]:
        path = config.memory.memory_dir / folder / f"{key}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"---\nid: {key}\ntitle: compass {key}\n{fields}\n---\nPrivate body", encoding="utf8")
    with EchoMemoService(config, load_modules(config)) as service:
        browse = service.memory_browse
        def ids(**filters):
            page = browse(topics_only=False, **filters)
            assert "Private body" not in str(page)
            assert all(row["summary"] == "" and row["title"] for row in page["catalog"])
            listed = {r["id"] for r in page["catalog"]}
            hits = service.memory_recall(queries=["absent", "compass"], **filters)["hits"]
            assert all(r["summary"] == "" and r["title"] for r in hits)
            assert {r["id"] for r in hits} == listed
            return listed

        search = dict(queries=["compass"], top_k=1)
        first = service.memory_recall(**search)
        assert first["next"] == {"scope": "self", "offset": 1}
        second = service.memory_recall(**search, **first["next"])
        assert first["hits"][0]["id"] != second["hits"][0]["id"]
        page = compact_recall(service.memory_recall(queries=["compass"], scope="self"))
        cards = {card["node_id"]: card for card in page["hits"]}
        assert all("id" not in card for card in cards.values())
        assert {key: card["date"] for key, card in cards.items() if "date" in card} == {
            "span": "2026-03-01..2026-03-05",
        }
        assert {key: card["topic"] for key, card in cards.items() if "topic" in card} == {"real": True}
        assert cards["span"]["topic_ids"] == ["real", "missing"]
        assert page["topic_overviews"] == [dict(id="missing", is_virtual=True)]
        assert service.memory_read("span")["summary"] == ""
        assert ids() == {"real", "span", "undated", "alone"}
        assert ids(topics=["real", "missing"]) == {"span", "undated"}
        assert ids(topics=["missing"]) == {"span"}
        assert ids(date_from="2026-03-05", status=["archived"], folder="02_notes") == {"span"}
        assert ids(date_to="2026-03-01") == {"span"}
        assert not ids(date_from="2026-03-06")
        assert {r["id"] for r in browse()["catalog"]} == {"real", "missing"}
        assert {r["id"] for r in browse(topics=["real"])["catalog"]} == {"span", "undated"}
        assert {r["id"] for r in browse(folder="02_Notes")["catalog"]} == {"span", "undated", "alone"}
        assert [r["id"] for r in browse(status=["archived"])["catalog"]] == ["span"]
        assert [r["id"] for r in browse(date_from="2026-03-05")["catalog"]] == ["span"]
        first = browse(top_k=1)
        assert first["catalog"][0]["is_virtual"]
        assert browse(**first["next"])["catalog"][0]["id"] == "real"
        assert [r["id"] for r in browse(topics_only=True, status=["active"])["catalog"]] == ["real"]
        for invalid in [dict(topics=[]), dict(status=[]), dict(status=["unknown"]),
                        dict(date_from="2026-03-02", date_to="2026-03-01"), dict(date_to="2026-02-29"),
                        dict(owner="other", scope="self"), dict(include_completed=False)]:
            with pytest.raises(WriteError):
                browse(**invalid)
            with pytest.raises(WriteError):
                service.memory_recall(queries=["compass"], **invalid)
        with pytest.raises(WriteError, match="topics_only"):
            browse(topics_only=True, topics=["real"])
        for terms in ([], ["  "], ["ok", ""]):
            with pytest.raises(WriteError, match="memory_browse"):
                service.memory_recall(queries=terms)


def test_virtual_topic_with_detail_id_keeps_mounts_and_shared_scope(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    for key, folder, fields in [
        ("z-real", "00_Topics", ""),
        ("a-real", "00_Topics", ""),
        ("same", "02_Notes", "topics: [a-real]"),
        ("member", "02_Notes", "topics: [z-real, same, a-real]"),
    ]:
        path = config.memory.memory_dir / folder / f"{key}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"---\nid: {key}\ntitle: compass {key}\n{fields}\n---\nBody {key}", encoding="utf8")
    with EchoMemoService(config, load_modules(config)) as service:
        catalog = service.memory_browse()["catalog"]
        virtual, = [row for row in catalog if row["id"] == "same"]
        assert virtual["is_virtual"] and "topics" not in virtual and "summary" not in virtual
        member, = service.memory_browse(topics=["same"])["catalog"]
        assert member["id"] == "member" and member["topics"] == ["z-real", "same", "a-real"]
        assert service.memory_read("same")["body"] == "Body same"
        read = service.memory_read("member")
        assert [(row["id"], row["is_virtual"]) for row in read["topics"]] == [
            ("z-real", False), ("same", True), ("a-real", False),
        ]
        wire = compact_read(read)
        assert wire["topics"] == [
            dict(id="z-real", title="compass z-real", status="active"),
            dict(id="same", is_virtual=True),
            dict(id="a-real", title="compass a-real", status="active"),
        ]
        assert wire["expected_hash"] == read["content_hash"] and not wire["partial"]
        assert "snapshot" in read["topics"][0]  # workbench keeps its own view
        assert dict(id="same", child_ids=["member"]) in service.manager.audit()["virtual_topics"]
        page = compact_recall(service.memory_recall(queries=["compass"], folder="02_Notes", scope="self"))
        assert {row["node_id"] for row in page["hits"]} == {"same", "member"}
        assert all("topic" not in row for row in page["hits"])
        assert next(row for row in page["topic_overviews"] if row["id"] == "same")["is_virtual"]

        with service.writer.read_snapshot() as db:
            restrict(db, ["z-real", "same", "member"])
            projection = SharedProjection(service.indexer, db)
            assert [row["id"] for row in projection.browse()["catalog"]] == ["z-real"]
            assert projection.browse(topics=["same"])["catalog"] == []
            assert [row["id"] for row in projection.read("member")["topics"]] == ["z-real"]
            assert projection.read("same")["body"] == "Body same"
