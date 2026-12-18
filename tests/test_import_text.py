from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
from threading import Barrier

import pytest

from echomemo.config import load_config
from echomemo.import_text import import_text
from echomemo.installer import InstallError, create_profile
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService


def save(root, relative, contents):
    path = root / relative
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(contents)
    return path


def test_shawujing_release_example(tmp_path):
    sample = Path(__file__).resolve().parents[1] / "examples" / "shawujing"
    result = import_text(sample / "Memory", tmp_path, "demo", "shawujing", name="沙悟净（示例）")
    assert result["indexed"] == 64
    config_path = Path(result["config"])
    vault = shutil.copytree(sample / "Vault", config_path.parent / "Vault")
    assert len(list(vault.rglob("*.md"))) == 3
    with config_path.open("a", encoding="utf8") as settings:
        settings.write('\n[memory]\nvault_dir = "Vault"\n')
    config = load_config(config_path)
    with EchoMemoService(config, load_modules(config)) as service:
        assert "沙悟净" in service.memory_boot()
        assert len(service.memory_browse(scope="self")["catalog"]) == 16
        members = service.memory_browse(topics=["tpc_luggage"], scope="self")["catalog"]
        assert "lug_inventory_v3" in {m["id"] for m in members}
        current = service.memory_read("lug_inventory_v3")
        previous = service.memory_read(current["updates"][0]["id"])
        first = service.memory_read(previous["updates"][0]["id"])
        assert (previous["id"], first["id"]) == ("lug_inventory_v2", "lug_inventory_v1")
        passport = service.memory_read("lug_passport_stamps")
        assert passport["note_refs"] == [{"path": "文书/通关文牒抄件与沿途宝印.md", "exists": True}]


def test_import_rebuilds_mounts_and_both_directions_from_markdown_alone(tmp_path):
    source, home = tmp_path / "export", tmp_path / "home"
    topic_raw = "\ufeff---\r\nid: drawer\r\ntitle: 领取通知\r\nextra: keep # exactly\r\n---\r\n北馆位置。\r\n".encode()
    old_raw = b"---\nid: earlier\ntitle: Original Notice\n---\nBring a receipt.\n"
    new_raw = b"---\nid: later\ntopics: [drawer]\nupdates: [earlier]\n---\nGo north. See [[Original Notice]].\n"
    plain_raw = b"# Loose pages\n\nWithout YAML.\n"
    originals = {"00_Topics/领取.md": topic_raw, "多层/通知/初版.md": old_raw,
                 "03_Journal/后来.md": new_raw, "散文.MD": plain_raw}
    for relative, raw in originals.items():
        save(source, relative, raw)
    main = source / "03_Journal/后来.md"
    mtime = main.stat().st_mtime_ns - 500_000_000_000
    os.utime(main, ns=(main.stat().st_atime_ns, mtime))
    database = save(source, ".data/index.sqlite", b"unreadable old database")
    save(source, "config.toml", b"not a setting we should import")
    result = import_text(source, home, "dev", "fresh", name="新角色", user_label="读者")
    assert tuple(result[key] for key in ("copied", "indexed", "topics", "mounts", "relations")) == (4, 4, 1, 1, 2)
    assert json.loads(json.dumps(result)) == result
    config = load_config(result["config"], use_environment=False)
    assert config.persona.self_name == "新角色" and config.persona.user_label == "读者"
    memory = config.memory.memory_dir
    for relative, raw in originals.items():
        assert (source / relative).read_bytes() == raw
        imported = relative if "/" in relative else "02_Notes/" + relative
        assert (memory / imported).read_bytes() == raw
    assert database.read_bytes() == b"unreadable old database"
    assert (memory / "03_Journal/后来.md").stat().st_mtime_ns == main.stat().st_mtime_ns
    assert not (memory / "config.toml").exists()
    with EchoMemoService(config, load_modules(config)) as service:
        old, new = service.memory_read("earlier"), service.memory_read("later")
        assert [e["id"] for e in old["updated_by"]] == ["later"]
        assert [e["id"] for e in old["linked_from"]] == ["later"]
        assert [e["id"] for e in new["updates"]] == ["earlier"]
        assert [e["id"] for e in new["wikilinks"]] == ["earlier"]
        assert [e["id"] for e in new["topics"]] == ["drawer"]
        assert [e["id"] for e in service.memory_read("drawer")["children"]] == ["later"]


