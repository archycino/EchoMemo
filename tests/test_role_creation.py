"""A new role records dates in its own time zone and can resolve optional notes."""

from datetime import datetime
import json

from fastapi.testclient import TestClient
import pytest

from echomemo.cli import main
from echomemo.config import load_config
from echomemo.daemon import create_daemon_app
from echomemo.installer import create_profile
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService


@pytest.mark.parametrize("zone,day", [(None, "2026-11-30"), ("Asia/Hong_Kong", "2026-12-01")])
def test_init_and_first_entry_across_local_midnight(tmp_path, capsys, zone, day):
    args = ["init", "--home", str(tmp_path), "--profile", "reader"]
    if zone:
        args.extend(["--timezone", zone])
    assert main(args) == 0
    output = capsys.readouterr().out
    assert (zone or "UTC") in output and "Role date" in output
    assert ("--timezone" in output) == (zone is None)
    config = load_config(tmp_path / "profiles/reader/config.toml")
    assert not config.persona.address and config.memory.vault_dir is None
    instant = datetime.fromisoformat("2026-11-30T16:15:00Z")
    with EchoMemoService(config, load_modules(config), now=lambda: instant) as service:
        created = service.memory_write("create", title="交班", summary="北站交班", keywords=["北站"],
                                       content="交班已经完成。", note_refs=["通知.md"])
        saved = service.memory_read(created["id"])
        assert saved["date"] == saved["updated"] == day
        assert saved["rel_path"] == f"03_Journal/{day[:7]}/{day} 交班.md"
        assert saved["note_refs"] == [{"path": "通知.md", "exists": None}]


def test_markdown_init_preserves_source_and_resolves_optional_vault(tmp_path, capsys):
    source = tmp_path / "source"
    vault = tmp_path / "外部 笔记"
    source.mkdir()
    vault.mkdir()
    raw = "---\nid: north\ndate: 2023-01-01\nnote_refs: [通知.md]\n---\n交班日期。".encode()
    (source / "交班.md").write_bytes(raw)
    (vault / "通知.md").write_bytes(b"external")
    args = ["init", "--home", str(tmp_path), "--profile", "reader", "--from-markdown", str(source),
            "--timezone", "America/New_York", "--vault-dir", str(vault), "--user-label", "旅人"]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert vault.name not in output
    report = json.loads(output)
    assert report["timezone"] == "America/New_York" and "timezone_hint" not in report
    config = load_config(report["config"])
    assert config.memory.timezone.key == report["timezone"] and config.memory.vault_dir == vault
    assert (config.memory.memory_dir / "02_Notes/交班.md").read_bytes() == (source / "交班.md").read_bytes() == raw
    with EchoMemoService(config, load_modules(config)) as service:
        assert "旅人" in service.memory_boot()
        saved = service.memory_read("north")
        assert saved["date"] == "2023-01-01"
        assert saved["note_refs"] == [{"path": "通知.md", "exists": True}]


def test_panel_role_creation_validates_before_writing_and_does_not_publish_vault_path(tmp_path, monkeypatch):
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    home = tmp_path / "home"
    source = load_config(create_profile(home, "profiles", "original"))
    original = source.path.read_bytes()
    vault = tmp_path / "private-notes"
    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(source, load_modules(source)), base_url=origin) as client:
        client.headers.update({"origin": origin, "x-echomemo-panel": "1"})
        first, = client.post("/panel/roles").json()
        assert first["timezone"] == "UTC"
        target = {key: first[key] for key in ("library", "fingerprint")}
        request = dict(target, profile="new", name="青玉", timezone="Asia/Hong_Kong", user="旅人")
        for options in ({"timezone": "Invalid/Zone"}, {"vault_dir": str(vault)},
                        {"vault_dir": "relative"}, {"vault_dir": str(source.memory.memory_dir)},
                        {"vault_dir": [str(vault)]}):
            response = client.post("/panel/roles/create", json=request | options)
            assert response.status_code in {400, 422} and vault.name not in response.text
            assert not (home / "profiles/new").exists() and not vault.exists()
        vault.mkdir()
        saved = client.post("/panel/roles/create", json=dict(request, vault_dir=str(vault)))
        assert saved.is_success and saved.json()["timezone"] == "Asia/Hong_Kong"
        assert vault.name not in saved.text and vault.name not in client.post("/panel/roles").text
        config = load_config(home / "profiles/new/config.toml")
        assert config.memory.vault_dir == vault and config.persona.address == "旅人"
        assert source.path.read_bytes() == original


def test_failed_registration_and_removal_keep_files_grants_and_membership_together(tmp_path, monkeypatch):
    from echomemo.role_registry import RoleRegistry
    from echomemo.share_store import ShareStore

    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    home = tmp_path / "home"
    config = load_config(create_profile(home, "profiles", "first"))
    registry = RoleRegistry(home)
    store = ShareStore(home)
    origin = "http://127.0.0.1:9726"
    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin) as client:
        client.headers.update({"origin": origin, "x-echomemo-panel": "1"})
        first, = client.post("/panel/roles").json()
        request = {key: first[key] for key in ("library", "fingerprint")}
        request.update(profile="second", name="第二位")
        second_path = home / "profiles/second/config.toml"
        before = registry.read()

        def fail(*args):
            raise OSError("storage unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(RoleRegistry, "_write", fail)
            assert client.post("/panel/roles/create", json=request).json()["code"] == "create_failed"
        assert not second_path.parent.exists() and registry.read() == before
        second = client.post("/panel/roles/create", json=request).raise_for_status().json()
        target = {key: second[key] for key in ("library", "fingerprint")}
        grant = dict(target, recipients=[first["library"]], library_wide=True)
        preview = client.post("/panel/sharing/batch", json=grant).raise_for_status().json()
        client.post("/panel/sharing/batch", json=dict(grant, token=preview["token"])).raise_for_status()
        permissions = store.read()
        assert permissions[1]
        delete = dict(target, name=second["name"])
        for owner, method in ((RoleRegistry, "_write"), (ShareStore, "forget_library")):
            with monkeypatch.context() as patch:
                patch.setattr(owner, method, fail)
                assert client.post("/panel/roles/delete", json=delete).json()["code"] == "delete_failed"
            assert registry.read() == before | {second["library"]: second_path}
            assert second_path.exists() and store.read() == permissions
            assert client.post("/panel/view", json=target).is_success
        assert client.post("/panel/roles/delete", json=delete).json() == {"warning": ""}
        assert registry.read() == before and not second_path.exists() and not store.read()[1]
