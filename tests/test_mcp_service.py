from contextlib import AsyncExitStack, ExitStack, closing, contextmanager
from dataclasses import replace
from datetime import datetime
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from time import monotonic, sleep

import anyio
import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from echomemo.config import load_config
from echomemo.daemon import DaemonClient, DaemonUnavailable, daemon_fingerprint
from echomemo.mcp_server import MCPDispatcher
from echomemo.modules import ModuleRegistry
from echomemo.service import EchoMemoService
from echomemo.writer import WriteError


PROJECT = Path(__file__).resolve().parents[1]
MODULES = PROJECT / "modules.toml"


def _cli_args(command, config, *options):
    return ["-X", "utf8", "-m", "echomemo.cli", command, "--config", str(config.path), *options]


def _stdio_parameters(config, *options, env=None):
    environment = {key: os.environ[key] for key in ("HOME", "LOCALAPPDATA") if key in os.environ}
    environment.update(env or {})
    return StdioServerParameters(command=sys.executable, args=_cli_args("mcp", config, *options), env=environment)


def _free_ports(count):
    with ExitStack() as stack:
        listeners = [stack.enter_context(socket.socket()) for _ in range(count)]
        for listener in listeners:
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in listeners]


def _profile(root, *, environment, name, port, vault=False, self_name="星岚", user_label="搭档"):
    (root / "Memory").mkdir(parents=True)
    contents = f'''[profile]
environment = "{environment}"
name = "{name}"

[persona]
self_name = "{self_name}"
user_label = "{user_label}"

[server]
port = {port}
'''
    if vault:
        notes = root / "Vault"
        notes.mkdir()
        (notes / "测试资料.md").write_text("external note", encoding="utf-8")
        contents += '\n[memory]\nvault_dir = "Vault"\n'
    path = root / "config.toml"
    path.write_text(contents, encoding="utf-8")
    return load_config(path)


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    state_key = "LOCALAPPDATA" if os.name == "nt" else "HOME"
    monkeypatch.setenv(state_key, str(tmp_path / "user-state"))


@pytest.fixture
def isolated_config(tmp_path, isolated_state):
    config = _profile(tmp_path / "dev" / "star", environment="dev", name="star", port=_free_ports(1)[0], vault=True)
    return config, ModuleRegistry.load(MODULES)


def test_handover_correction_and_later_change_survive_reopen(isolated_config):
    def at(day):
        return EchoMemoService(*isolated_config, now=lambda: datetime.fromisoformat(day + "T12:00:00+08:00"))

    with at("2023-04-26") as service:
        old = service.memory_write("create", title="交班", date="2022-06-17", keywords=["交班"],
                                   summary="原因在前", content="原因在前。保留票根。")
        corrected = service.memory_write(
            "patch", node_id=old["id"], expected_hash=old["content_hash"], old_text="原因在前。",
            new_text="领班核实，原话是先写做法，第二行写原因。", summary="做法在前，原因在第二行")
        updated = service.memory_write(
            "create", title="交班顺序", keywords=["交班"], summary="五月起先标馆名，其余照旧",
            content="五月起先标馆名，其余照旧。", updates=[old["id"]])

    with at("2023-05-02") as service:
        def on(day):
            result = service.memory_recall(queries=["交班"], date_from=day, date_to=day, record_usage=False)
            return {hit["id"] for hit in result["hits"]}

        assert on("2022-06-17") == {old["id"]}
        assert on("2023-04-26") == {updated["id"]}
        assert not on("2023-05-02")
        original = service.memory_read(old["id"], record_usage=False)
        assert original["content_hash"] == corrected["content_hash"]
        assert original["updated"] == "2023-04-26"
        assert "第二行写原因。保留票根。" in original["body"]
        assert "五月起" in service.memory_read(updated["id"], record_usage=False)["body"]


@contextmanager
def online_daemon(config, log_path, *options):
    url = f"http://127.0.0.1:{config.server.port}/health"
    args = [sys.executable, *_cli_args("serve", config, *options)]
    with log_path.open("w", encoding="utf-8") as log, httpx.Client(timeout=0.5, trust_env=False) as client:
        process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = monotonic() + 25
            while monotonic() < deadline and process.poll() is None:
                try:
                    if client.get(url).json() == {"status": "ok"}:
                        break
                except (ValueError, httpx.HTTPError):
                    pass
                sleep(0.05)
            else:
                pytest.fail(log_path.read_text(encoding="utf-8", errors="replace"))
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(5)


