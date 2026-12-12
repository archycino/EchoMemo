from hashlib import sha256
from importlib import import_module
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace


def _load_probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return import_module("probe_codex_binding")


def test_fixture_preserves_connection_role_and_reports_only_anonymous_thread_metadata(tmp_path, monkeypatch, capsys):
    probe = _load_probe(monkeypatch)
    thread_id = "synthetic-private-thread-id"
    probe.initialize_fixture(tmp_path / "memories.db")
    (tmp_path / "wire").mkdir()

    write = {
        "id": "same", "body": "alpha changed", "expected_hash": sha256(b"same body").hexdigest(),
    }
    calls = [
        ("memory_boot", {"profile": "alpha"}), ("memory_boot", {"profile": "beta"}),
        ("memory_write", write), ("memory_write", write),
    ]
    requests = [
        {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": {
            "name": tool, "arguments": args, "_meta": {"threadId": thread_id},
        }}
        for idx, (tool, args) in enumerate(calls)
    ]
    stream = BytesIO("\n".join(map(json.dumps, requests)).encode())
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
    probe.serve_fixture(tmp_path)

    replies = [json.loads(line)["result"]["structuredContent"] for line in capsys.readouterr().out.splitlines()]
    aliases = {replies[0]["fixture_connection"]: "mcp-1"}
    wire = probe.capture_wire(tmp_path, aliases, {"A": thread_id})
    assert thread_id not in json.dumps(wire)
    assert sha256(thread_id.encode()).hexdigest() not in json.dumps(wire)
    assert replies[0]["fixture_connection"] not in json.dumps(wire)
    assert [entry["mcp_metadata_thread_matches_chat"] for entry in wire["mcp-1"] if "call" in entry] == ["A"] * 4
    assert [reply["status"] for reply in replies] == ["ok", "binding_mismatch", "ok", "conflict"]
    assert {reply["selected"] for reply in replies} == {"alpha"}
    assert ("beta", "same", "same body") in probe.read_fixture(tmp_path / "memories.db")


def test_model_waits_for_discovery_then_uses_only_the_advertised_tool(monkeypatch):
    probe = _load_probe(monkeypatch)
    user = {"role": "user", "content": [{"type": "input_text", "text": "PROBE:a_boot"}]}
    provided = {"tools": [{"type": "tool_search"}], "input": [user]}
    search = probe.model_output(provided)
    assert search["type"] == "tool_search_call"
    tools = [{"type": "namespace", "name": "mcp__memory_probe", "tools": [{"name": "memory_boot"}]}]
    discovered = {"type": "tool_search_output", "call_id": search["call_id"], "tools": tools}
    provided["input"].extend((search, discovered))
    tool = probe.model_output(provided)
    assert (tool["namespace"], tool["name"]) == ("mcp__memory_probe", "memory_boot")
    assert json.loads(tool["arguments"]) == {"profile": "alpha"}
    provided["input"].append(tool)
    assert probe.model_output(provided)["type"] == "message"
