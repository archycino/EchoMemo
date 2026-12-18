"""Import checks for the last format that had a separate wake list."""

from contextlib import closing

import pytest
from pydantic import ValidationError

from echomemo.config import load_config
from echomemo.contracts import TOOL_ARGUMENTS
from echomemo.markdown import patch_frontmatter, parse_markdown
from echomemo.modules import load_modules
from echomemo.recovery import INDEX_FORMAT
from echomemo.service import EchoMemoService


@pytest.mark.parametrize("field", ["", "keywords: [灯塔, Ａ７]\n", "keywords: 灯塔,Ａ７\n"])
def test_old_names_import_once_and_can_be_removed(field):
    body = b"\r\n# Keep\r\n\r\nglossary_terms: example\r\n"
    raw = ("\ufeff---\nid: route\ntitle: 航线\ncustom: true\n" + field +
           'glossary_terms: [" a7 ", "雾礁", "东,西", "雾礁"]\n---\n').encode() + body
    words = ("灯塔", "Ａ７", "雾礁", "东,西") if field else ("a7", "雾礁", "东,西")
    assert parse_markdown(raw, "02_Notes/route.md").keywords == words
    edited = patch_frontmatter(raw, {"summary": "修订"})
    assert edited.startswith(b"\xef\xbb\xbf---") and edited.endswith(body)
    assert b"glossary_terms" not in edited[:-len(body)] and b"custom: true" in edited
    assert parse_markdown(edited, "02_Notes/route.md").keywords == words
    removed = patch_frontmatter(raw, {"keywords": ["灯塔"]})
    assert parse_markdown(removed, "02_Notes/route.md").keywords == ("灯塔",)


def test_upgrade_reindexes_unchanged_files_preserving_the_library(tmp_path, role_config_path):
    path = role_config_path(tmp_path)
    with path.open("a", encoding="utf8") as f:
        f.write('\n[persona]\nglossary_heading = "旧清单"\nrecent_heading = "我的近况"\n')
    config = load_config(path)
    assert not hasattr(config.persona, "glossary_heading")
    modules = load_modules(config)
    with EchoMemoService(config, modules) as service:
        note = service.memory_write("create", title="夜巡", summary="海岸", content="巡查", keywords=["北堤"])
        file = service.writer.root / note["rel_path"]
        raw = file.read_bytes().replace(b"---\n", "---\nglossary_terms: [雾礁Ａ７]\n".encode(), 1)
        file.write_bytes(raw)
        service.indexer.reconcile()
        service.memory_boot()
        with closing(service.indexer.connect()) as db, db:
            db.execute("ALTER TABLE nodes ADD COLUMN glossary_json TEXT NOT NULL DEFAULT '[]'")
            db.execute("UPDATE meta_state SET value='8' WHERE key='index_format'")
            db.execute("DELETE FROM exact_terms")
            db.execute("DELETE FROM nodes_fts")
            identity = db.execute("SELECT value FROM meta_state WHERE key='library_id'").fetchone()
            transactions = db.execute("SELECT count(*) FROM mutation_log").fetchone()

    for _ in range(2):
        with EchoMemoService(config, modules) as service:
            with closing(service.indexer.connect()) as db:
                assert db.execute("SELECT value FROM meta_state WHERE key='index_format'").fetchone() == (str(INDEX_FORMAT),)
                assert db.execute("SELECT value FROM meta_state WHERE key='library_id'").fetchone() == identity
                assert db.execute("SELECT count(*) FROM mutation_log").fetchone() == transactions
                assert "glossary_json" not in {row[1] for row in db.execute("PRAGMA table_info(nodes)")}
            assert file.read_bytes() == raw
            doc = service.memory_read(note["id"], record_usage=False)
            assert doc["keywords"] == ["北堤", "雾礁Ａ７"] and "glossary_terms" not in doc
            boot = service.memory_boot()
            assert "我的近况" in boot and "旧清单" not in boot and "雾礁" not in boot
            assert "glossary" not in service.briefing.build().layers
            for word in ("雾礁a7", "雾礁", "礁", "北堤"):
                hits = service.memory_recall(queries=[word], scope="self", record_usage=False)["hits"]
                assert [hit["id"] for hit in hits] == [note["id"]]


def test_removed_field_is_not_an_mcp_argument():
    write = TOOL_ARGUMENTS["memory_write"]
    assert "glossary_terms" not in write.model_json_schema()["properties"]
    with pytest.raises(ValidationError):
        write.model_validate(dict(mode="update", node_id="watch", glossary_terms=["灯塔"]))