def test_real_mcp_stdio_all_tools_and_explicit_offline_after_daemon_stops(isolated_config, tmp_path):
    from echomemo.daemon_control import package_version

    config, modules = isolated_config
    log_path = tmp_path / "daemon.log"
    stdio = _stdio_parameters(config)

    async def scenario(process):
        async with stdio_client(stdio) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=45) as session:
                initialized = await session.initialize()
                assert initialized.server_info.version == package_version()
                assert "dev/star" in initialized.instructions
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                assert set(tools) == {"memory_boot", "memory_browse", "memory_recall", "memory_read", "memory_write", "memory_manage"}
                assert "第一人称指来源作者" in initialized.instructions
                assert "node_id 与 content_hash" in initialized.instructions
                assert "概括必要结论" in initialized.instructions
                for redundant in ("先查后断", "主动记录", "dream_digest", "上下文压缩", "说法冲突"):
                    assert redundant not in initialized.instructions
                assert all(term in tools["memory_boot"].description for term in (
                    "新会话首次回复前", "上下文压缩后调用一次", "未压缩前不重复", "常驻细则", "唤醒关键词",
                ))
                assert "未标 status 即为 active" in tools["memory_browse"].description
                query_schema = tools["memory_recall"].input_schema["properties"]["queries"]
                assert "每篇按最佳匹配计分" in query_schema["description"]
                assert {"scope", "owner"} <= tools["memory_recall"].input_schema["properties"].keys()
                assert {"owner"} <= tools["memory_read"].input_schema["properties"].keys()
                recall_guide = tools["memory_recall"].description
                assert '{"queries":[' in recall_guide and '{"node_id":' in tools["memory_read"].description
                assert 'method="vector"' in recall_guide and "启用" not in recall_guide
                assert all(term in recall_guide for term in (
                    'match_mode="broad"', "只记得大意", "日期", "topic=true", "说法冲突时说明分歧，不擅自选边",
                    "partial_update=有后续更新", "branching=多分支", "cycle=成环",
                    "supplements", "links.via", "latest_update", "updated_by",
                ))
                assert all(term in tools["memory_read"].description for term in ("node_id", "owner", "supplements"))
                assert "expected_hash" in tools["memory_write"].description
                assert "layer" not in tools["memory_write"].input_schema["properties"]
                assert {"folder", "pinned"} <= tools["memory_write"].input_schema["properties"].keys()
                write_schema = tools["memory_write"].input_schema
                assert "module_type" not in write_schema["required"]
                topic_type_guide = write_schema["properties"]["module_type"]["description"]
                assert all(phrase in topic_type_guide for phrase in (
                    "近因权重", "明确贴合", "general", "正文模板可选",
                ))
                assert all(
                    tools[tool_name].input_schema["properties"][field].get("description")
                    for tool_name, field in (
                        ("memory_recall", "intent"),
                        ("memory_read", "section"),
                        ("memory_write", "pinned"),
                        ("memory_write", "allow_shrink"),
                        ("memory_manage", "source_topic"),
                    )
                )
                guide = "当前生效中（不以最近是否常聊为准"
                assert guide not in initialized.instructions
                assert guide in tools["memory_write"].input_schema["properties"]["status"]["description"]
                for name in ("memory_write", "memory_manage"):
                    assert "archived_still_pinned" in tools[name].description
                    assert "留在唤醒简报中" in tools[name].description
                    assert "pinned=false" in tools[name].description

                async def call(tool, arguments=None, *, error=None, client=None):
                    result = await (client or session).call_tool(tool, arguments or {})
                    assert result.is_error is (error is not None), result
                    if error:
                        assert result.structured_content["code"] == error
                    if tool == "memory_boot" and not error:
                        assert result.structured_content is None and len(result.content) == 1
                        return result.content[0].text
                    return result.structured_content

                legacy = await call("memory_write", {"mode": "create", "layer": "L_topic", "title": "Legacy",
                    "summary": "Legacy", "keywords": ["legacy"], "content": "Legacy topic"}, error="invalid_arguments")
                assert "00_Topics" in legacy["message"]
                topic = await call("memory_write", {'summary': "记录摘要", 'keywords': ["记录词"],
                    "mode": "create", "folder": "00_Topics", "pinned": "core", "title": "我的测试抽屉",
                    "content": "全文常驻。", "request_id": "topic-once",
                })
                saved_topic = await call("memory_read", {"node_id": topic["id"]})
                assert saved_topic["module_type"] == "general"
                assert saved_topic["body"].rstrip("\n") == "全文常驻。"
                request = {'summary': "记录摘要",
                    "mode": "create", "folder": "04_Games", "title": "星岚轨迹",
                    "content": "## 现场\n这里有已记住的轨迹。\n\n## 现场\n同名标题。",
                    "keywords": ["星岚轨迹"], "topics": [topic["id"]], "note_refs": ["测试资料.md"],
                    "request_id": "child-once",
                }
                child = await call("memory_write", request)
                assert child == await call("memory_write", request)
                moved = await call("memory_manage", dict(action="trash", node_id=child["id"],
                    expected_hash=child["content_hash"], reason="检查回收与恢复"))
                entry = (await call("memory_manage", dict(action="trash_list")))["entries"][0]
                assert entry["entry_id"] == moved["entry_id"]
                original = await call("memory_manage", dict(action="trash_read", entry_id=entry["entry_id"]))
                assert "这里有已记住的轨迹" in original["markdown"]
                await call("memory_manage", dict(action="trash_restore", entry_id=entry["entry_id"],
                    expected_hash=entry["content_hash"]))
                directory = await session.call_tool("memory_browse", {"topics_only": False})
                assert tools["memory_browse"].annotations.read_only_hint
                assert not directory.is_error and directory.structured_content is None
                assert child["id"] in directory.content[0].text and "node_id" in directory.content[0].text
                assert "importance" not in json.loads(directory.content[0].text)["catalog"][0]
                metadata = await session.call_tool("memory_browse", {"include_meta": True})
                card, = json.loads(metadata.content[0].text)["catalog"]
                assert card["node_id"] == topic["id"] and card["pinned"] == "core"
                assert card["folder"] == "00_Topics" and card["module_type"] == "general"
                assert child["folder"] == "04_Games" and child["layer"] == "L_detail"
                next_version = await call("memory_write", {'summary': "记录摘要", 'keywords': ["记录词"],
                    "mode": "create", "folder": "02_Notes", "title": "事后修订", "content": "另养一条演进线索。",
                    "updates": [child["id"]], "extends": [child["id"]], "derives": [child["id"]],
                    "caused_by": [topic["id"]],
                })
                body = await call("memory_read", {"node_id": child["id"], "section_idx": 0})
                assert body["body"] == "## 现场\n这里有已记住的轨迹。\n\n"
                assert body["content_hash"] == child["content_hash"]
                assert body["note_refs"] == [{"path": "测试资料.md", "exists": True}]
                assert body["topics"] == [dict(id=topic["id"], title="我的测试抽屉", status="active")]
                assert body["partial"] and body["expected_hash"] == child["content_hash"]
                assert all(body[edge][0]["id"] == next_version["id"] for edge in
                           ("updated_by", "extended_by", "derived_from", "superseded_by"))
                cause = await call("memory_read", {"node_id": topic["id"]})
                assert cause["causes"][0]["id"] == next_version["id"]
                async_errors = (
                    ({"node_id": child["id"], "section": "现场"}, "ambiguous_section"),
                    ({"node_id": child["id"], "section": "现场", "section_idx": 0}, "invalid_section_selector"),
                    ({"node_id": "absent"}, "not_found"),
                )
                for arguments, code in async_errors:
                    await call("memory_read", arguments, error=code)
                await call("memory_recall", {"queries": [], "top_k": True}, error="invalid_arguments")
                unavailable = await call("memory_recall", {"queries": ["轨迹"], "method": "vector"},
                                         error="vector_unavailable")
                assert unavailable["message"] == "本角色未启用向量。"
                await call("memory_read", {"node_id": child["id"], "owner": " "}, error="invalid_arguments")
                await call("memory_recall", {"queries": [], "scope": "shared", "offset": 1}, error="invalid_arguments")
                await call("memory_write", {'summary': "记录摘要", 'keywords': ["记录词"], 'content': "记录正文", "mode": "create", "owner": "alpha"}, error="invalid_arguments")
                await call("memory_manage", {"action": "dream_digest", "version": "v"}, error="invalid_arguments")
                await call("memory_write", {"mode": "append", "node_id": child["id"], "content": "拒绝"},
                           error="expected_hash_required")
                await call("memory_write", {'summary': "记录摘要", 'keywords': ["记录词"], 'content': "记录正文", "mode": "create", "folder": "00_Topics", "title": "不能嵌套",
                                            "topics": [topic["id"]]}, error="topic_nesting_forbidden")
                managed = await call("memory_manage", {"action": "list_modules"})
                assert len(managed["modules"]) == 8 and "04_Games" in managed["folders"]
                updated_topic = await call("memory_manage", {"action": "topic_group", "topic_ids": [topic["id"]],
                                           "change": {"round_id": "round-one", "item_id": "group", "reason": "归到同组"},
                                           "group": "验收分组", "expected_hashes": {topic["id"]: topic["content_hash"]}})
                assert updated_topic["ok"]
                digest = await call("memory_manage", {"action": "dream_digest"})
                assert "recent_rounds" not in digest
                recent = await call("memory_manage", {"action": "dream_digest", "recent_rounds": 1})
                assert recent["recent_rounds"][0]["items"][0]["node_ids"] == [topic["id"]]
                assert child["id"] in {n["id"] for n in digest["pending"]}
                from echomemo import dreaming
                guide = digest["skill"]
                assert guide["text"] == dreaming.default_text() and guide["source"] == "default"
                origin = f"http://127.0.0.1:{config.server.port}"
                headers = {"origin": origin, "x-echomemo-panel": "1"}
                async with httpx.AsyncClient(base_url=origin, headers=headers, trust_env=False) as panel:
                    role, = (await panel.post("/panel/roles")).json()
                    target = {k: role[k] for k in ("library", "fingerprint")}
                    state = (await panel.post("/panel/dream-guide", json=target)).json()
                    assert state["skill"] == guide
                    edit = dict(target, revision=guide["revision"], expected_version=guide["version"],
                                text=guide["text"] + "\n专用整理提示")
                    saved = (await panel.post("/panel/dream-guide/save", json=edit)).json()["skill"]
                assert (await call("memory_manage", {"action": "dream_digest"}))["skill"] == saved
                assert saved["text"] == edit["text"]
                finished = await call("memory_manage", {"action": "dream_finish", "guide_version": guide["version"],
                                                        "processed": {child["id"]:child["content_hash"]}})
                assert finished["processed"] == 1
                assert finished["days_ago"] == 0
                topic_read = await call("memory_read", {"node_id": topic["id"]})
                assert topic_read["children"][0]["id"] == child["id"]
                assert topic_read["group"] == "验收分组"

                async def race(last_hash, client=session):
                    appended = []

                    async def append(content):
                        appended.append(await client.call_tool("memory_write", {
                            "mode": "append", "node_id": child["id"], "expected_hash": last_hash,
                            "content": content,
                        }))

                    async with anyio.create_task_group() as group:
                        group.start_soon(append, "并发一")
                        group.start_soon(append, "并发二")
                    successes = [row.structured_content for row in appended if not row.is_error]
                    failures = [row.structured_content for row in appended if row.is_error]
                    assert len(successes) == len(failures) == 1 and failures[0]["code"] == "conflict"
                    assert failures[0]["current_hash"] == successes[0]["content_hash"]
                    return successes[0]["content_hash"]

                online_hash = await race(child["content_hash"])
                boot = await call("memory_boot")
                assert boot.startswith("EchoMemo · dev/star\n<inner_memory>")
                assert "全文常驻。" in boot and child["id"] in boot
                query = {"queries": ["星岚轨迹"], "folder": "04_Games"}
                online = await call("memory_recall", query)
                assert "match_mode" not in online and "supplements" not in online
                assert online["hits"][0]["node_id"] == child["id"]
                assert online["hits"][0]["date"] == body["date"]
                assert {"id", "score", "topic"}.isdisjoint(online["hits"][0])
                assert online["hits"][0]["topic_ids"] == [topic["id"]]
                assert online["topic_overviews"] == [dict(id=topic["id"], title="我的测试抽屉", summary="记录摘要")]
                assert online["hits"][0]["status"] == "active"
                assert body["related"][0]["relation"] == "updated_by"
                trail = await call("memory_recall", {"queries": ["轨迹"]})
                assert trail["hits"][0]["related"][0]["id"] == next_version["id"]
                assert trail["hits"][0]["version_warnings"] == ["partial_update"]
                supplement, = trail["supplements"]
                assert supplement["id"] == next_version["id"] and supplement["summary"] == "记录摘要"
                assert supplement["date"] == body["superseded_by"][0]["date"]
                assert "supplements" not in body

                # The stdio session may remain open, but it cannot use the disk directly.
                process.terminate()
                await anyio.to_thread.run_sync(process.wait, 8)
                path = config.memory.memory_dir / child["rel_path"]
                unchanged = path.read_bytes()
                await call("memory_recall", query, error="daemon_unavailable")
                await call("memory_write", {"mode": "append", "node_id": child["id"], "expected_hash": online_hash,
                                            "content": "后台已停止"}, error="daemon_unavailable")
                assert path.read_bytes() == unchanged
                import sqlite3
                with closing(sqlite3.connect(config.data_dir / "index.sqlite")) as db:
                    assert db.execute("SELECT guide_version FROM dream_finishes").fetchone()[0] == guide["version"]

                async with stdio_client(_stdio_parameters(config, "--offline")) as streams, ClientSession(*streams) as offline:
                    await offline.initialize()
                    assert await call("memory_recall", query, client=offline) == online
                    assert await call("memory_boot", client=offline) == boot.split("\n", 1)[1]
                    assert await call("memory_read", {"node_id": topic["id"]}, client=offline) == topic_read
                    assert await call("memory_manage", {"action": "list_modules"}, client=offline) == managed
                    assert (await call("memory_manage", {"action": "dream_digest"}, client=offline))["skill"] == saved
                    assert "专用整理提示" not in boot
                    # Git must not compete with the live stdio reader for its input.
                    subprocess.run(["git", "init", "-q", str(config.memory.memory_dir)], check=True)
                    audit = await call("memory_manage", {"action": "audit"}, client=offline)
                    assert audit["git"]["available"] and audit["git"]["entries"]
                    offline_hash = await race(online_hash, offline)

                    path.write_bytes(path.read_bytes().replace("同名标题".encode(), "外部保存".encode()))
                    with anyio.fail_after(8):
                        while True:
                            latest = await call("memory_read", {"node_id": child["id"]}, client=offline)
                            if "外部保存" in latest["body"]:
                                break
                            await anyio.sleep(0.1)
                    assert latest["content_hash"] != offline_hash
                    archived = await call("memory_write", {"mode": "update", "node_id": topic["id"],
                                          "expected_hash": topic_read["content_hash"], "status": "archived"},
                                          client=offline)
                    assert archived["pinned"] == "core" and "archived_still_pinned" in archived["warnings"]

    with online_daemon(config, log_path) as process:
        # Even a single-role daemon must reject an unaddressed request.
        with httpx.Client(trust_env=False) as raw:
            response = raw.post(f"http://127.0.0.1:{config.server.port}/_echomemo/v10/call",
                                headers={"X-EchoMemo-Configuration": daemon_fingerprint(config, modules)},
                                json={"tool": "memory_boot", "arguments": {}})
            assert response.status_code == 409 and response.json()["code"] == "daemon_mismatch"
        mismatched = replace(config, persona=replace(config.persona, self_name="另一配置"))
        with DaemonClient(mismatched, modules) as client, pytest.raises(WriteError) as error:
            client.call("memory_boot", {})
        assert error.value.code == "daemon_mismatch"
        anyio.run(scenario, process)
    logs = log_path.read_text(encoding="utf-8", errors="replace")
    assert 'POST /_echomemo/v10/call HTTP/1.1" 200' in logs
    assert 'POST /_echomemo/v10/call HTTP/1.1" 400' in logs
    assert 'POST /_echomemo/v10/call HTTP/1.1" 409' in logs
    with EchoMemoService(config, modules) as service, closing(service.indexer.connect()) as connection:
        assert {kind for kind, in connection.execute("SELECT DISTINCT event_kind FROM usage_events")} == {
            "read_open", "recall_impression"}


