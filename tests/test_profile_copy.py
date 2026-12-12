"""Recovery must follow a copied role without replaying changes into the original."""

from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3

import pytest

from echomemo import recovery
from echomemo.briefing import Briefing, read_offline_cache
from echomemo.config import load_config, read_toml
from echomemo.copy_profile import copy_profile
from echomemo.errors import IndexErrorState
from echomemo.installer import create_profile
from echomemo.recovery import LibraryStateError
from echomemo.writer import Writer


def _identity(writer):
    with closing(writer.store.connect()) as db:
        return dict(db.execute("SELECT key, value FROM meta_state WHERE key IN ('role', 'memory_root', 'library_id')"))


def test_copy_recovers_pending_creation_and_preserves_receipts(tmp_path):
    path = create_profile(tmp_path, "dev", "atlas")
    original = Writer(load_config(path))
    first = dict(summary="记录摘要", keywords=["记录词"], folder="02_Notes", content="first", title="First", request_id="one")
    second = dict(summary="记录摘要", keywords=["记录词"], folder="02_Notes", content="second", title="Second", request_id="two")
    saved = original.write("create", **first)

    def interrupt(phase, *_):
        if phase == "prepared":
            raise InterruptedError("simulated stop after journal commit")

    original.store.checkpoint = interrupt
    with pytest.raises(InterruptedError):
        original.write("create", **second)
    target = tmp_path / "backup/dev/atlas"
    restored = Writer(load_config(copy_profile(path, target)))
    assert _identity(original)["library_id"] != _identity(restored)["library_id"]
    restored.rebuild()
    assert restored.write("create", **first).tx_id == saved.tx_id
    recovered = restored.store.receipt("two")
    assert recovered is not None
    assert restored.write("create", **second).tx_id == recovered[1]["tx_id"]
    assert original.store.receipt("two") is None
    assert len(list(original.root.rglob("*.md"))) == 1
    assert len(list(restored.root.rglob("*.md"))) == 2
    with pytest.raises(ValueError):
        copy_profile(path, target)
    with pytest.raises(ValueError):
        copy_profile(path, original.root / "nested")


def test_markdown_alone_rebuilds_in_a_fresh_role(tmp_path):
    original = Writer(load_config(create_profile(tmp_path, "dev", "atlas")))
    topic = original.write("create", summary="记录摘要", keywords=["记录词"], content="记录正文", layer="L_topic", title="Atlas", pinned="core", request_id="first")
    note = original.write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", title="Weather", content="Northern wind", topics=[topic.id])
    fresh = Writer(load_config(create_profile(tmp_path / "fresh", "dev", "atlas")))
    for item in (topic, note):
        target = fresh.root / item.rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original.root / item.rel_path, target)
    fresh.rebuild()
    assert fresh.store.receipt("first") is None
    assert _identity(fresh)["library_id"] != _identity(original)["library_id"]
    with closing(fresh.store.connect()) as db:
        assert db.execute("SELECT pinned FROM nodes WHERE node_id=?", (topic.id,)).fetchone() == ("core",)
        assert db.execute("SELECT child_id, topic_id FROM node_topics").fetchall() == [(note.id, topic.id)]
    assert (fresh.root / note.rel_path).read_bytes() == (original.root / note.rel_path).read_bytes()


def test_misplaced_or_missing_state_never_becomes_a_fresh_role(tmp_path):
    path = create_profile(tmp_path, "dev", "atlas")
    writer = Writer(load_config(path))
    other = create_profile(tmp_path / "other", "dev", "atlas")
    other_writer = Writer(load_config(other))
    shutil.copy2(writer.store.database, other_writer.store.database)
    with pytest.raises(LibraryStateError, match="another memory library"):
        Writer(load_config(other))
    shutil.rmtree(writer.config.data_dir)
    with pytest.raises(LibraryStateError, match="missing"):
        Writer(load_config(path))


