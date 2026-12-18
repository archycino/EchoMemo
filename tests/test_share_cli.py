import json

import pytest

from echomemo.cli import main


@pytest.fixture
def sharing_cli(tmp_path, monkeypatch, capsys):
    home = tmp_path / "EchoMemo" / "Data"
    state = tmp_path / "account-state"
    monkeypatch.setenv("LOCALAPPDATA", str(state))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    for role in ("alpha", "beta"):
        assert main(["init", "--home", str(home), "--env", "profiles", "--profile", role]) == 0
    source = home / "profiles" / "alpha"
    topic = source / "Memory" / "00_Topics" / "交接.md"
    topic.write_text("---\nid: shift\n---\n# 交接\n\n虚构的薄荷暗号。\n", encoding="utf-8")
    child = source / "Memory" / "02_Notes" / "明细.md"
    child.parent.mkdir(exist_ok=True)
    child.write_text("---\nid: detail\ntopics: [shift]\n---\n# 明细\n\n旧宿舍值班时间。\n", encoding="utf-8")
    (child.parent / "旁支.md").write_text("---\nid: other\n---\n# 旁支\n\n未关联的记忆。\n", encoding="utf-8")
    for role in ("alpha", "beta"):
        assert main(["rebuild", "--home", str(home), "--env", "profiles", "--profile", role]) == 0
    capsys.readouterr()

    def run(*args, status=0):
        actual = main(["share", "--home", str(home), *args])
        result = capsys.readouterr()
        assert actual == status, result
        if status:
            assert not result.out
            return json.loads(result.err)
        assert not result.err
        return json.loads(result.out)

    return run, topic, child


def test_share_cli_previews_confirms_and_revokes_overlapping_grants(sharing_cli, tmp_path):
    run, topic, child = sharing_cli
    pair = ("--owner", "alpha", "--recipient", "beta")
    topic_scope = ("--scope", "topic", "--node-id", "shift")
    detail_scope = ("--scope", "detail", "--node-id", "detail")
    assert run("list")["grants"] == []

    preview = run("preview", *pair, *topic_scope)
    nodes = {node["id"]: node for node in preview["nodes"]}
    assert {key: node["markdown"] for key, node in nodes.items()} == {
        "shift": topic.read_bytes().decode("utf-8"),
        "detail": child.read_bytes().decode("utf-8"),
    }
    assert nodes["detail"]["prior_grant_ids"] == []
    grant_args = ("grant", *pair, *topic_scope, "--expected", preview["version"],
                  f"--preview-token={preview['preview_token']}")
    assert run(*grant_args, status=1)["code"] == "confirmation_required"
    assert run("list")["grants"] == []
    topic_grant = run(*grant_args, "--yes")
    assert run(*grant_args, "--yes", status=1)["ok"] is False

    preview = run("preview", *pair, *detail_scope)
    assert preview["nodes"][0]["prior_grant_ids"] == [topic_grant["grant_id"]]
    detail_grant = run("grant", *pair, *detail_scope, "--expected", preview["version"],
                       f"--preview-token={preview['preview_token']}", "--yes")
    effective = run("effective", *pair)
    by_id = {node["id"]: set(node["grant_ids"]) for node in effective["nodes"]}
    assert by_id == {
        "shift": {topic_grant["grant_id"]},
        "detail": {topic_grant["grant_id"], detail_grant["grant_id"]},
    }
    impact = {item["id"]: item for item in effective["grants"]}[topic_grant["grant_id"]]
    assert impact["loses_if_revoked"] == ["shift"]
    assert impact["retained_if_revoked"] == ["detail"]

    grant_id = topic_grant["grant_id"]
    assert run("revoke", "--grant-id", grant_id, "--expected", topic_grant["version"], status=1)["ok"] is False
    run("revoke", "--grant-id", grant_id, "--expected", effective["version"])
    effective = run("effective", *pair)
    assert [node["id"] for node in effective["nodes"]] == ["detail"]
    assert effective["nodes"][0]["grant_ids"] == [detail_grant["grant_id"]]

    output = tmp_path / "共享授权.json"
    assert run("export", "--output", str(output))["path"] == str(output)
    audit = json.loads(output.read_bytes())
    assert detail_grant["grant_id"] in json.dumps(audit)
    assert "旧宿舍值班时间" not in json.dumps(audit, ensure_ascii=False)
    assert run("reset", "--expected", effective["version"], status=1)["code"] == "confirmation_required"
    run("reset", "--expected", effective["version"], "--yes")
    assert run("list")["grants"] == []
    assert run("effective", *pair)["nodes"] == []


def test_share_cli_requires_preview_of_current_source_text(sharing_cli):
    run, _, child = sharing_cli
    request = ("--owner", "alpha", "--recipient", "beta", "--scope", "detail", "--node-id", "detail")
    preview = run("preview", *request)
    with child.open("ab") as file:
        file.write("新增内容。\n".encode("utf-8"))
    error = run("grant", *request, "--expected", preview["version"],
                f"--preview-token={preview['preview_token']}", "--yes", status=1)
    assert error["ok"] is False
    assert run("list")["grants"] == []
    updated = run("preview", *request)
    assert "新增内容" in updated["nodes"][0]["markdown"]
    assert updated["preview_token"] != preview["preview_token"]