def test_mcp_reads_and_repairs_legacy_metadata_with_multiple_warnings(isolated_config):
    config, _ = isolated_config
    path = config.memory.memory_dir / "02_Notes/Legacy.md"
    path.parent.mkdir()
    body = b"## Note\r\nOriginal body\r\n"
    path.write_bytes(b"---\r\nid: legacy\r\nlayer: L_topic\r\nimportance: 6\r\n"
                     b"date: 2026-02-30\r\ncustom: preserved\r\n---\r\n" + body)

    async def scenario():
        async with stdio_client(_stdio_parameters(config, "--offline")) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()

                async def call(tool, arguments, *, error=None):
                    result = await session.call_tool(tool, arguments)
                    assert result.is_error is (error is not None), result
                    if error:
                        assert result.structured_content["code"] == error
                    return result.structured_content

                legacy = await call("memory_read", {"node_id": "legacy", "section_idx": 0})
                assert legacy["body"] == body.decode() and legacy["importance"] == 5 and legacy["date"] == ""
                assert legacy["warnings"] == ["layer_folder_mismatch", "markdown_warning"]
                assert legacy["warning_details"] == [
                    {"code": "layer_folder_mismatch", "detail": "layer_folder_mismatch"},
                    {"code": "markdown_warning", "detail": "invalid_date"},
                    {"code": "markdown_warning", "detail": "invalid_importance"},
                ]
                update = {"mode": "update", "node_id": "legacy", "expected_hash": legacy["content_hash"]}
                await call("memory_write", {**update, "importance": 0}, error="invalid_metadata")
                await call("memory_write", {**update, "date": "2026-12-04..2026-12-01"}, error="invalid_metadata")
                await call("memory_write", {**update, "importance": True}, error="invalid_arguments")

                edited = await call("memory_write", {**update, "summary": "Reviewed", "keywords": ["legacy"]})
                still_legacy = await call("memory_read", {"node_id": "legacy"})
                assert [item["detail"] for item in still_legacy["warning_details"]] == ["invalid_date", "invalid_importance"]
                await call("memory_write", {**update, "expected_hash": edited["content_hash"], "importance": 5,
                                            "date": "2024-02-29"})
                repaired = await call("memory_read", {"node_id": "legacy"})
                assert not repaired["warnings"] and not repaired["warning_details"]
                assert repaired["importance"] == 5 and repaired["date"] == "2024-02-29"

    anyio.run(scenario)
    saved = path.read_bytes()
    assert saved.endswith(body) and b"custom: preserved\r\n" in saved


