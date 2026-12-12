from importlib import import_module
from io import StringIO
import json
from pathlib import Path
import sys


def test_probe_traces_host_metadata_without_exporting_the_session_value(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    probe = import_module("probe_opencode_binding")
    session_id = "private-synthetic-session"
    probe.write_json(tmp_path / "chats.json", {session_id: "A"})
    same = probe.node(probe.IDENTICAL_BODY)
    for role in ("alpha", "beta"):
        probe.write_json(tmp_path / f"{role}.json", {"identical": same})

    boot = {"name": "memory_boot", "arguments": {"profile": "alpha"}}
    write = {"name": "memory_write", "arguments": {
        "node_id": "identical", "body": "Synthetic revision", "expected_hash": same["hash"],
    }}
    methods = [("initialize", {})]
    methods.extend(("tools/call", params) for params in (
        boot,
        {**boot, "_meta": {probe.SESSION_META: session_id}},
        {**write, "_meta": {probe.SESSION_META: session_id}},
        {**write, "_meta": {probe.SESSION_META: session_id}},
    ))
    lines = [json.dumps({"jsonrpc": "2.0", "id": index, "method": method, "params": args})
             for index, (method, args) in enumerate(methods)]
    monkeypatch.setattr(sys, "stdin", StringIO("\n".join(lines)))
    probe.stdio_probe(tmp_path)

    output = capsys.readouterr().out
    trace_text = (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
    assert session_id not in output + trace_text
    trace = [json.loads(line) for line in trace_text.splitlines()]
    assert [item["outcome"] for item in trace] == ["missing_host_context", "ok", "ok", "version_conflict"]
    assert [item["chat_match"] for item in trace] == [None, "A", "A", "A"]
    assert len({item["connection"] for item in trace}) == 1
    assert probe.read_json(tmp_path / "beta.json", {})["identical"] == same


def test_model_observes_omitted_tools_and_only_calls_advertised_tools(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    probe = import_module("probe_opencode_binding")
    user = {"role": "user", "content": "Run synthetic probe PROBE_A_READ."}
    declaration = {"type": "function", "function": {"name": "bindingprobe_memory_read"}}
    assert probe.model_action({"messages": [user]}) == ("A_READ", None, {})
    assert probe.model_action({"messages": [user], "tools": [declaration]}) == (
        "A_READ", "bindingprobe_memory_read", {"node_id": "different"},
    )
    assert probe.model_action({"messages": [user, {"role": "tool", "content": "synthetic result"}],
                               "tools": [declaration]}) == (None, None, {})
