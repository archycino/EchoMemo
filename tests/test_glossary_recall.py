from contextlib import closing

from echomemo import identity
from echomemo.config import load_config
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.shared_projection import SharedProjection, restrict


def test_glossary_round_trip_and_ordinary_ranking(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as service:
        def lookup(query):
            return service.memory_recall(queries=[query], scope="self", explain=True, record_usage=False)["hits"]

        note = service.memory_write("create", title="观测记录", summary="夜间巡查", keywords=["灯塔"],
                                    content="沿堤步行。", glossary_terms=["雾礁 Ａ７"])
        assert "雾礁 Ａ７" in service.memory_boot()
        hit, = lookup("雾礁 a7")
        assert hit["id"] == note["id"]
        assert hit["explanation"]["parts"]["exact"] == 25
        assert hit["explanation"]["parts"]["query"] == 0
        assert "snippet" not in hit
        assert not lookup("雾礁")
        assert not lookup("礁")
        assert not lookup("雾礁 a7 在哪里")

        ordinary = lookup("灯塔")
        service.memory_write("update", node_id=note["id"], expected_hash=note["content_hash"],
                             glossary_terms=["灯塔", "雾礁 B8"])
        assert not lookup("雾礁 a7")
        assert lookup("雾礁 B8")[0]["id"] == note["id"]
        assert lookup("灯塔") == ordinary


def test_glossary_respects_visibility_and_filters(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as service:
        for key, status in (("public", "active"), ("private", "archived")):
            service.memory_write("create", node_id=key, title=key, status=status, summary="夜间巡查",
                                 keywords=["灯塔"], content="沿堤步行。", glossary_terms=["雾礁", key + "code"])
        query = dict(queries=["雾礁"], explain=True)
        with service.writer.read_snapshot() as db:
            view = SharedProjection(service.indexer, db)
            assert {hit["id"] for hit in view.recall(**query)["hits"]} == {"public", "private"}
            assert [hit["id"] for hit in view.recall(**query, status=["active"])["hits"]] == ["public"]
            restrict(db, ["public"])
            result = view.recall(**query)
            assert [hit["id"] for hit in result["hits"]] == ["public"]
            assert result["ranking"]["matched"] == 1
            assert not view.recall(queries=["privatecode"])["hits"]


def test_existing_index_recovers_glossary_from_unchanged_markdown(tmp_path, role_config_path, monkeypatch):
    config = load_config(role_config_path(tmp_path))
    modules = load_modules(config)
    with monkeypatch.context() as old:
        old.setattr(identity, "PARSE_VERSION", 7)
        with EchoMemoService(config, modules) as service:
            note = service.memory_write("create", title="值班", summary="巡查记录", keywords=["灯塔"],
                                        content="沿堤步行。", glossary_terms=["雾礁"])
            with closing(service.indexer.connect()) as db:
                db.execute("DELETE FROM exact_terms WHERE term='雾礁'")
            assert not service.memory_recall(queries=["雾礁"], scope="self")["hits"]

    with EchoMemoService(config, modules) as upgraded:
        hit, = upgraded.memory_recall(queries=["雾礁"], scope="self")["hits"]
        assert hit["id"] == note["id"]
        assert upgraded.memory_read(hit["id"])["content_hash"] == note["content_hash"]
