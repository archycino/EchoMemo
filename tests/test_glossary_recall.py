from contextlib import closing
from pathlib import Path
import shutil

import pytest

from echomemo import history, identity
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.markdown import parse_markdown
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.shared_projection import SharedProjection, restrict
from echomemo.tokenizer import normalize_text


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
        assert hit["explanation"]["parts"]["query"] > 0
        assert lookup("雾礁") and lookup("礁")
        ordinary = lookup("灯塔")
        service.memory_write("update", node_id=note["id"], expected_hash=note["content_hash"],
                             glossary_terms=["灯塔"])
        assert lookup("雾礁 a7") == [hit]
        assert lookup("灯塔") == ordinary
        assert "雾礁 Ａ７" not in service.memory_boot()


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
            note = legacy(service)
            with closing(service.indexer.connect()) as db:
                db.execute("DELETE FROM exact_terms WHERE term='雾礁'")
            assert not service.memory_recall(queries=["雾礁"], scope="self")["hits"]

    with EchoMemoService(config, modules) as upgraded:
        hit, = upgraded.memory_recall(queries=["雾礁"], scope="self")["hits"]
        assert hit["id"] == note["id"]
        assert upgraded.memory_read(hit["id"])["content_hash"] == note["content_hash"]


def legacy(service, *, fields="keywords: [灯塔]"):
    path = service.writer.root / "02_Notes/watch.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"---\nid: watch\ntitle: 巡查\nsummary: 夜间记录\n{fields}\n"
                    "glossary_terms: [雾礁]\n---\n沿堤步行。\n", encoding="utf-8")
    service.indexer.reconcile()
    return service.memory_read("watch", record_usage=False)


@pytest.mark.parametrize("fields", ["", "keywords: [灯塔]"])
def test_legacy_only_becomes_searchable_when_wake_selection_is_edited(tmp_path, role_config_path, fields):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as s:
        before = legacy(s, fields=fields)
        info = s.memory_write("update", node_id="watch", expected_hash=before["content_hash"], summary="晨间记录")
        note = s.memory_read("watch")
        assert note["keywords"] == before["keywords"] and note["glossary_terms"] == ["雾礁"]
        assert s.memory_recall(queries=["雾礁"])["hits"]
        assert not s.memory_recall(queries=["礁"])["hits"]
        s.memory_write("update", node_id="watch", expected_hash=info["content_hash"], glossary_terms=[])
        assert s.memory_read("watch")["keywords"] == [*before["keywords"], "雾礁"]
        assert "雾礁" not in s.memory_boot()
        assert s.memory_recall(queries=["礁"])["hits"]