def test_mcp_checks_explicit_module_overrides_against_daemon(isolated_config, tmp_path):
    config, _ = isolated_config
    path = tmp_path / "custom-modules.toml"
    label = "显式配置的主题类型"
    path.write_text(MODULES.read_text(encoding="utf-8").replace('label = "通用主题"', f'label = "{label}"'),
                    encoding="utf-8")
    options = ("--modules", str(path))

    async def scenario():
        async with stdio_client(_stdio_parameters(config, *options)) as streams, ClientSession(*streams) as session:
            await session.initialize()
            result = await session.call_tool("memory_manage", {"action": "list_modules"})
            assert not result.is_error and label in {entry["label"] for entry in result.structured_content["modules"]}

    with online_daemon(config, tmp_path / "modules.log", *options):
        anyio.run(scenario)
        rejected = subprocess.run([sys.executable, *_cli_args("mcp", config)], capture_output=True, timeout=45)
        assert rejected.returncode == 1 and not rejected.stdout and "配置" in rejected.stderr.decode("utf-8")


def test_lost_response_requires_explicit_retry_with_the_original_key(isolated_config):
    config, modules = isolated_config
    received = []

    def lose_response(request):
        call = json.loads(request.content)
        received.append(remote.invoke(call["tool"], call["arguments"]))
        raise httpx.ReadTimeout("response deliberately lost", request=request)

    with EchoMemoService(config, modules) as remote, DaemonClient(
        config, modules, transport=httpx.MockTransport(lose_response)
    ) as client:
        known = remote.memory_write("create", summary="记录摘要", keywords=["记录词"], title="目标", content="原文")
        with pytest.raises(WriteError) as unknown:
            client.call("memory_write", {"mode": "append", "node_id": known["id"],
                        "expected_hash": known["content_hash"], "content": "一份追加"})
        assert unknown.value.code == "delivery_unknown" and unknown.value.details["id"] == known["id"]
        assert remote.memory_read(known["id"])["body"].count("一份追加") == 1
        create = dict(summary="记录摘要", keywords=["记录词"], content="记录正文", mode="create",
                      folder="04_Games", title="稳定创建", request_id="safe-retry")
        with pytest.raises(WriteError) as keyed:
            client.call("memory_write", create)
        assert keyed.value.code == "delivery_unknown" and keyed.value.details["request_id"] == create["request_id"]
        assert remote.invoke("memory_write", create) == received[-1]
        with pytest.raises(WriteError) as unkeyed:
            client.call("memory_write", dict(create, title="未给请求键", request_id=None))
        assert unkeyed.value.code == "delivery_unknown" and "request_id" not in unkeyed.value.details
        assert len(received) == 3
        with closing(remote.indexer.connect()) as connection:
            assert connection.execute("SELECT count(*) FROM write_receipts").fetchone() == (1,)
            assert connection.execute("SELECT count(*) FROM mutation_log").fetchone() == (4,)


def test_lost_trash_responses_and_explicit_retry(isolated_config):
    config, modules = isolated_config
    received = []

    def lose(request):
        call = json.loads(request.content)
        received.append(remote.invoke(call["tool"], call["arguments"]))
        raise httpx.ReadTimeout("lost", request=request)

    with EchoMemoService(config, modules) as remote, DaemonClient(
        config, modules, transport=httpx.MockTransport(lose)
    ) as client:
        note = remote.memory_write("create", title="Sample", summary="Sample", keywords=["sample"], content="Original")
        move = dict(action="trash", node_id=note["id"], expected_hash=note["content_hash"], reason="test", request_id="move")
        with pytest.raises(WriteError) as lost:
            client.call("memory_manage", move)
        assert lost.value.code == "delivery_unknown" and lost.value.details["request_id"] == "move"
        moved = remote.invoke("memory_manage", move)
        assert moved == received[-1]
        for args in [dict(action="trash_list"), dict(action="trash_read", entry_id=moved["entry_id"])]:
            with pytest.raises(DaemonUnavailable):
                client.call("memory_manage", args)
            assert remote.invoke("memory_manage", args) == received[-1]
        restore = dict(action="trash_restore", entry_id=moved["entry_id"], expected_hash=note["content_hash"],
                       request_id="restore")
        with pytest.raises(WriteError) as lost:
            client.call("memory_manage", restore)
        assert lost.value.code == "delivery_unknown" and lost.value.details["request_id"] == "restore"
        assert remote.invoke("memory_manage", restore) == received[-1]
        assert len(received) == 4


def test_connection_failure_before_dispatch_never_writes_locally(isolated_config):
    config, modules = isolated_config

    def disconnected(request):
        assert request.method == "POST"
        raise httpx.ConnectError("connection refused before request delivery", request=request)

    with DaemonClient(config, modules, library_id="a" * 32, transport=httpx.MockTransport(disconnected)) as client:
        with pytest.raises(DaemonUnavailable, match="before dispatch"):
            client.call("memory_write", dict(mode="create", summary="记录摘要", keywords=["记录词"],
                                             content="记录正文", title="不要保存"))
    assert not config.data_dir.exists()


@pytest.mark.parametrize("status, response", [(404, {}), (409, {}), (200, {"protocol": 1})])
def test_incompatible_listener_cannot_trigger_a_local_write(isolated_config, status, response):
    config, modules = isolated_config

    def incompatible(request):
        assert request.method == "POST"
        return httpx.Response(status, json=response)

    with DaemonClient(config, modules, library_id="a" * 32, transport=httpx.MockTransport(incompatible)) as client:
        with pytest.raises(WriteError) as error:
            client.call("memory_write", dict(mode="create", summary="记录摘要", keywords=["记录词"],
                                             content="记录正文", title="Do not save"))
        assert error.value.code == ("delivery_unknown" if status == 200 else "daemon_mismatch")
        assert not config.data_dir.exists()


def test_normal_calls_use_one_request_each(isolated_config):
    config, modules = isolated_config
    requests = []

    def reply(request):
        requests.append(request.method)
        return httpx.Response(200, json={"fingerprint": daemon_fingerprint(config, modules), "value": "ok"})

    with DaemonClient(config, modules, library_id="a" * 32, transport=httpx.MockTransport(reply)) as client:
        for _ in range(2):
            assert client.call("memory_boot", {}) == "ok"
    assert requests == ["POST", "POST"]


def test_daemon_identity_binds_selection_and_config_path(isolated_config):
    config, modules = isolated_config
    original = daemon_fingerprint(config, modules)
    for changed in (replace(config, environment="demo"), replace(config, profile="other"),
                    replace(config, path=config.path.with_name("other.toml"))):
        assert daemon_fingerprint(changed, modules) != original


