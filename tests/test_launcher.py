import json
import os
import re
import signal
import socket
import subprocess
import sys
from threading import Event, Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from echomemo import launcher, portable
from echomemo.cli import main
from echomemo.config import ServerConfig
from echomemo.daemon_control import CHALLENGE, CONTROL, PROOF, PROTOCOL, package_version, signature
from echomemo.installer import create_profile


def _port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME", str(tmp_path / "Local State"))
    root = tmp_path / "Role Home"
    setup = []

    def make(name="atlas", port=None):
        config = create_profile(root, "demo", name, server=ServerConfig("127.0.0.1", port or _port()))
        entry = launcher._Launcher(config)
        setup.append(entry)
        return config, entry

    yield make
    for entry in setup:
        entry.run("stop", [], None)


def test_first_open_and_concurrent_start_share_one_service(launch, monkeypatch, capsys):
    config, entry = launch()
    assert "new role" in entry.run("status", [], None)
    assert not (config.parent / ".data" / "index.sqlite").exists()

    command = [sys.executable, "-m", "echomemo.cli", "panel", "start", "--config", str(config)]
    processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        results = [child.communicate(timeout=55) for child in processes]
        assert all(child.returncode == 0 for child in processes), results
        # Only the process that initializes the index may emit dependency warnings.
        first, second = (stdout for stdout, _ in results)
        assert first.startswith(b"Managed service ready at ") and first == second
    finally:
        for child in processes:
            if child.poll() is None:
                child.kill()
                child.communicate()

    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url, *, new: opened.append(url) or True)
    first = entry._instance()
    entry.run("open", [], first.primary)
    assert entry._instance() == first
    assert len(opened) == 1
    fragment = parse_qs(urlsplit(opened[0]).fragment)
    assert fragment["library"] == [first.primary]
    assert len(fragment["fingerprint"][0]) == 64
    assert "Managed service at" in entry.run("status", [], first.primary)
    assert f"EchoMemo {package_version()}, protocol v{PROTOCOL}" in entry.run("status", [], first.primary)

    with httpx.Client(base_url=launcher._address(first.server), trust_env=False) as client:
        assert client.get("/panel/").status_code == 200
        origin = str(client.base_url).rstrip("/")
        panel_headers = {"Origin": origin, "X-EchoMemo-Panel": "1"}
        path = "/panel/service-log"
        assert client.post(path, json={}).status_code == 403
        assert client.post(path, json={"export": True}, headers=panel_headers | {"Origin": "http://other.test"}).status_code == 403
        preview = client.post(path, json={}, headers=panel_headers)
        assert preview.headers["cache-control"] == "no-store"
        assert preview.json() == {"managed": True, "text": entry.log.read_bytes().decode("utf-8"),
                                  "truncated": False}
        assert client.post(path, json={"export": True}, headers=panel_headers).json() == preview.json()
        challenge = "1" * 32
        stop_headers = {CHALLENGE: challenge, PROOF: signature(first.secret, "stop", challenge)}
        for browser_headers in ({"Origin": str(client.base_url).rstrip("/")}, {"Host": "novel.invalid"}):
            assert client.post(CONTROL + "/control", headers={**stop_headers, **browser_headers}).status_code == 403
        assert client.post(CONTROL + "/control", headers={**stop_headers, PROOF: "0" * 64}).status_code == 403
    assert "stopped" in entry.run("stop", [], first.primary)
    log = entry.run("logs", [], first.primary)
    assert log.count("starting (PID") == 1
    assert "EchoMemo stopped." in log
    assert first.secret not in log and first.primary not in log and "Role Home" not in entry.log.read_text()
    assert main(["doctor", "--config", str(config)]) == 0
    assert f"local client {package_version()}, protocol v{PROTOCOL}" in capsys.readouterr().out
    assert main(["doctor", "--config", str(config), "--mcp-args"]) == 0
    assert json.loads(capsys.readouterr().out)[-1] == first.primary


def test_shortcuts_reuse_a_larger_role_set_but_reject_wrong_libraries(launch, monkeypatch):
    from echomemo.indexer import Indexer
    from echomemo.config import load_config
    from echomemo.modules import load_modules

    port = _port()
    alpha, first = launch("alpha", port)
    beta, second = launch("bravo", port)
    for config in (alpha, beta):
        settings = load_config(config)
        Indexer(settings, load_modules(settings))
    first.run("start", [beta], None)
    running = first._instance()
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url, *, new: opened.append(url) or True)
    second.run("open", [], None)
    assert parse_qs(urlsplit(opened.pop()).fragment)["library"] == [launcher._Target.load(beta, [], None).primary]
    first.run("open", [], running.primary)
    assert parse_qs(urlsplit(opened.pop()).fragment)["library"] == [running.primary]
    unrelated, third = launch("other", port)
    settings = load_config(unrelated)
    Indexer(settings, load_modules(settings))
    with pytest.raises(ValueError, match="different library"):
        third.run("open", [], None)
    with pytest.raises(ValueError, match="no longer contains"):
        first.run("open", [beta], "0" * 32)
    with pytest.raises(ValueError, match="different library"):
        first.run("stop", [], "0" * 32)
    assert not opened
    first.run("open", [beta], running.primary)
    assert parse_qs(urlsplit(opened[0]).fragment)["library"] == [running.primary]
    assert first._instance() == running