def test_import_reports_conflict_hidden_links_and_bad_markdown(tmp_path):
    source, home = tmp_path / "export", tmp_path / "home"
    buried = save(source, "02_Notes/paper.md", b"---\nid: same\n---\nPreferred relative path.")
    loose = save(source, "paper.md", b"Duplicate path after routing.")
    duplicate = save(source, "other/same.md", b"---\nid: same\n---\nSame ID, separate file.")
    invalid = save(source, "other/bad.md", b"invalid UTF-8 \xff")
    save(source, ".hidden/secret.md", b"Hidden content.")
    secret = save(tmp_path, "outside.md", b"Outside content.")
    os.link(secret, source / "hard-link.md")
    result = import_text(source, home, "dev", "fresh")
    assert (result["copied"], result["indexed"]) == (3, 1)
    issues = {(issue["rel_path"], issue["code"]) for issue in result["issues"]}
    assert {("paper.md", "path_conflict"), ("other/same.md", "duplicate_id"),
            (".hidden", "hidden_path"), ("hard-link.md", "linked_path")} <= issues
    assert any(path == "other/bad.md" for path, _ in issues)
    memory = Path(result["config"]).parent / "Memory"
    assert (memory / "02_Notes/paper.md").read_bytes() == buried.read_bytes()
    assert (memory / "other/same.md").read_bytes() == duplicate.read_bytes()
    assert (memory / "other/bad.md").read_bytes() == invalid.read_bytes()
    assert not (memory / "02_Notes/hard-link.md").exists()
    assert loose.read_bytes() == b"Duplicate path after routing."