def test_cli_and_mcp_isolate_profiles_across_daemon_and_client_restarts(tmp_path, isolated_state):
    stable_port, dev_port = _free_ports(2)
    # As in a real installation, keep the grant store outside the library home.
    home = tmp_path / "libraries"
    stable = _profile(home / "profiles" / "field", environment="profiles", name="field",
                      port=stable_port, self_name="Mira", user_label="Navigator", vault=True)
    development = _profile(tmp_path / "independent" / "dev" / "field", environment="dev", name="field",
                           port=dev_port, self_name="Ivo", user_label="Gardener")
    cases = [(stable, "asterism", "Mira", "Navigator", True),
             (development, "heliconia", "Ivo", "Gardener", None)]

    async def connect(stack, config, *options):
        streams = await stack.enter_async_context(stdio_client(_stdio_parameters(config, *options)))
        session = await stack.enter_async_context(ClientSession(*streams, read_timeout_seconds=45))
        initialized = await session.initialize()
        assert f"{config.environment}/{config.profile}" in initialized.instructions
        return session

    async def call(session, tool, arguments=None):
        result = await session.call_tool(tool, arguments or {})
        assert not result.is_error, result
        return result.content[0].text if tool == "memory_boot" else result.structured_content

    async def exercise(create):
        async with AsyncExitStack() as stack:
            options = [] if create else ["--offline"]
            clients = [await connect(stack, case[0], *options) for case in cases]
            if create:
                for client, (_, marker, *_rest) in zip(clients, cases, strict=True):
                    request = {"mode": "create", "node_id": "shared_topic", "folder": "00_Topics", "pinned": "core",
                               "title": "Field log", "content": f"Observed {marker}.", "summary": marker,
                               "keywords": [marker], "note_refs": ["测试资料.md"], "request_id": "same-request"}
                    created = await call(client, "memory_write", request)
                    assert created == await call(client, "memory_write", request)

                # A mismatched listener must fail before opening the stdio session.
                rejected = await anyio.run_process([sys.executable, *_cli_args("mcp", development)],
                    env={**os.environ, "ECHOMEMO_PORT": str(stable_port)}, check=False)
                assert rejected.returncode == 1 and not rejected.stdout and "端口" in rejected.stderr.decode("utf-8")

            for index, (client, (_, marker, name, label, note_exists)) in enumerate(zip(clients, cases, strict=True)):
                other_marker = cases[1 - index][1]
                memory = await call(client, "memory_read", {"node_id": "shared_topic"})
                assert marker in memory["body"] and other_marker not in memory["body"]
                assert memory["note_refs"] == [{"path": "测试资料.md", "exists": note_exists}]
                hits = await call(client, "memory_recall", {"queries": [marker]})
                hit, = hits["hits"]
                assert hit["node_id"] == "shared_topic" and hit["summary"] == marker
                assert hit["topic"] is True and hit["date"] == memory["date"] and "id" not in hit
                assert not (await call(client, "memory_recall", {"queries": [other_marker]}))["hits"]
                boot = await call(client, "memory_boot")
                assert all(value in boot for value in (marker, name, label)) and other_marker not in boot

    stable_log = tmp_path / "stable.log"
    with online_daemon(stable, stable_log), online_daemon(development, tmp_path / "dev.log"):
        anyio.run(exercise, True)
    assert 'POST /_echomemo/v10/host HTTP/1.1" 409' in stable_log.read_text(encoding="utf-8")

    # No daemon means the usual clients cannot connect. Explicit offline tools still work for development.
    for config, *_ in cases:
        rejected = subprocess.run([sys.executable, *_cli_args("mcp", config)], capture_output=True, timeout=45)
        assert rejected.returncode == 1 and not rejected.stdout and "工作台" in rejected.stderr.decode("utf-8")
    anyio.run(exercise, False)
    for config, marker, name, label, _ in cases:
        boot = subprocess.run([sys.executable, *_cli_args("boot", config, "--offline")],
                              capture_output=True, timeout=45)
        assert boot.returncode == 0, boot.stderr.decode("utf-8", errors="replace")
        output = boot.stdout.decode("utf-8")
        assert all(value in output for value in (marker, name, label))
        assert [file.name for file in config.memory.memory_dir.rglob("*.md")] == ["Field log.md"]


@pytest.fixture
def siblings(tmp_path, isolated_state):
    from echomemo.modules import load_modules
    from echomemo.recovery import existing_library_id

    port = _free_ports(1)[0]
    roles = []
    for name in ("alpha", "beta"):
        config = _profile(tmp_path / "dev" / name, environment="dev", name=name, port=port, self_name=name)
        modules = load_modules(config)
        with EchoMemoService(config, modules) as service:
            service.invoke("memory_write", {'keywords': ["记录词"], "mode": "create", "node_id": "same", "folder": "00_Topics",
                                            "title": "Same", "content": "Original", "summary": "Same"})
        roles.append((config, modules, existing_library_id(config.memory.memory_dir, config.role_key)))
    # Guarantee byte equality even across a date boundary or generated timestamps.
    a, b = (next(role[0].memory.memory_dir.rglob("*.md")) for role in roles)
    b.write_bytes(a.read_bytes())
    return roles


def test_pinned_daemon_and_stdio_keep_identical_nodes_separate(siblings, tmp_path):
    (a, am, aid), (b, bm, bid) = siblings
    read = {"node_id": "same"}

    async def exercise():
        async with AsyncExitStack() as stack:
            clients = []
            for config, _, identity in siblings:
                streams = await stack.enter_async_context(stdio_client(_stdio_parameters(config, "--library-id", identity)))
                client = await stack.enter_async_context(ClientSession(*streams, read_timeout_seconds=45))
                await client.initialize()
                tools = (await client.list_tools()).tools
                assert sorted(tool.name for tool in tools) == [
                    "memory_boot", "memory_browse", "memory_manage", "memory_read", "memory_recall", "memory_write",
                ]
                assert all("profile" not in tool.input_schema["properties"] for tool in tools)
                clients.append(client)

            async def call(index, tool, args):
                result = await clients[index].call_tool(tool, args)
                assert not result.is_error, result
                return result.structured_content

            for index, client in enumerate(clients):
                boot = await client.call_tool("memory_boot", {})
                assert boot.content[0].text.startswith(f"EchoMemo · {siblings[index][0].role_key}\n")
                rejected = await client.call_tool("memory_boot", {"profile": "beta"})
                assert rejected.is_error
            first = await call(0, "memory_read", read)
            second = await call(1, "memory_read", read)
            assert first["content_hash"] == second["content_hash"]
            await call(1, "memory_write", dict(read, mode="append", expected_hash=first["content_hash"],
                                               content="Only beta"))
            assert "Only beta" not in (await call(0, "memory_read", read))["body"]
            assert "Only beta" in (await call(1, "memory_read", read))["body"]

    log = tmp_path / "multi.log"
    with online_daemon(a, log, "--also-config", str(b.path)):
        anyio.run(exercise)
        with DaemonClient(a, am) as automatic:
            automatic.call("memory_read", read)
        with DaemonClient(a, am, library_id=bid) as wrong, pytest.raises(WriteError, match="does not match"):
            wrong.call("memory_read", read)
        with DaemonClient(a, am, library_id=aid) as old, DaemonClient(b, bm, library_id=bid) as peer:
            old.call("memory_read", read)
            unaffected = peer.call("memory_read", read)
            source = a.path.read_text(encoding="utf-8")
            a.path.write_text("invalid =", encoding="utf-8")
            with pytest.raises(WriteError):
                old.call("memory_read", read)
            assert peer.call("memory_read", read) == unaffected
            a.path.write_text(source.replace('self_name = "alpha"', 'self_name = "Renamed"'), encoding="utf-8")
            with pytest.raises(WriteError):
                old.call("memory_read", read)
            with DaemonClient(load_config(a.path), am, library_id=aid) as new:
                new.call("memory_read", read)
                with pytest.raises(WriteError):
                    old.call("memory_read", read)
            assert peer.call("memory_read", read) == unaffected
    assert log.read_text(encoding="utf-8").count('POST /_echomemo/v10/call HTTP/1.1" 200') >= 5