def test_move_preserves_library_identity_and_receipts(tmp_path):
    path = create_profile(tmp_path, "dev", "atlas")
    writer = Writer(load_config(path))
    request = dict(summary="记录摘要", keywords=["记录词"], folder="02_Notes", content="first", title="First", request_id="one")
    saved = writer.write("create", **request)
    identity = _identity(writer)
    target = path.parent.rename(tmp_path / "moved")
    moved = Writer(load_config(target / path.name))
    assert _identity(moved) == identity == {
        "library_id": (target / ".echomemo-initialized").read_text().strip(),
        "memory_root": "Memory", "role": "dev/atlas",
    }
    assert moved.write("create", **request).tx_id == saved.tx_id


@pytest.mark.parametrize("published_marker", [False, True])
def test_initialization_resumes_after_interruption(tmp_path, monkeypatch, published_marker):
    path = create_profile(tmp_path, "dev", "atlas")
    marker = path.parent / ".echomemo-initialized"
    publish = recovery._write_library_marker

    def interrupt(path, library_id):
        if published_marker:
            publish(path, library_id)
        raise InterruptedError("simulated shutdown during initialization")

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "_write_library_marker", interrupt)
        with pytest.raises(InterruptedError):
            Writer(load_config(path))
    assert marker.exists() == published_marker
    writer = Writer(load_config(path))
    assert _identity(writer)["library_id"] == marker.read_text().strip()
    assert _identity(writer)["memory_root"] == "Memory"


def test_missing_or_foreign_marker_cannot_claim_portable_database(tmp_path):
    path = create_profile(tmp_path, "dev", "atlas")
    writer = Writer(load_config(path))
    briefing = Briefing(writer)
    try:
        briefing.build()
    finally:
        briefing.close()
    assert read_offline_cache(writer.config, writer.modules) is not None
    marker = path.parent / ".echomemo-initialized"
    marker.unlink()
    assert read_offline_cache(writer.config, writer.modules) is None
    with pytest.raises(LibraryStateError, match="another memory library"):
        Writer(load_config(path))
    other = create_profile(tmp_path, "dev", "other")
    Writer(load_config(other))
    shutil.copy2(other.parent / marker.name, marker)
    assert read_offline_cache(writer.config, writer.modules) is None
    with pytest.raises(LibraryStateError, match="another memory library"):
        Writer(load_config(path))


def test_ownerless_database_cannot_be_claimed(tmp_path):
    path = create_profile(tmp_path, "dev", "atlas")
    database = path.parent / ".data" / "index.sqlite"
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE foreign_data (value TEXT)")
    with pytest.raises(LibraryStateError, match="another memory library"):
        Writer(load_config(path))
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("foreign_data",)]


@pytest.mark.parametrize("version", ["6", "7", "999"])
def test_unsupported_database_is_untouched(tmp_path, version):
    path = create_profile(tmp_path, "dev", "atlas")
    writer = Writer(load_config(path))
    marker = path.parent / ".echomemo-initialized"
    with closing(writer.store.connect()) as db:
        db.execute("UPDATE meta_state SET value=? WHERE key='index_format'", (version,))
    old = _identity(writer)
    with pytest.raises(IndexErrorState, match="Unsupported database format"):
        Writer(load_config(path))
    target = tmp_path / "unpublished"
    with pytest.raises(IndexErrorState, match="Unsupported database format"):
        copy_profile(path, target)
    assert not target.exists()
    assert _identity(writer) == old
    assert marker.read_text().strip() == old["library_id"]


def test_copy_rebases_relative_external_vault_without_retargeting(tmp_path):
    path = create_profile(tmp_path, "profiles", "atlas")
    vault = tmp_path / "Shared notes"
    vault.mkdir()
    original_config = (
        '# ../../Shared notes\n[profile]\nenvironment = "profiles"\nname = "atlas"\n'
        '[memory]\n"vault_dir" = """../../Shared notes""" # external notes\n'
        '[persona]\nopening_note = "../../Shared notes"\n'
    )
    path.write_text(original_config, encoding="utf-8")
    Writer(load_config(path))
    target = tmp_path / "backup" / "deeper" / "profiles" / "atlas"
    other_vault = target.parents[1] / vault.name
    other_vault.mkdir(parents=True)
    copied = copy_profile(path, target)
    assert load_config(copied).memory.vault_dir == vault
    assert path.read_text(encoding="utf-8") == original_config
    assert copied.read_text(encoding="utf-8") == original_config.replace(
        '"""../../Shared notes"""', '"../../../../Shared notes"',
    )
    assert not Path(read_toml(copied)["memory"]["vault_dir"]).is_absolute()