def test_import_does_not_follow_linked_files_or_directories(tmp_path):
    source, home = tmp_path / "export", tmp_path / "home"
    outside = save(tmp_path, "outside/private.md", b"Private text.")
    save(source, "public.md", b"Only public text.")
    try:
        (source / "file-link.md").symlink_to(outside)
        (source / "folder-link").symlink_to(outside.parent, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Symbolic links unavailable: {error}")
    result = import_text(source, home, "dev", "fresh")
    assert result["indexed"] == 1
    skipped = {issue["rel_path"] for issue in result["issues"] if issue["code"] == "linked_path"}
    assert skipped == {"file-link.md", "folder-link"}
    with pytest.raises(InstallError, match="链接"):
        import_text(source / "folder-link", home, "dev", "linked")


def test_import_rejects_existing_roles_and_never_writes_inside_source(tmp_path):
    source, home = tmp_path / "export", tmp_path / "home"
    original = save(source, "article.md", b"Source remains intact.")
    existing = create_profile(home, "dev", "existing")
    original_config = existing.read_bytes()
    with pytest.raises(InstallError, match="已存在"):
        import_text(source, home, "dev", "existing")
    assert existing.read_bytes() == original_config
    with pytest.raises(InstallError, match="之外"):
        import_text(source, source / "inner", "dev", "nested")
    assert {path.name for path in source.iterdir()} == {original.name}


def test_new_role_is_unpublished_when_indexing_fails(tmp_path, monkeypatch):
    source, home = tmp_path / "export", tmp_path / "home"
    save(source, "article.md", b"Source remains intact.")

    def fail(*_):
        raise OSError("fake index error")

    monkeypatch.setattr("echomemo.import_text.rebuild_text", fail)
    with pytest.raises(OSError, match="fake index error"):
        import_text(source, home, "dev", "fresh")
    assert list((home / "dev").iterdir()) == []


def test_concurrent_import_publishes_only_one_role(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for source in ("first", "second"):
        save(tmp_path / source, "only.md", f"Only {source}.".encode())
    importer = import_module("echomemo.import_text")
    publish = importer.publish_profile
    ready = Barrier(2, timeout=20)

    def concurrent_publish(staged, target):
        ready.wait()
        return publish(staged, target)

    def run(source):
        try:
            return source, import_text(tmp_path / source, home, "dev", "same-role")
        except InstallError as error:
            assert "已存在" in str(error)
            return source, None

    monkeypatch.setattr(importer, "publish_profile", concurrent_publish)
    with ThreadPoolExecutor(2) as workers:
        winners = [(source, result) for source, result in workers.map(run, ("first", "second")) if result]
    (source, result), = winners
    assert result["indexed"] == 1
    assert (Path(result["config"]).parent / "Memory/02_Notes/only.md").read_bytes() == f"Only {source}.".encode()


def test_role_wrapper_or_multiple_roles_never_flatten_topics(tmp_path):
    source = create_profile(tmp_path / "original", "dev", "first").parent
    create_profile(tmp_path / "original", "dev", "second")
    save(source / "Memory", "00_Topics/one.md", b"---\nid: T1\n---\nTopic")
    home = tmp_path / "new"
    for wrong in (source, source.parent):
        with pytest.raises(InstallError, match="Memory"):
            import_text(wrong, home, "dev", "reader")
        assert not (home / "dev/reader").exists()
    result = import_text(source / "Memory", home, "dev", "reader")
    assert result["topics"] == result["indexed"] == 1


def test_no_source_notes_does_not_publish_empty_role(tmp_path):
    source = tmp_path / "empty"
    source.mkdir()
    with pytest.raises(InstallError, match="Markdown"):
        import_text(source, tmp_path / "new", "dev", "reader")
    assert not (tmp_path / "new/dev/reader").exists()


def test_ambiguous_and_missing_body_links_are_reported_until_resolved(tmp_path):
    from echomemo.rebuild_text import rebuild_text

    source = tmp_path / "bundle"
    save(source, "notes/a.md", b"---\nid: A\ntitle: Common\n---\nFirst")
    save(source, "notes/b.md", b"---\nid: B\ntitle: Common\n---\nSecond")
    raw = (b"---\nid: C\nnote_refs: [vault/external.md]\n---\n"
           b"[[A]] [[Common]] [[D|later]] `[[ignored]]` [[vault/external]]")
    save(source, "notes/c.md", raw)
    report = import_text(source, tmp_path / "new", "dev", "reader")
    issues = [i for i in report["issues"] if i["code"] == "unresolved_wikilink"]
    assert len(issues) == 2 and all(i["rel_path"] == "notes/c.md" for i in issues)
    assert any("[[Common]] 对应多个目标" in i["detail"] for i in issues)
    assert any("[[D]] 找不到目标" in i["detail"] for i in issues)
    assert report["relations"] == 1
    config = load_config(report["config"])
    memory = config.memory.memory_dir
    save(memory, "notes/b.md", b"---\nid: B\ntitle: Distinct\n---\nSecond")
    save(memory, "notes/d.md", b"---\nid: D\n---\nLater")
    fixed = rebuild_text(config, load_modules(config))
    assert not any(i["code"] == "unresolved_wikilink" for i in fixed["issues"])
    assert fixed["relations"] == 2
    assert (memory / "notes/c.md").read_bytes() == raw


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
def test_windows_junction_is_not_traversed_without_symlink_privilege(tmp_path):
    import subprocess

    outside = tmp_path / "outside"
    source = tmp_path / "source"
    save(outside, "private.md", b"private")
    save(source, "public.md", b"public")
    link = source / "junction"
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "New-Item -ItemType Junction -Path $env:ECHO_LINK -Target $env:ECHO_OUTSIDE -ErrorAction Stop"],
                   env=dict(os.environ, ECHO_LINK=str(link), ECHO_OUTSIDE=str(outside)), check=True)
    assert link.is_junction()
    try:
        report = import_text(source, tmp_path / "new", "dev", "reader")
        assert report["copied"] == 1
        assert any(i["code"] == "linked_path" and i["rel_path"] == "junction" for i in report["issues"])
        with pytest.raises(InstallError, match="链接"):
            import_text(link, tmp_path / "new", "dev", "other")
    finally:
        link.rmdir()
    assert (outside / "private.md").read_bytes() == b"private"