def test_pinned_offline_rejects_replacement_and_changed_settings(siblings):
    (a, am, aid), (_, _, bid) = siblings
    with MCPDispatcher(a, am, online=False, library_id=aid) as dispatcher:
        dispatcher.call("memory_read", {"node_id": "same"})
        marker = a.path.with_name(".echomemo-initialized")
        marker.write_text(bid, encoding="ascii")
        with pytest.raises(WriteError, match="Cannot verify"):
            dispatcher.call("memory_read", {"node_id": "same"})
        marker.write_text(aid, encoding="ascii")
        a.path.write_text(a.path.read_text(encoding="utf-8").replace("alpha", "changed"), encoding="utf-8")
        with pytest.raises(WriteError):
            dispatcher.call("memory_read", {"node_id": "same"})


def test_routes_reject_other_roots_environments_ports_and_duplicates(siblings, tmp_path):
    from echomemo.config import ConfigError
    from echomemo.roles import fixed_routes

    (a, _, _), (b, _, _) = siblings
    for other in (a, replace(b, environment="demo"), replace(b, path=tmp_path / "other/dev/beta/config.toml"),
                  replace(b, server=replace(b.server, port=1))):
        with pytest.raises(ConfigError):
            fixed_routes([a, other])


def test_warm_calls_reuse_settings(siblings, monkeypatch):
    from echomemo import roles
    (a, am, aid), (b, _, _) = siblings
    slot = roles.fixed_routes([a, b])[aid]
    try:
        with slot.acquire(daemon_fingerprint(a, am)) as original:
            assert original is not None
        monkeypatch.setattr(roles, "checked_settings", lambda *args: pytest.fail("unchanged configuration reloaded"))
        with slot.acquire(daemon_fingerprint(a, am)) as current:
            assert current is original
    finally:
        slot.close()


def test_pinned_connection_survives_daemon_restart_and_offline_conflict(siblings, tmp_path):
    (a, am, aid), (b, _, _) = siblings
    read = {"node_id": "same"}
    options = ("--also-config", str(b.path))
    with MCPDispatcher(a, am, library_id=aid) as client, MCPDispatcher(a, am, library_id=aid) as peer:
        with online_daemon(a, tmp_path / "before.log"):
            client.daemon.open_host("first", "1")
            peer.daemon.open_host("peer", "1")
            original = client.call("memory_read", read)
            assert peer.call("memory_read", read)["content_hash"] == original["content_hash"]
        with pytest.raises(WriteError) as stopped:
            client.call("memory_read", read)
        assert stopped.value.code == "daemon_unavailable" and client._local is None
        with MCPDispatcher(a, am, online=False, library_id=aid) as offline:
            assert offline.call("memory_read", read)["content_hash"] == original["content_hash"]
            update = dict(read, mode="append", expected_hash=original["content_hash"], content="Offline edit")
            offline.call("memory_write", update)
        with online_daemon(a, tmp_path / "after.log", *options):
            with pytest.raises(WriteError) as expired:
                client.call("memory_read", read)
            assert expired.value.code == "daemon_unavailable"
            client.daemon.open_host("first", "1")
            peer.daemon.open_host("peer", "1")
            assert client.call("memory_read", read)["body"].count("Offline edit") == 1
            with pytest.raises(WriteError) as conflict:
                peer.call("memory_write", update)
            assert conflict.value.code == "conflict"


def test_doctor_prints_one_reusable_fixed_connection(siblings, capsys):
    from echomemo.cli import main

    for config, _, identity in siblings:
        assert main(["doctor", "--config", str(config.path), "--mcp-args"]) == 0
        assert json.loads(capsys.readouterr().out) == ["mcp", "--config", str(config.path), "--library-id", identity]


@pytest.fixture
def granted_roles(tmp_path, isolated_state):
    from echomemo.modules import load_modules
    from echomemo.recovery import existing_library_id
    from echomemo.sharing import Sharing

    port = _free_ports(1)[0]
    home = tmp_path / "home"
    roles = []
    for name, body in (("alpha", "I found the northern signal."), ("beta", "I checked the southern signal.")):
        config = _profile(home / "profiles" / name, environment="profiles", name=name, port=port, self_name=name)
        modules = load_modules(config)
        with EchoMemoService(config, modules) as service:
            service.memory_write("create", summary="记录摘要", keywords=["记录词"], node_id="signal", folder="02_Notes", title="Signal report", content=body)
        roles.append((config, modules, existing_library_id(config.memory.memory_dir, config.role_key)))
    sharing = Sharing(home)
    preview = sharing.preview("alpha", "beta", "detail", "signal")
    grant = sharing.grant("alpha", "beta", "detail", "signal", expected=preview["version"],
                          preview_token=preview["preview_token"])
    return roles, sharing, grant


def test_fixed_mcp_shared_reads_preserve_explicit_reference(granted_roles, tmp_path):
    ((owner, _, _), (recipient, modules, identity)), _, _ = granted_roles
    query = {"queries": ["signal"]}

    async def exercise():
        stdio = _stdio_parameters(recipient, "--library-id", identity)
        async with stdio_client(stdio) as streams, ClientSession(*streams, read_timeout_seconds=45) as session:
            await session.initialize()
            recall = (await session.call_tool("memory_recall", query)).structured_content
            personal = (await session.call_tool("memory_recall", {**query, "scope": "self"})).structured_content
            assert [hit["node_id"] for hit in recall["hits"]] == [hit["node_id"] for hit in personal["hits"]] == ["signal"]
            assert "shared" not in personal
            group, = recall["shared"]
            hit, = group["hits"]
            reference = {"node_id": hit["node_id"], "owner": hit["owner"]}
            shared = (await session.call_tool("memory_read", reference)).structured_content
            local = (await session.call_tool("memory_read", {"node_id": hit["node_id"]})).structured_content
            assert "I found the northern signal." in shared["body"] and shared["source"] == "shared"
            assert "I checked the southern signal." in local["body"]
            assert "id" not in hit and hit["date"] == shared["date"]
            # Both owners have a 'signal'. Only one matches the full query each time.
            for direction in ("northern", "southern"):
                result = await session.call_tool("memory_recall", {"queries": [f"{direction} signal"]})
                page = json.loads(result.content[0].text)
                assert page == result.structured_content
                source, = page["shared"]
                assert page["hits"] and source["hits"] and source["hits"][0]["owner"] == hit["owner"]
                broad, strict = (page, source) if direction == "northern" else (source, page)
                assert broad["match_mode"] == "broad" and "match_mode" not in strict

    with online_daemon(owner, tmp_path / "shared-daemon.log", "--also-config", str(recipient.path)):
        anyio.run(exercise)
        with DaemonClient(recipient, modules, library_id=identity) as client:
            assert client.call("memory_recall", query)["shared"][0]["owner_name"] == "alpha"


