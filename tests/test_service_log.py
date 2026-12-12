import logging
import sqlite3

from fastapi.testclient import TestClient

from echomemo import panel, service_log
from echomemo.config import load_config
from echomemo.daemon import create_daemon_app
from echomemo.modules import load_modules


def test_log_rotates_and_preview_keeps_whole_utf8_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(service_log, "_FILE_LIMIT", 256)
    monkeypatch.setattr(service_log, "_PREVIEW_LIMIT", 85)
    path = tmp_path / "service.log"
    log = service_log.ServiceLog(path)
    try:
        assert log.read() == {"text": "", "truncated": False}
        assert not path.exists()
        for number in range(11):
            log.event(f"发生错误 {number}")
        all_logs = log.read(export=True)
        preview = log.read()
        assert not all_logs["truncated"] and preview["truncated"]
        assert all_logs["text"].endswith(preview["text"])
        assert "发生错误 0" not in all_logs["text"]
        assert "发生错误 10" in preview["text"]
        assert "\ufffd" not in preview["text"]
        assert path.stat().st_size <= 256 and path.with_suffix(".log.1").stat().st_size <= 256
    finally:
        log.close()


def test_workbench_fault_logs_only_diagnostics(tmp_path, role_config_path, monkeypatch):
    config = load_config(role_config_path(tmp_path))
    log = service_log.ServiceLog(tmp_path / "service.log")
    origin = "http://127.0.0.1:9726"
    headers = {"Origin": origin, "X-EchoMemo-Panel": "1"}

    def fail(*args):
        raise sqlite3.OperationalError("private message with C:/local/state and auth=secret")

    monkeypatch.setattr(panel, "_view", fail)
    try:
        app = create_daemon_app(config, load_modules(config), service_log=log)
        with TestClient(app, base_url=origin, headers=headers, raise_server_exceptions=False) as client:
            role, = client.post("/panel/roles").json()
            assert not log.path.exists()
            target = {key: role[key] for key in ("library", "fingerprint")}
            assert client.post("/panel/view?private_query=secret", json=target).status_code == 500
            try:
                fail()
            except sqlite3.OperationalError:
                logging.getLogger("echomemo.watcher").exception("Memory filesystem reconciliation failed")
            logging.getLogger("echomemo.watcher").warning("other private message")
            result = client.post("/panel/service-log", json={"export": True}).json()
            assert result["text"].count("Unexpected failure in view") == 1
            assert "OperationalError at echomemo.panel." in result["text"]
            assert "Memory filesystem reconciliation failed (OperationalError)" in result["text"]
            assert all(word not in result["text"] for word in ("private", "secret", "C:/", role["library"]))
            assert client.post("/panel/service-log", json={"path": "arbitrary"}).status_code == 422
    finally:
        log.close()

    with TestClient(create_daemon_app(config, load_modules(config)), base_url=origin, headers=headers) as client:
        assert client.post("/panel/service-log", json={}).json()["managed"] is False