def test_service_recovers_after_exit_and_restart_tracks_changed_port(launch):
    config, entry = launch()
    entry.run("start", [], None)
    before = entry._instance()
    entry.run("restart", [], before.primary)
    after = entry._instance()
    assert before.secret != after.secret and before.server == after.server

    pid = int(re.findall(r"\(PID (\d+)\)", entry.log.read_text())[-1])
    assert after.verified("a" * 32)
    os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
    # Wait for OS ownership to end before expecting the first action to start a new daemon.
    with launcher.file_lock(entry.lifetime, timeout=10):
        pass
    assert "ready" in entry.run("start", [], after.primary)
    recovered = entry._instance()
    assert recovered.secret not in {before.secret, after.secret}

    port = _port()
    config.write_text(config.read_text().replace(str(recovered.server.port), str(port)), encoding="utf-8")
    assert "panel restart" in entry.run("status", [], recovered.primary)
    with pytest.raises(ValueError, match="previous address"):
        entry.run("start", [], recovered.primary)
    entry.run("restart", [], recovered.primary)
    relocated = entry._instance()
    assert relocated.server.port == port and not recovered.verified("b" * 32)
    config.write_text("invalid TOML", encoding="utf-8")
    status = entry.run("status", [], relocated.primary)
    assert "Managed service" in status and "doctor" in status
    assert "stopped" in entry.run("stop", [], relocated.primary)


def test_occupied_port_never_receives_stop_proof_and_failed_bind_can_retry(launch, monkeypatch):
    seen = []

    class OtherService(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.headers.get(PROOF), self.headers.get(CHALLENGE)))
            response = json.dumps({"proof": "a" * 64}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), OtherService) as httpd:
        worker = Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            config, entry = launch(port=httpd.server_port)
            with pytest.raises(ValueError, match="occupied"):
                entry.run("start", [], None)
            assert not (config.parent / ".data" / "index.sqlite").exists()
            instance = launcher._Instance(ServerConfig("127.0.0.1", httpd.server_port), "f" * 64, "1" * 32)
            assert not instance.stop()
            assert seen[-1][0] == CONTROL + "/control" and seen[-1][2]
            assert all(proof is None for _, proof, _ in seen)

            # Reproduce another program claiming the port between the launcher's
            # readiness check and the child's bind.
            with monkeypatch.context() as racing:
                racing.setattr(launcher, "_post", lambda *args, **kwargs: None)
                with pytest.raises(ValueError, match="exited before it was ready"):
                    entry.run("start", [], None)
            assert "binding the local listener" in entry.log.read_text()
            assert entry._instance().secret not in entry.log.read_text()
        finally:
            httpd.shutdown()
            worker.join()
    assert "ready" in entry.run("start", [], None)


def test_control_keeps_full_response_timeout_after_quick_connect():
    class SlowControl(BaseHTTPRequestHandler):
        def do_POST(self):
            Event().wait(launcher._CONNECT_TIMEOUT + 0.05)
            body = b'{"listening":true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SlowControl) as httpd:
        worker = Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = ServerConfig("127.0.0.1", httpd.server_port)
            assert launcher._post(endpoint, "/status") == {"listening": True}
        finally:
            httpd.shutdown()
            worker.join()


def test_running_version_is_fixed_at_startup(launch, monkeypatch):
    from fastapi.testclient import TestClient
    from echomemo import daemon_control
    from echomemo.config import load_config
    from echomemo.daemon import create_daemon_app
    from echomemo.modules import load_modules

    path, _ = launch()
    config = load_config(path)
    monkeypatch.setattr(daemon_control, "package_version", lambda: "0.5.3")
    app = create_daemon_app(config, load_modules(config))
    monkeypatch.setattr(daemon_control, "package_version", lambda: "0.5.4")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        result = client.post(CONTROL + "/status").json()
        assert result["version"] == "0.5.3" and result["protocol"] == PROTOCOL


