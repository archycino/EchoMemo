from fastapi.testclient import TestClient
import pytest

from echomemo import host_connections
from echomemo.config import load_config
from echomemo.daemon import _CALL, _HOST, create_daemon_app, daemon_fingerprint
from echomemo.daemon_control import PROTOCOL, package_version
from echomemo.modules import load_modules
from echomemo.recovery import existing_library_id


@pytest.fixture
def listener(role_config_path, tmp_path):
    config = load_config(role_config_path(tmp_path))
    modules = load_modules(config)
    app = create_daemon_app(config, modules)
    origin = "http://127.0.0.1"
    with TestClient(app, base_url=origin) as client:
        identity = existing_library_id(config.memory.memory_dir, config.role_key)
        yield config, client, {
            "X-EchoMemo-Library": identity,
            "X-EchoMemo-Configuration": daemon_fingerprint(config, modules),
            "X-EchoMemo-Version": package_version(),
        }, {"Origin": origin, "X-EchoMemo-Panel": "1"}


def test_tracks_each_host_until_close_or_expiry(listener, monkeypatch):
    config, client, binding, panel = listener
    current = 10.0
    monkeypatch.setattr(host_connections, "monotonic", lambda: current)

    def open_host(name, version):
        response = client.post(_HOST, headers=binding, json={"action": "open", "name": name, "version": version})
        response.raise_for_status()
        assert response.json()["protocol"] == PROTOCOL
        return {**binding, "X-EchoMemo-Host": response.json()["id"]}

    def hosts():
        return client.post("/panel/connections", headers=panel).raise_for_status().json()["hosts"]

    assert hosts() == []
    first = open_host("客户端", "1.2")
    second = open_host("客户端", "1.2")
    unknown = open_host("", "")
    visible = hosts()
    assert [item["name"] for item in visible] == ["客户端", "客户端", "未知宿主"]
    assert [item["version"] for item in visible] == ["1.2", "1.2", ""]
    assert {item["role"] for item in visible} == {config.role_key}
    assert len({item["id"] for item in visible}) == 3
    assert {item["id"] for item in visible}.isdisjoint(
        {host["X-EchoMemo-Host"] for host in (first, second, unknown)}
    )

    current += host_connections.LEASE_SECONDS - 1
    client.post(_HOST, headers=second, json={"action": "renew"}).raise_for_status()
    client.post(_HOST, headers=unknown, json={"action": "close"}).raise_for_status()
    assert hosts() == visible[:2]
    current += 2
    assert hosts() == [visible[1]]
    operation = {"tool": "memory_boot", "arguments": {}}
    assert client.post(_CALL, headers=first, json=operation).json() == {"code": "daemon_unavailable"}
    client.post(_CALL, headers=second, json=operation).raise_for_status()
    client.post(_HOST, headers=second, json={"action": "close"}).raise_for_status()
    assert hosts() == []
    client.get("/health").raise_for_status()


def test_host_and_panel_require_matching_bindings_and_local_request(listener):
    _, client, binding, panel = listener
    result = client.post(_HOST, headers=binding, json={"action": "check"}).raise_for_status().json()
    assert result == {"ok": True, "protocol": PROTOCOL, "version": binding["X-EchoMemo-Version"],
                      "library_id": binding["X-EchoMemo-Library"],
                      "fingerprint": binding["X-EchoMemo-Configuration"]}
    for field in binding:
        response = client.post(_HOST, headers={**binding, field: "mismatch"}, json={"action": "open"})
        assert response.status_code == 409 and response.json() == {"code": "daemon_mismatch"}
    assert client.post(_HOST, headers={**binding, "Origin": panel["Origin"]}, json={"action": "open"}).status_code == 403
    assert client.post(_HOST, headers={**binding, "Host": "example.invalid"}, json={"action": "open"}).status_code == 403
    assert client.post("/panel/connections").status_code == 403
    assert client.post("/panel/connections", headers=panel | {"Origin": "https://example.invalid"}).status_code == 403
    assert client.post("/panel/connections", headers=panel).json() == {"hosts": []}