def test_keywords_sync_normalize_preserve_and_prune(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as s:
        legacy(s, fields="keywords: [灯塔, 东岸]")
        def update(words, wake, **patch):
            before = s.memory_read("watch")
            result = s.memory_write("update", node_id="watch", expected_hash=before["content_hash"], **patch)
            note = s.memory_read("watch")
            assert (note["keywords"], note["glossary_terms"]) == (words, wake)
            return result

        update(["东岸"], ["雾礁"], keywords=[" 东岸 ", "东岸"])
        update(["东岸", "雾礁", "Straße"], ["雾礁", "Straße"], glossary_terms=["雾礁", " Straße ", "STRASSE"])
        update(["雾礁", "STRASSE"], ["雾礁", "STRASSE"], keywords=["雾礁", "STRASSE"])
        update(["雾礁"], ["雾礁"], keywords=["雾礁"])
        update(["Ａ７", "北岸,西侧", "雾礁"], ["Ａ７", "雾礁"],
               keywords=[" Ａ７", "a7", "北岸,西侧"], glossary_terms=["A7", "雾礁", "雾礁", ""])
        assert update(["Ａ７", "北岸,西侧", "雾礁"], ["Ａ７", "雾礁"], glossary_terms=[" a7 ", "雾礁"])["unchanged"]
        update(["Ａ７", "北岸,西侧"], [], keywords=["Ａ７", "北岸,西侧"], glossary_terms=[])


def test_create_requires_keywords_preserves_replay_and_empty_field_omission(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as s:
        args = dict(title="巡查", summary="夜间", content="沿堤步行")
        for words in (None, [], [" "]):
            with pytest.raises(WriteError) as error:
                s.memory_write("create", **args, keywords=words, glossary_terms=["雾礁"])
            assert error.value.code == "missing_fields"
        fields = dict(keywords=[" 雾礁 ", "雾礁"], glossary_terms=[], request_id="replay")
        receipt = s.memory_write("create", **args, **fields)
        assert s.memory_write("create", **args, **fields) == receipt
        path = s.writer.root / receipt["rel_path"]
        assert b"glossary_terms" not in path.read_bytes()
        edit = dict(node_id=receipt["id"], expected_hash=receipt["content_hash"], glossary_terms=[])
        assert s.memory_write("update", **edit)["unchanged"]
        s.memory_write("update", **edit, summary="夜班")
        assert b"glossary_terms" not in path.read_bytes()


def test_keyword_move_rename_and_undo(tmp_path, role_config_path):
    original = load_config(role_config_path(tmp_path / "one"))
    moved = load_config(role_config_path(tmp_path / "two"))
    with EchoMemoService(original, load_modules(original)) as s:
        n = s.memory_write("create", title="值班", summary="记录", content="交接。",
                           keywords=["灯塔", "Ａ７"], glossary_terms=["a7", "西岸"])
        raw = (s.writer.root / n["rel_path"]).read_bytes()
        shutil.copytree(s.writer.root, moved.memory.memory_dir, dirs_exist_ok=True)
    original.memory.memory_dir.rename(tmp_path / "offline")
    with EchoMemoService(moved, load_modules(moved)) as s:
        w = s.writer
        assert s.memory_read(n["id"])["keywords"] == ["灯塔", "Ａ７", "西岸"]
        assert "Ａ７ · 西岸" in s.memory_boot() and s.memory_recall(queries=["a7"])["hits"]
        edit = s.memory_write("update", node_id=n["id"], expected_hash=n["content_hash"],
                              keywords=["灯塔", "东湾"], glossary_terms=["东湾"])
        assert "东湾" in s.memory_boot() and "Ａ７" not in s.memory_boot()
        plan = history.undo(w, edit["tx_id"])
        assert "glossary_terms" in plan["files"][0]["diff"]
        history.undo(w, edit["tx_id"], token=plan["token"])
        assert (w.root / n["rel_path"]).read_bytes() == raw and "Ａ７ · 西岸" in s.memory_boot()


def test_one_name_across_notes_archive_restore_and_custom_heading(tmp_path, role_config_path):
    cfg_file = role_config_path(tmp_path)
    config = load_config(cfg_file)
    with EchoMemoService(config, load_modules(config)) as s:
        def create(key, word):
            return s.memory_write("create", node_id=key, title=key, summary="夜班", content="沿堤步行。",
                                  keywords=[word, "普通线索"], glossary_terms=[word])

        first = create("alpha", "雾礁 Ａ７")
        second = create("beta", "雾礁 a7")
        boot = s.memory_boot()
        assert "## 唤醒关键词\n雾礁 Ａ７\n" in boot
        assert "普通线索" not in boot and "雾礁 a7" not in boot
        s.memory_write("update", node_id="alpha", expected_hash=first["content_hash"], glossary_terms=[])
        assert "## 唤醒关键词\n雾礁 a7\n" in s.memory_boot()
        saved = s.memory_write("update", node_id="beta", expected_hash=second["content_hash"], status="archived")
        assert "## 唤醒关键词" not in s.memory_boot()
        s.memory_write("update", node_id="beta", expected_hash=saved["content_hash"], status="active")
        assert "## 唤醒关键词\n雾礁 a7\n" in s.memory_boot()

    with cfg_file.open("a", encoding="utf-8") as f:
        f.write('\n[persona]\nglossary_heading = "巡查提示"\n')
    config = load_config(cfg_file)
    with EchoMemoService(config, load_modules(config)) as s:
        assert "## 巡查提示\n雾礁 a7\n" in s.memory_boot()


def test_example_wake_words_belong_to_keywords():
    root = Path("examples/shawujing/Memory")
    docs = [parse_markdown(p.read_bytes(), p.relative_to(root)) for p in root.rglob("*.md")]
    assert len(docs) == 64
    for doc in docs:
        assert set(map(normalize_text, doc.glossary_terms)) <= set(map(normalize_text, doc.keywords))