def test_unconfirmed_start_can_still_be_stopped(launch, monkeypatch):
    _, entry = launch()
    probe = launcher._post
    with monkeypatch.context() as slow:
        slow.setattr(launcher, "_WAIT", 0.25)
        slow.setattr(launcher, "_post", lambda server, path, **headers:
                     None if path == "/status" else probe(server, path, **headers))
        slow.setattr(launcher._Instance, "read", lambda self, action: None)
        with pytest.raises(ValueError, match="may still be starting or stopping"):
            entry.run("start", [], None)
    assert entry._instance() is not None
    entry.run("stop", [], None)
    assert entry._instance() is None
    assert "No managed service" in entry.run("status", [], None)


@pytest.mark.skipif(os.name != "nt", reason="Windows worker process identity")
def test_tray_generation_survives_crash_but_cannot_manage_a_replacement(launch, tmp_path, monkeypatch, capsys):
    from contextlib import ExitStack
    import tomlkit
    from echomemo.config import load_config
    from echomemo.daemon import DaemonClient
    from echomemo.modules import load_modules

    config, entry = launch()
    second_config, _ = launch("bravo")
    bundle = tmp_path / "Portable EchoMemo"
    bundle.mkdir()
    (bundle / "EchoMemo.exe").touch()
    monkeypatch.setenv("ECHOMEMO_BUNDLE_ROOT", str(bundle))
    launched, retired, opened, startup_changes = [], [], [], []
    monkeypatch.setattr(launcher.windows_tray, "launch",
                        lambda *args, startup: launched.append((args, startup)))
    monkeypatch.setattr(launcher.windows_tray, "retire", lambda *args: retired.append(args))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url, *, new: opened.append(url) or True)
    monkeypatch.setattr(portable, "_set_startup_shortcut", lambda enabled: startup_changes.append(enabled) or enabled)

    def tray(action, generation, *flags):
        capsys.readouterr()
        assert portable.main(["__tray", action, "--config", str(config), "--generation", generation, *flags]) == 0
        printed = capsys.readouterr()
        assert not printed.err
        return json.loads(printed.out)

    def crash(pid):
        os.kill(pid, signal.SIGTERM)
        with launcher.file_lock(entry.lifetime, timeout=10):
            pass

    assert portable.main(["bind", "--config", str(config)]) == 0
    assert portable.main(["panel", "start"]) == 0
    first = entry._instance()
    generation = first.tray.generation
    assert launched == [((bundle / "EchoMemo.exe", config, entry.directory.name, generation), True)]
    running = tray("status", generation)
    assert running["state"] == "running" and running["startup"]
    assert running["role_key"] == "demo/atlas" and running["role_name"] == load_config(config).persona.self_name
    assert running["pid"] == int(re.search(r"\(PID (\d+)\)", entry.log.read_text()).group(1))
    assert running["created"].isdigit() and "hosts" not in running
    assert tray("startup-on", generation)["startup_enabled"] is True
    assert tray("startup-off", generation)["startup_enabled"] is False
    assert startup_changes == [True, False]

    settings = load_config(config)
    with ExitStack() as stack:
        clients = [stack.enter_context(DaemonClient(settings, load_modules(settings))) for _ in range(3)]
        for client, version in zip(clients, ["1", "1", "2"]):
            client.open_host("Tray test host", version)
        groups = tray("status", generation, "--details")["hosts"]
        assert groups == [{"name": "Tray test host", "version": version, "role_key": "demo/atlas",
                           "role_name": settings.persona.self_name, "count": count}
                          for version, count in [("1", 2), ("2", 1)]]
        for client in clients:
            client.close_host()
    assert tray("status", generation, "--details")["hosts"] == []
    assert tray("open", generation)["url"] == opened[-1] == running["url"]
    edited = tomlkit.parse(config.read_text(encoding="utf-8"))
    edited["persona"]["self_name"] = "新的角色显示名"
    config.write_text(tomlkit.dumps(edited), encoding="utf-8")
    assert tray("open", generation)["url"] == opened[-1] != running["url"]

    assert portable.main(["rebuild", "--config", str(second_config)]) == 0
    second_id = launcher._Target.load(second_config, [], None).primary
    assert portable.main(["bind", "--config", str(second_config), "--library-id", second_id]) == 0
    assert not tray("status", generation, "--details")["startup"]
    assert "startup_enabled" not in tray("startup-on", generation)
    assert startup_changes == [True, False]
    assert tray("status", generation)["pid"] == running["pid"]

    crash(running["pid"])
    assert tray("status", generation)["state"] == "retry"
    recovered = tray("recover", generation)
    assert recovered["state"] == "running" and recovered["created"] != running["created"]
    assert entry._instance().secret != first.secret
    recovered_log = entry.log.read_text(encoding="utf-8")
    assert f"starting (PID {running['pid']})" in recovered_log
    assert f"starting (PID {recovered['pid']})" in recovered_log
    assert "Restarting after an unexpected exit." in recovered_log
    assert len(launched) == 1 and not retired

    assert portable.main(["panel", "restart", "--config", str(config), "--library-id", first.primary]) == 0
    new_generation = entry._instance().tray.generation
    assert generation != new_generation
    assert retired == [(entry.directory.name, generation)]
    assert launched[-1][0][-1] == new_generation and not launched[-1][1]
    for action in ("recover", "stop", "open", "startup-on", "startup-off"):
        assert tray(action, generation)["state"] == "gone"
    assert len(opened) == 2
    assert startup_changes == [True, False]
    replacement = tray("status", new_generation)
    assert replacement["state"] == "running"

    with monkeypatch.context() as pending:
        pending.setattr(launcher, "_STOP", 0.05)
        pending.setattr(launcher._Instance, "stop", lambda instance: True)
        failed = tray("stop", new_generation)
        assert failed["state"] == "retry" and "still stopping" in failed["error"]
    still_stopping = tray("status", new_generation)
    assert still_stopping["pid"] == replacement["pid"] and "still stopping" in still_stopping["error"]
    assert retired == [(entry.directory.name, generation)]

    crash(replacement["pid"])
    assert tray("recover", new_generation)["state"] == "gone"
    assert retired[-1] == (entry.directory.name, new_generation)
    assert entry._instance() is None