def test_unconfigured_notes_are_unchecked(tmp_path):
    path = create_profile(tmp_path, "dev", "atlas")
    writer = Writer(load_config(path))
    writer.write("create", summary="记录摘要", keywords=["记录词"], folder="02_Notes", title="Station", content="观测站",
                 note_refs=["maps/station.md"])
    with closing(writer.store.connect()) as db:
        assert db.execute("SELECT exists_in_vault FROM vault_refs").fetchall() == [(None,)]


@pytest.mark.parametrize("name", ["index.sqlite", "boot.json"])
def test_shared_runtime_file_is_rejected(tmp_path, name):
    path = create_profile(tmp_path, "dev", "atlas")
    writer = Writer(load_config(path))
    file = writer.config.data_dir / name
    file.touch(exist_ok=True)
    try:
        os.link(file, tmp_path / "shared")
    except OSError as error:
        pytest.skip(f"Hard links unavailable: {error}")
    with pytest.raises(LibraryStateError, match="private regular file"):
        Writer(load_config(path))


@pytest.mark.parametrize("environment, name", [("demo", "atlas"), ("dev", "other")])
def test_relabeling_a_role_cannot_reuse_its_journal(tmp_path, environment, name):
    path = create_profile(tmp_path, "dev", "atlas")
    Writer(load_config(path))
    path.write_text(
        f'[profile]\nenvironment = "{environment}"\nname = "{name}"\n', encoding="utf-8",
    )
    target = tmp_path / "backup" / "atlas"
    with pytest.raises(LibraryStateError, match="source journal"):
        copy_profile(path, target)
    assert not target.exists()
    with pytest.raises(LibraryStateError, match="belongs to dev/atlas"):
        Writer(load_config(path))


@pytest.mark.parametrize("declaration", [
    "memory.'vault_dir' = 'old' # retain this comment",
    'memory = { vault_dir = "old", recent_window_days = 5 } # retain this comment',
    '[memory]\n"vault_dir" = "old" # retain this comment',
])
def test_rebase_only_changes_the_requested_toml_field(declaration):
    import tomllib
    from echomemo.copy_profile import _replace_memory_path

    raw = (declaration + "\n[persona]\nopening_note = 'old'\n").replace("\n", "\r\n")
    target = r"D:\笔记\folder with spaces"
    changed = _replace_memory_path(raw, tomllib.loads(raw), "vault_dir", target)
    expected = tomllib.loads(raw)
    expected["memory"]["vault_dir"] = target
    assert tomllib.loads(changed) == expected
    assert "# retain this comment\r\n[persona]\r\nopening_note = 'old'\r\n" in changed


def test_failed_initial_schema_is_not_published_and_can_restart(tmp_path, monkeypatch):
    path = create_profile(tmp_path, "dev", "atlas")
    config = load_config(path)
    with monkeypatch.context() as patch:
        patch.setattr(recovery, "_RECOVERY_SCHEMA", recovery._RECOVERY_SCHEMA + "INVALID SQL;")
        with pytest.raises(sqlite3.OperationalError):
            Writer(config)
    assert not (path.parent / ".echomemo-initialized").exists()
    with closing(sqlite3.connect(config.data_dir / "index.sqlite")) as db:
        assert not db.execute("SELECT name FROM sqlite_schema").fetchall()
    writer = Writer(config)
    with closing(writer.store.connect()) as db, db:
        db.execute("DROP TABLE write_receipts")
    with pytest.raises(LibraryStateError, match="write_receipts"):
        copy_profile(path, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()
    with pytest.raises(LibraryStateError, match="write_receipts"):
        Writer(config)