def test_topic_write_cannot_publish_private_text_through_either_dispatch_path(granted_roles, tmp_path):
    ((owner, modules, identity), (reader, reader_modules, reader_id)), sharing, _ = granted_roles
    with EchoMemoService(owner, modules) as service:
        for key, folder in (("public_topic", "00_Topics"), ("private_note", "02_Notes")):
            service.invoke("memory_write", dict(mode="create", node_id=key, folder=folder, title=key,
                                                summary=key, keywords=[key], content=key))
        original = service.memory_read("private_note", record_usage=False)
    args = ("alpha", "beta", "topic", "public_topic")
    preview = sharing.preview(*args)
    sharing.grant(*args, expected=preview["version"], preview_token=preview["preview_token"])
    with online_daemon(owner, tmp_path / "grant.log", "--also-config", str(reader.path)):
        for online in (True, False):
            with MCPDispatcher(owner, modules, online=online, library_id=identity) as client:
                if online:
                    client.daemon.open_host("writer", "1")
                with pytest.raises(WriteError) as denied:
                    client.call("memory_manage", dict(action="topic_retag", node_ids=["private_note"],
                                add_topics=["public_topic"], expected_hashes={"private_note": original["content_hash"]}))
                assert denied.value.code == "share_review_required"
                assert client.call("memory_read", {"node_id": "private_note"})["content_hash"] == original["content_hash"]
        with DaemonClient(reader, reader_modules, library_id=reader_id) as recipient:
            page = recipient.call("memory_browse", {"scope": "shared", "topics_only": False})
            group, = page["shared"]
            assert {row["id"] for row in group["catalog"]} == {"public_topic", "signal"}


def test_offline_shared_reference_is_never_read_as_local(granted_roles):
    (_, (recipient, modules, identity)), _, _ = granted_roles
    with MCPDispatcher(recipient, modules, online=False, library_id=identity) as offline:
        with pytest.raises(WriteError) as error:
            offline.call("memory_read", {"node_id": "signal", "owner": "alpha"})
        assert error.value.code == "shared_unavailable"


@pytest.mark.parametrize(("tool", "section"), [("memory_recall", None), ("memory_read", None), ("memory_read", "missing")])
def test_shared_result_revoked_while_daemon_response_is_in_transit(granted_roles, tool, section):
    (_, (recipient, modules, identity)), sharing, grant = granted_roles
    query = {"queries": ["signal"]}

    with EchoMemoService(recipient, modules, shared_enabled=True, library_id=identity) as remote:
        group, = remote.memory_recall(**query)["shared"]
        reference = {"node_id": "signal", "owner": group["owner"]}
        arguments = query if tool == "memory_recall" else reference
        if section is not None:
            arguments["section"] = section

        def late_response(request):
            assert request.method == "POST"
            try:
                value = remote.invoke(**json.loads(request.content))
            except WriteError as error:
                assert section is not None and error.code == "section_not_found"
                response = httpx.Response(404, json={"fingerprint": daemon_fingerprint(recipient, modules), "error": error.as_dict()})
            else:
                assert value.get("shared") or value.get("source") == "shared"
                response = httpx.Response(200, json={"fingerprint": daemon_fingerprint(recipient, modules), "value": value})
            sharing.revoke(grant["grant_id"], expected=grant["version"])
            return response

        with DaemonClient(recipient, modules, library_id=identity, transport=httpx.MockTransport(late_response)) as client:
            if tool == "memory_recall":
                result = client.call(tool, arguments)
                assert result["hits"] and result["shared"][0]["status"] == "ok"
            elif section is None:
                assert client.call(tool, arguments)["source"] == "shared"
            else:
                with pytest.raises(WriteError) as error:
                    client.call(tool, arguments)
                assert error.value.code == "section_not_found"
            assert not remote.memory_recall(**query).get("shared")
            with pytest.raises(WriteError) as error:
                remote.memory_read(**reference)
            assert error.value.code == "shared_unavailable"


def test_panel_controls_real_mcp_reading_paths(isolated_config, tmp_path):
    from echomemo import reading_store

    config, _ = isolated_config
    folder = config.memory.memory_dir / "02_Notes"
    folder.mkdir(parents=True, exist_ok=True)
    for key in ("alpha", "beta", "gamma"):
        (folder / f"{key}.md").write_text(
            f"---\nid: {key}\ntitle: Note {key}\nsummary: About {key}\n---\n## Body\n{key}\n", encoding="utf8")
    origin = f"http://127.0.0.1:{config.server.port}"
    with online_daemon(config, tmp_path / "paths.log"), httpx.Client(
        base_url=origin + "/panel/", trust_env=False, timeout=30,
        headers={"origin": origin, "x-echomemo-panel": "1"},
    ) as panel:
        role, = panel.post("roles").json()
        target = {k: role[k] for k in ("library", "fingerprint")}
        def options():
            return panel.post("reading-paths", json=target).raise_for_status().json()

        def save(**changes):
            values = {k: v for k, v in options().items() if k != "pairs"}
            return panel.post("reading-paths/save", json=target | values | changes)

        assert options() == dict(enabled=False, minimum=2, limit=1, revision=0, pairs=0)
        assert save(limit=3).status_code == 422
        assert not reading_store.path(config).exists()

        async def exercise():
            async with stdio_client(_stdio_parameters(config)) as streams, ClientSession(*streams) as session:
                await session.initialize()
                async def read(chat, key):
                    answer = await session.call_tool("memory_read", {"node_id": key},
                                                     meta={"threadId": chat} if chat else None)
                    assert not answer.is_error, answer
                    result = answer.structured_content
                    cards = result.get("previously_read_after", [])
                    assert ("reading_hint" in result) == bool(cards)
                    return [c["id"] for c in cards]

                assert not await read("off", "alpha")
                assert not reading_store.path(config).exists()
                save(enabled=True, limit=0).raise_for_status()
                assert save(revision=0).status_code == 409
                for chat in ("one", "two"):
                    assert not await read(chat, "alpha")
                    assert not await read(chat, "beta")
                assert options()["pairs"] == 1
                assert not await read("quiet", "alpha")
                save(limit=1).raise_for_status()
                assert not await read(None, "alpha")
                # A title already returned by ordinary search needs no extra hint.
                found = await session.call_tool("memory_recall", {"queries": ["beta"]},
                                                meta={"threadId": "search"})
                assert "beta" in {hit["node_id"] for hit in found.structured_content["hits"]}
                assert not await read("search", "alpha")
                # A partial or failed read must not bridge two full reads.
                for chat, args in (("partial", {"node_id": "alpha", "section_idx": 0}),
                                   ("failed", {"node_id": "missing"})):
                    await read(chat, "gamma")
                    middle = await session.call_tool("memory_read", args, meta={"threadId": chat})
                    assert middle.is_error == (chat == "failed")
                    if not middle.is_error:
                        assert middle.structured_content["partial"]
                        assert "previously_read_after" not in middle.structured_content
                    await read(chat, "beta")
                    assert options()["pairs"] == 1
                assert await read("three", "alpha") == ["beta"]
                assert not await read("three", "beta")
                await read("three", "gamma")
                assert options()["pairs"] == 1
                save(enabled=False).raise_for_status()
                assert not await read("disabled", "alpha")
                await read("disabled", "gamma")
                assert options()["pairs"] == 1
                save(enabled=True).raise_for_status()
                assert await read("fresh", "alpha") == ["beta"]
                beta = (await session.call_tool("memory_read", {"node_id": "beta"})).structured_content
                moved = (await session.call_tool("memory_manage", dict(action="trash", node_id="beta",
                    expected_hash=beta["content_hash"], reason="检查推荐"))).structured_content
                assert not await read("while-removed", "alpha")
                restore = dict(**target, action="trash_restore", entry_id=moved["entry_id"], expected_hash=beta["content_hash"])
                plan = panel.post("trash", json=restore).raise_for_status().json()
                panel.post("trash", json=dict(restore, token=plan["token"])).raise_for_status()
                # The intervening read discarded the stale edge. Restore the article,
                # then let ordinary reads teach the association again.
                assert not await read("after-restore", "alpha")
                for chat in ("again-one", "again-two"):
                    await read(chat, "alpha")
                    await read(chat, "beta")
                assert await read("relearned", "alpha") == ["beta"]
                maintenance = await session.call_tool("memory_read", {"node_id": "alpha"},
                    meta={"threadId": "review", "echomemoPurpose": "evaluation"})
                assert not maintenance.is_error and "previously_read_after" not in maintenance.structured_content
                assert not await read("review", "alpha")
                assert not await read("review", "gamma")
                assert options()["pairs"] == 1
                await session.call_tool("memory_boot", {}, meta={"threadId": "exam", "echomemoPurpose": "evaluation"})
                assert not await read("exam", "alpha")
                assert not await read("exam", "gamma")
                assert options()["pairs"] == 1
                a = reading_store.begin(config, role["library"], {"threadId": "parallel"}, "memory_read", {})
                assert not await read("parallel", "alpha")
                reading_store.finish(config, a, "memory_read", {}, None)
                (folder / "beta.md").write_text("---\nid: beta\ntitle: Changed\n---\nNew body\n", encoding="utf8")
                assert not await read("changed", "alpha")
                cleared = save(clear=True).raise_for_status().json()
                assert not cleared["enabled"] and cleared["pairs"] == 0
        anyio.run(exercise)