@pytest.mark.skipif(os.name != "nt", reason="Windows worker process identity")
def test_tray_recovery_keeps_primary_and_rejects_a_replaced_sibling(launch, tmp_path, monkeypatch):
    from echomemo.config import load_config
    from echomemo.indexer import Indexer
    from echomemo.modules import load_modules

    port = _port()
    config, entry = launch(port=port)
    additional, _ = launch("bravo", port)
    replacement = create_profile(tmp_path / "Replacement", "demo", "bravo",
                                 server=ServerConfig("127.0.0.1", port))
    for path in (config, additional, replacement):
        settings = load_config(path)
        Indexer(settings, load_modules(settings))
    monkeypatch.setattr(launcher.windows_tray, "launch", lambda *args, **kwargs: None)
    retired = []
    monkeypatch.setattr(launcher.windows_tray, "retire", lambda *args: retired.append(args))

    entry.run("start", [additional], None, tray_entry=tmp_path / "EchoMemo.exe")
    original = entry._instance()
    old_id = launcher._Target.load(additional, [], None).primary
    generation = original.tray.generation
    snapshot = entry.tray_action("status", generation, default_binding=(config, original.primary))
    assert snapshot["startup"]
    os.kill(snapshot["pid"], signal.SIGTERM)
    with launcher.file_lock(entry.lifetime, timeout=10):
        pass

    additional.parent.rename(tmp_path / "previous bravo")
    replacement.parent.rename(additional.parent)
    outcome = entry.tray_action("recover", generation)
    assert outcome["state"] == "running"
    assert entry._instance().primary == original.primary
    assert set(launcher._post(original.server, "/status")["bindings"]) == {original.primary}
    with pytest.raises(ValueError, match="no longer contains"):
        launcher._Target.load(additional, [], old_id)
    assert "stopped" in entry.run("stop", [], original.primary)
    assert retired == [(entry.directory.name, generation)]
    assert entry.tray_action("recover", generation)["state"] == "gone"


def test_read_only_control_payload_proves_action_content_and_challenge(launch):
    from fastapi.testclient import TestClient
    from echomemo.config import load_config
    from echomemo.daemon import create_daemon_app
    from echomemo.daemon_control import Control, WorkerProcess, read_payload
    from echomemo.modules import load_modules

    path, _ = launch()
    config = load_config(path)
    secret, challenge = "a" * 64, "b" * 32
    stopped = []
    app = create_daemon_app(config, load_modules(config),
                            control=Control(secret, lambda: stopped.append(True), WorkerProcess(1, "123")))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        headers = {CHALLENGE: challenge, PROOF: signature(secret, "open", challenge)}
        assert client.post(CONTROL + "/control", headers={**headers, "Origin": "http://127.0.0.1"}).status_code == 403
        response = client.post(CONTROL + "/control", headers=headers)
        assert response.is_success
        reply = response.json()
        decoded = read_payload(reply, secret, "open", challenge)
        assert len(decoded["bindings"]) == 1 and decoded["pid"] == 1 and decoded["created"] == "123"
        assert read_payload({**reply, "payload": reply["payload"] + "A"}, secret, "open", challenge) is None
        assert read_payload(reply, secret, "tray", challenge) is None
        assert read_payload(reply, secret, "open", "c" * 32) is None
        assert not stopped
