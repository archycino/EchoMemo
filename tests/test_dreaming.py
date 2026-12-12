from fastapi.testclient import TestClient

from echomemo import dreaming
from echomemo.config import load_config
from echomemo.daemon import create_daemon_app
from echomemo.modules import load_modules
from echomemo.service import EchoMemoService


def test_panel_guide_versions_upgrade_isolation_and_reopen(tmp_path, role_config_path, monkeypatch):
    a, b = [load_config(role_config_path(tmp_path / name)) for name in ("a", "b")]
    origin = "http://127.0.0.1:9726"
    headers = {"origin": origin, "x-echomemo-panel": "1"}

    def panel():
        return TestClient(create_daemon_app(a, load_modules(a)), base_url=origin, headers=headers)

    with panel() as client:
        role, = client.post("/panel/roles").json()
        target = {key: role[key] for key in ("library", "fingerprint")}

        def save(skill, text):
            return client.post("/panel/dream-guide/save", json=dict(target, text=text,
                expected_version=skill["version"], revision=skill["revision"]))

        initial = client.post("/panel/dream-guide", json=target).json()["skill"]
        assert initial["source"] == "default" and "只读演练" not in initial["text"]
        assert save(initial, "   ").status_code == 400
        first = save(initial, "自定义甲").json()["skill"]
        assert save(initial, "过时编辑").status_code == 409
        second = save(first, "自定义乙").json()["skill"]
        assert save(second, "自定义乙").json()["skill"] == second

    monkeypatch.setattr(dreaming, "default_text", lambda: "新版默认")
    with EchoMemoService(b, load_modules(b)) as other:
        assert other.manager.dream_digest()["skill"]["text"] == "新版默认"
    with panel() as client:
        state = client.post("/panel/dream-guide", json=target).json()
        assert state["skill"] == second and state["default"] == "新版默认"
        assert [row["text"] for row in state["history"]] == ["自定义乙", "自定义甲", initial["text"]]
        restored = save(second, state["history"][1]["text"]).json()["skill"]
        assert restored["version"] == first["version"]
        assert save(first, "旧窗口").status_code == 409
        reset = save(restored, None).json()["skill"]
        assert reset["source"] == "default" and reset["text"] == "新版默认"
    monkeypatch.setattr(dreaming, "default_text", lambda: "下一版")
    with EchoMemoService(a, load_modules(a)) as reopened:
        assert reopened.manager.dream_digest()["skill"]["text"] == "下一版"