@pytest.mark.parametrize("change", ["edit_source", "delete_target", "link_target"])
def test_reading_hints_survive_rebuild_but_not_stale_files(isolated_config, change):
    """Hold the index fixed to exercise the interval before watcher reconciliation."""
    from hashlib import sha256
    from types import SimpleNamespace
    from echomemo import reading_store as store

    config, modules = isolated_config
    folder = config.memory.memory_dir / "02_Notes"
    folder.mkdir()
    for key in "abc":
        (folder / f"{key}.md").write_text(f"---\nid: {key}\ntitle: {key}\n---\nBody {key}\n", "utf8")
    with EchoMemoService(config, modules) as service:
        service.writer.rebuild()
        library = store.existing_library_id(config.memory.memory_dir, config.role_key)
        store.settings(config, library, SimpleNamespace(revision=0, enabled=True, minimum=2, limit=2, clear=False))
        docs = {k: service.memory_read(k) for k in "abc"}

        def read(chat, key, **args):
            ticket = store.begin(config, library, {"threadId": chat}, "memory_read", args)
            return store.finish(config, ticket, "memory_read", args, docs[key])

        for target in "bc":
            for i in range(2):
                chat = target + str(i)
                read(chat, "a")
                read(chat, target)
        service.writer.rebuild()
        before = read("before", "a")
        assert [c["id"] for c in before["previously_read_after"]] == ["c", "b"]
        assert "past chats" in before["reading_hint"]
        if change == "edit_source":
            (folder / "a.md").write_text("changed", "utf8")
            assert "previously_read_after" not in read("after", "a")
        else:
            if change == "delete_target":
                (folder / "b.md").unlink()
            else:
                (config.data_dir / "alias").hardlink_to(folder / "b.md")
            assert [c["id"] for c in read("after", "a")["previously_read_after"]] == ["c"]
        session = sha256(b"after").hexdigest()
        with store.transaction(config, library, session=session) as (_, state):
            assert not state["pending"]
            assert set(state["edges"].get("a", {})) == (set() if change == "edit_source" else {"c"})
            assert state["sessions"][session]["shown"] == ([] if change == "edit_source" else ["c"])
        before_session = sha256(b"before").hexdigest()
        with store.transaction(config, library, session=before_session) as (_, state):
            assert state["sessions"][before_session]["shown"] == ["b", "c"]
        # The next read in this chat can immediately start a new independent path.
        read("after", "a", owner="foreign")
        read("after", "c" if change == "edit_source" else "a")
        with store.transaction(config, library) as (_, state):
            assert state["sessions"][session]["recent"]


def test_shared_read_never_trains_local_namesake_even_after_revocation(granted_roles, tmp_path):
    from types import SimpleNamespace
    from echomemo import reading_store as store

    ((owner, _, _), (reader, modules, library)), sharing, grant = granted_roles
    with EchoMemoService(reader, modules) as service:
        service.memory_write("create", node_id="start", folder="02_Notes", title="Start",
                             summary="Local entry", keywords=["entry"], content="Start here.")
    store.settings(reader, library, SimpleNamespace(revision=0, enabled=True, minimum=1, limit=1, clear=False))
    with online_daemon(owner, tmp_path / "sharing.log", "--also-config", str(reader.path)), \
            DaemonClient(reader, modules, library_id=library) as client:
        def read(chat, key, **args):
            return store.dispatch(client, {"threadId": chat}, "memory_read", {"node_id": key, **args})

        group, = client.call("memory_recall", {"queries": ["signal"]})["shared"]
        ref = group["hits"][0]["owner"]
        read("one", "start")
        assert read("one", "signal", owner=ref)["source"] == "shared"
        read("one", "signal")
        sharing.revoke(grant["grant_id"], expected=grant["version"])
        with pytest.raises(WriteError):
            read("two", "signal", owner=ref)
        assert "previously_read_after" not in read("two", "start")
        assert store.settings(reader, library)["pairs"] == 0


def test_chat_exposure_is_scoped_and_survives_sequence_expiry_until_clear(isolated_config):
    from types import SimpleNamespace
    from echomemo import reading_store as store
    config, modules = isolated_config
    with EchoMemoService(config, modules):
        library = store.existing_library_id(config.memory.memory_dir, config.role_key)
        edit = SimpleNamespace(revision=0, enabled=True, minimum=1, limit=1, clear=False)
        store.settings(config, library, edit)
        with store.transaction(config, library, session="past") as (_, state):
            state["sessions"]["past"] = dict(recent=[["a"]], last=1, seen=["a"], shown=["b"])
            state.update(maintenance={"review": True}, edges={"a": {"b": 1}})
        with store.transaction(config, library, session="other") as (_, state):
            state["sessions"]["other"] = dict(recent=[], seen=["c"], shown=[])
        with store.transaction(config, library, session="past") as (_, state):
            assert state["sessions"] == {"past": dict(recent=[], seen=["a"], shown=["b"])}
            assert state["maintenance"] == {"review": True} and state["edges"] == {"a": {"b": 1}}
        edit.revision, edit.clear = 1, True
        store.settings(config, library, edit)
        with store.transaction(config, library) as (_, state):
            assert not state["sessions"] and not state.get("edges")
        with closing(sqlite3.connect(store.path(config))) as db:
            assert not db.execute("SELECT 1 FROM exposure WHERE library=?", (library,)).fetchone()


def test_untagged_read_breaks_sequences_without_loading_saved_exposure(isolated_config, monkeypatch):
    from types import SimpleNamespace
    from echomemo import reading_store as store

    config, modules = isolated_config
    with EchoMemoService(config, modules):
        library = store.existing_library_id(config.memory.memory_dir, config.role_key)
        store.settings(config, library, SimpleNamespace(revision=0, enabled=True, minimum=1, limit=1, clear=False))
        with store.transaction(config, library, session="past") as (_, state):
            state["sessions"]["past"] = dict(recent=[["a"]], last=store.time.time(), seen=["a"], shown=["b"])
        statements = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        monkeypatch.setattr(store.sqlite3, "connect", traced_connect)
        assert store.begin(config, library, {}, "memory_read", {"node_id": "c"}) is None
        assert not any("FROM exposure" in statement for statement in statements)
        with store.transaction(config, library, session="past") as (_, state):
            assert state["sessions"] == {"past": dict(recent=[], seen=["a"], shown=["b"])}
