import json

import pytest

from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.mcp_server import compact_recall
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.shared_projection import restrict, SharedProjection


@pytest.fixture
def service(tmp_path, role_config_path):
    cfg = load_config(role_config_path(tmp_path))
    with EchoMemoService(cfg, load_modules(cfg)) as svc:
        yield svc


def add(service, key, **meta):
    return service.invoke("memory_write", dict(mode="create", node_id=key, title=key,
                          keywords=[key], summary="summary " + key, content="body " + key, **meta))


def recall(service, key, **opts):
    return compact_recall(service.memory_recall(queries=[key], scope="self", top_k=1, **opts))


def test_causes_are_directional_and_local_to_visible_endpoints(service):
    add(service, "cause")
    add(service, "event", caused_by=["cause"])
    add(service, "effect", caused_by=["event"])
    row = service.memory_read("event")
    assert [r["id"] for r in row["caused_by"]] == ["cause"]
    assert [r["id"] for r in row["causes"]] == ["effect"]
    page = recall(service, "event")
    assert {r["id"]: r["relation"] for r in page["hits"][0]["related"]} == {
        "cause": "caused_by", "effect": "causes",
    }
    assert "supplements" not in page
    index = service.writer.indexer
    with index.snapshot() as db:
        restrict(db, ["cause", "event"])
        view = SharedProjection(index, db)
        assert view.read("event")["causes"] == []
        assert "effect" not in json.dumps(view.recall(queries=["event"]))


def test_update_previews_stop_at_the_last_visible_version(service):
    add(service, "original", date="2026-11-01", folder="02_Notes", topics=["public"])
    add(service, "revision", date="2026-11-10..2026-11-12", updates=["original"], status="paused")
    add(service, "final", date="2026-11-20", updates=["revision"])
    for filters in (dict(date_to="2026-11-09"), dict(folder="02_Notes"), dict(topics=["public"]),
                    dict(status=["active"])):
        page = recall(service, "original", **filters)
        assert page["hits"][0]["node_id"] == "original"
        assert "supplements" not in page
        assert "version_warnings" not in page["hits"][0]
        assert "revision" not in str(page) and "final" not in str(page)

    page = recall(service, "original", date_to="2026-11-10")
    assert "final" not in str(page)
    assert page["supplements"] == [
        dict(id="revision", title="revision", status="paused", summary="summary revision",
             date="2026-11-10..2026-11-12", links=[dict(via="original", reason="latest_update")])
    ]
    assert recall(service, "original")["supplements"][0]["id"] == "final"


def test_topic_routes_are_independent_and_members_remain_navigable(service):
    add(service, "former", folder="00_Topics")
    add(service, "bridge", folder="00_Topics", succeeds_topic=["former"])
    add(service, "current", folder="00_Topics", succeeds_topic=["bridge"], date="2026-11-20")
    add(service, "different", updates=["bridge"])
    add(service, "member", topics=["current", "virtual"])
    page = recall(service, "former")
    assert "latest_ids" not in page["hits"][0]
    assert [(r["id"], r["links"]) for r in page["supplements"]] == [
        ("current", [dict(via="former", reason="topic_successor")]),
    ]
    assert page["supplements"][0]["date"] == "2026-11-20"
    assert service.memory_read("former")["succeeded_by_topic"][0]["id"] == "bridge"
    assert service.memory_read("current")["children"][0]["id"] == "member"
    page = recall(service, "member")
    assert page["hits"][0]["topic_ids"] == ["current", "virtual"]
    assert page["topic_overviews"] == [dict(id="current", title="current", summary="summary current"),
                                       dict(id="virtual", is_virtual=True)]
    with pytest.raises(WriteError, match="succeeds_topic"):
        add(service, "wrong", succeeds_topic=["current"])
    with pytest.raises(WriteError, match="succeeds_topic"):
        add(service, "wrong", folder="00_Topics", succeeds_topic=["member"])
    assert "supplements" not in recall(service, "former", topics=["former", "current"])


def test_topic_branches_and_cycles_never_become_update_warnings(service):
    add(service, "origin", folder="00_Topics")
    for key in ("east", "west"):
        add(service, key, folder="00_Topics", succeeds_topic=["origin"])
    page = recall(service, "origin")
    assert page["hits"][0]["topic_warnings"] == ["branching"]
    assert "version_warnings" not in page["hits"][0]
    assert {row["id"] for row in page["supplements"]} == {"east", "west"}
    service.memory_write("update", node_id="origin", succeeds_topic=["east"],
                         expected_hash=service.memory_read("origin")["content_hash"])
    page = recall(service, "origin")
    assert page["hits"][0]["topic_warnings"] == ["cycle"]
    assert [row["id"] for row in page["supplements"]] == ["west"]
