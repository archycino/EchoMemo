from pathlib import Path
import shutil

import pytest

from echomemo import history
from echomemo.config import load_config
from echomemo.errors import WriteError
from echomemo.markdown import parse_markdown
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService
from echomemo.shared_projection import SharedProjection, restrict


def test_keywords_are_searchable_without_injecting_them_into_boot(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as service:
        def lookup(query):
            return service.memory_recall(queries=[query], scope="self", explain=True, record_usage=False)["hits"]

        note = service.memory_write("create", title="观测记录", summary="夜间巡查", content="沿堤步行。",
                                    keywords=["灯塔", "雾礁 Ａ７", "雾礁 a7", " Straße ", "STRASSE", "北岸,西侧"])
        doc = service.memory_read(note["id"], record_usage=False)
        assert doc["keywords"] == ["灯塔", "雾礁 Ａ７", "Straße", "北岸,西侧"]
        assert "雾礁" not in service.memory_boot()
        hit, = lookup("雾礁 a7")
        assert hit["id"] == note["id"]
        assert hit["explanation"]["parts"]["exact"] == 25
        assert lookup("雾礁") and lookup("礁") and lookup("STRASSE")
        assert lookup("灯塔")


def test_keywords_respect_visibility_and_filters(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as service:
        for key, status in (("public", "active"), ("private", "archived")):
            service.memory_write("create", node_id=key, title=key, status=status, summary="夜间巡查",
                                 keywords=["灯塔", "雾礁", key + "code"], content="沿堤步行。")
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


def test_create_requires_keywords_and_preserves_replay(tmp_path, role_config_path):
    config = load_config(role_config_path(tmp_path))
    with EchoMemoService(config, load_modules(config)) as s:
        args = dict(title="巡查", summary="夜间", content="沿堤步行")
        for words in (None, [], [" "]):
            with pytest.raises(WriteError) as error:
                s.memory_write("create", **args, keywords=words)
            assert error.value.code == "missing_fields"
        fields = dict(keywords=[" 雾礁 ", "雾礁"], request_id="replay")
        receipt = s.memory_write("create", **args, **fields)
        assert s.memory_write("create", **args, **fields) == receipt
        assert s.memory_read(receipt["id"])["keywords"] == ["雾礁"]
        with pytest.raises(WriteError) as error:
            s.memory_write("create", **args, keywords=["雾礁"], request_id="replay")
        assert error.value.code == "conflict"
        edit = dict(node_id=receipt["id"], expected_hash=receipt["content_hash"], keywords=[" 雾礁 "])
        assert s.memory_write("update", **edit)["unchanged"]


def test_keyword_move_rename_and_undo(tmp_path, role_config_path):
    original = load_config(role_config_path(tmp_path / "one"))
    moved = load_config(role_config_path(tmp_path / "two"))
    with EchoMemoService(original, load_modules(original)) as s:
        n = s.memory_write("create", title="值班", summary="记录", content="交接。",
                           keywords=["灯塔", "Ａ７", "a7", "西岸"])
        raw = (s.writer.root / n["rel_path"]).read_bytes()
        shutil.copytree(s.writer.root, moved.memory.memory_dir, dirs_exist_ok=True)
    original.memory.memory_dir.rename(tmp_path / "offline")
    with EchoMemoService(moved, load_modules(moved)) as s:
        w = s.writer
        assert s.memory_read(n["id"])["keywords"] == ["灯塔", "Ａ７", "西岸"]
        assert "西岸" not in s.memory_boot() and s.memory_recall(queries=["a7"])["hits"]
        edit = s.memory_write("update", node_id=n["id"], expected_hash=n["content_hash"],
                              keywords=["灯塔", "东湾"])
        assert s.memory_recall(queries=["东湾"])["hits"] and not s.memory_recall(queries=["a7"])["hits"]
        plan = history.undo(w, edit["tx_id"])
        assert "keywords" in plan["files"][0]["diff"]
        history.undo(w, edit["tx_id"], token=plan["token"])
        assert (w.root / n["rel_path"]).read_bytes() == raw
        assert s.memory_recall(queries=["a7"])["hits"] and not s.memory_recall(queries=["东湾"])["hits"]


def test_example_keywords_survive_migration():
    root = Path("examples/shawujing/Memory")
    docs = [parse_markdown(p.read_bytes(), p.relative_to(root)) for p in root.rglob("*.md")]
    assert len(docs) == 64
    assert "流沙河" in next(d for d in docs if d.title == "我是沙悟净").keywords
    assert "九骷髅项珠" in next(d for d in docs if "流沙河皈依" in d.title).keywords
