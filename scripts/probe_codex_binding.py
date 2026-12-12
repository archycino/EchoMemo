"""Measure Codex app-server thread boundaries with a loopback model and a synthetic MCP server.

Run with ``python scripts/probe_codex_binding.py --out evidence.json``.
The probe creates its own CODEX_HOME and SQLite fixture and records anonymous host
observations. Its connection-local fixture role exercises routing and never authorizes
access to an EchoMemo profile.
"""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from uuid import uuid4

SERVER = "memory_probe"
MODEL = "gpt-5.4"
ROLES = ("alpha", "beta")
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TOOL_ARGS = {
    "memory_boot": ("profile",),
    "memory_read": ("id",),
    "memory_write": ("id", "body", "expected_hash"),
}
MODEL_STEPS = {
    "a_boot": ("memory_boot", {"profile": "alpha"}),
    "b_boot": ("memory_boot", {"profile": "beta"}),
    "a_read": ("memory_read", {"id": "different"}),
    "b_write": ("memory_write", {"id": "same", "expected_hash": sha256(b"same body").hexdigest(), "body": "beta changed"}),
    "a_reread": ("memory_read", {"id": "same"}),
    "a_after_compact": ("memory_boot", {"profile": "alpha"}),
    "a_after_compact_read": ("memory_read", {"id": "different"}),
}


def encode(message):
    return json.dumps(message, ensure_ascii=True, separators=(",", ":"))


def initialize_fixture(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE memories (role TEXT, id TEXT, body TEXT, PRIMARY KEY (role, id))")
        for role in ROLES:
            conn.executemany("INSERT INTO memories VALUES (?, ?, ?)", [
                (role, "different", f"{role} body"), (role, "same", "same body"),
            ])


def fixture_call(conn, selected, tool, args):
    result = {"selected": selected, "status": "ok"}
    if tool == "memory_boot":
        profile = args.get("profile")
        if profile not in ROLES:
            return {**result, "status": "unknown_profile"}
        if selected not in (None, profile):
            return {**result, "status": "binding_mismatch"}
        return {**result, "selected": profile}
    if selected is None:
        return {**result, "status": "unbound"}
    with conn:
        if tool == "memory_write":
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT body FROM memories WHERE role = ? AND id = ?", (selected, args["id"]),
        ).fetchone()
        if row is None:
            return {**result, "status": "missing"}
        body = row[0]
        if tool == "memory_write":
            if sha256(body.encode()).hexdigest() != args["expected_hash"]:
                return {**result, "status": "conflict"}
            body = args["body"]
            conn.execute("UPDATE memories SET body = ? WHERE role = ? AND id = ?", (body, selected, args["id"]))
        return {**result, "body": body}


def serve_fixture(root):
    # A stdio child has a single connection. Its process-local role deliberately models
    # the candidate per-connection approach, so sharing would produce an observed failure.
    connection = uuid4().hex
    with closing(sqlite3.connect(root / "memories.db", timeout=10)) as conn, (
        root / "wire" / f"{connection}.jsonl"
    ).open("x", encoding="ascii", buffering=1) as trace:
        selected = None
        for line in sys.stdin.buffer:
            request = json.loads(line)
            method = request.get("method")
            params = request.get("params", {})
            trace.write(encode({"method": method, "param_fields": sorted(params)}) + "\n")
            if "id" not in request:
                continue
            response = {"jsonrpc": "2.0", "id": request["id"]}
            if method == "initialize":
                trace.write(encode({"protocol_version": params["protocolVersion"]}) + "\n")
                response["result"] = {
                    "protocolVersion": params["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER, "version": "1.0.0"},
                }
            elif method == "tools/list":
                response["result"] = {"tools": [
                    {
                        "name": tool, "description": f"Fixture {tool}",
                        "inputSchema": {
                            "type": "object", "required": list(fields),
                            "properties": {field: {"type": "string"} for field in fields},
                            "additionalProperties": False,
                        },
                    }
                    for tool, fields in TOOL_ARGS.items()
                ]}
            elif method == "tools/call":
                tool, args = params["name"], params.get("arguments", {})
                result = fixture_call(conn, selected, tool, args)
                selected = result["selected"]
                metadata = params.get("_meta") or {}
                thread_id = metadata.get("threadId")
                trace.write(encode({
                    "call": tool, "argument_fields": sorted(args),
                    "metadata_fields": sorted(metadata), "result": result,
                    "thread_digest": sha256(thread_id.encode()).hexdigest() if isinstance(thread_id, str) else None,
                }) + "\n")
                result = {**result, "fixture_connection": connection}
                response["result"] = {
                    "content": [{"type": "text", "text": encode(result)}],
                    "structuredContent": result, "isError": result["status"] != "ok",
                }
            elif method == "ping":
                response["result"] = {}
            else:
                response["error"] = {"code": -32601, "message": "Method not found"}
            print(encode(response), flush=True)


class RpcError(RuntimeError):
    pass


class AppServer:
    def __init__(self, binary, root, environment, timeout, *, server_name=SERVER, tool_names=TOOL_ARGS):
        self.timeout = timeout
        self.server_name = server_name
        self.tool_names = tool_names
        self.messages = Queue()
        self.backlog = []
        self.next_id = 0
        self.fixture_approvals = 0
        self.stderr = (root / "app-server.stderr").open("ab")
        self.process = subprocess.Popen(
            [binary, "app-server", "--listen", "stdio://"], cwd=root / "workspace", env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr, creationflags=FLAGS,
        )
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
        finally:
            self.messages.put(None)

    def send(self, method, params=None, *, notification=False):
        request = {"method": method}
        if params is not None:
            request["params"] = params
        if not notification:
            self.next_id += 1
            request["id"] = self.next_id
        self._write(request)
        return request.get("id")

    def _write(self, message):
        self.process.stdin.write(encode(message).encode() + b"\n")
        self.process.stdin.flush()

    def approve_fixture(self, message):
        # The CLI may prompt for permission even with approval_policy="never".
        # Only reply to the isolated fixture's known, one-time tool approvals.
        questions = message["params"].get("questions", [])
        if message["method"] != "item/tool/requestUserInput" or len(questions) != 1:
            raise RpcError("unexpected app-server request")
        question = questions[0]
        permitted = {f'Allow the {self.server_name} MCP server to run tool "{tool}"?' for tool in self.tool_names}
        if question.get("question") not in permitted or not any(
            option.get("label") == "Allow" for option in question.get("options", [])
        ):
            raise RpcError("unexpected app-server approval prompt")
        self._write({"id": message["id"], "result": {"answers": {question["id"]: {"answers": ["Allow"]}}}})
        self.fixture_approvals += 1

    def wait(self, predicate, label):
        for idx, message in enumerate(self.backlog):
            if predicate(message):
                return self.backlog.pop(idx)
        deadline = monotonic() + self.timeout
        while True:
            try:
                message = self.messages.get(timeout=max(0, deadline - monotonic()))
            except Empty as exc:
                raise RpcError(f"timeout waiting for {label}") from exc
            if message is None:
                raise RpcError(f"app-server exited during {label}")
            if "id" in message and "method" in message:
                self.approve_fixture(message)
                continue
            if predicate(message):
                return message
            self.backlog.append(message)

    def result(self, request_id, method):
        message = self.wait(lambda msg: msg.get("id") == request_id, method)
        if "error" in message:
            raise RpcError(f"{method} failed (JSON-RPC {message['error']['code']})")
        return message["result"]

    def call(self, method, params=None):
        return self.result(self.send(method, params), method)

    def initialize(self):
        self.call("initialize", {
            "clientInfo": {"name": "echomemo_binding_probe", "version": "1.0.0"},
            "capabilities": {"experimentalApi": True, "requestAttestation": False},
        })
        self.send("initialized", notification=True)

    def close(self):
        try:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        finally:
            self.reader.join(timeout=5)
            self.process.stdout.close()
            self.stderr.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def model_output(request, steps=MODEL_STEPS, server_name=SERVER):
    items = request.get("input", [])
    for item in reversed(items):
        if item.get("role") != "user":
            continue
        contents = item.get("content", [])
        for part in contents if isinstance(contents, list) else []:
            token = re.search(r"^PROBE:([a-z_]+)$", part.get("text", ""))
            if token:
                step = token.group(1)
                tool, args = steps[step]
                call_id = f"call_{step}"
                if not any(obj.get("call_id") == call_id for obj in items):
                    tools = request.get("tools", [])
                    search_id = f"search_{step}"
                    for obj in items:
                        if obj.get("type") == "tool_search_output" and obj.get("call_id") == search_id:
                            tools = [*tools, *obj.get("tools", [])]
                    for entry in tools:
                        namespace = entry.get("name", "")
                        nested = any(t.get("name") == tool for t in entry.get("tools", []))
                        if not nested and not namespace.endswith(f"__{tool}"):
                            continue
                        return {
                            "type": "function_call", "id": f"fc_{step}", "call_id": call_id,
                            "name": tool if nested else namespace,
                            **({"namespace": namespace} if nested else {}),
                            "arguments": encode(args), "status": "completed",
                        }
                    if any(t.get("type") == "tool_search" for t in tools) and not any(
                        obj.get("call_id") == search_id for obj in items
                    ):
                        return {
                            "type": "tool_search_call", "id": search_id, "call_id": search_id,
                            "status": "completed", "execution": "client",
                            "arguments": {"query": f"{server_name} {tool}", "limit": 3},
                        }
                break
        break
    return {
        "type": "message", "id": f"msg_{uuid4().hex}", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": "Synthetic turn complete.", "annotations": []}],
    }


class LoopbackModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path not in ("/v1/responses", "/v1/responses/compact"):
            self.send_error(404)
            return
        self.server.model_requests.append(self.path)
        response_id = f"resp_{uuid4().hex}"
        output = model_output(request, self.server.probe_steps, self.server.mcp_server_name)
        response = {
            "id": response_id, "object": "response", "created_at": 0, "status": "completed", "model": MODEL,
            "output": [output], "usage": {
                "input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0},
            },
        }
        if self.path.endswith("/compact"):
            compacted = {**response, "object": "response.compaction", "output": [output]}
            data = encode(compacted).encode()
            content_type = "application/json"
        else:
            events = [
                {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                {"type": "response.output_item.added", "output_index": 0, "item": output},
                {"type": "response.output_item.done", "output_index": 0, "item": output},
                {"type": "response.completed", "response": response},
            ]
            data = "".join(f"event: {event['type']}\ndata: {encode(event)}\n\n" for event in events).encode()
            content_type = "text/event-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def loopback_model(steps=MODEL_STEPS, server_name=SERVER):
    with ThreadingHTTPServer(("127.0.0.1", 0), LoopbackModel) as server:
        server.model_requests = []
        server.probe_steps = steps
        server.mcp_server_name = server_name
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            yield server
        finally:
            server.shutdown()
            runner.join()


def isolated_environment(root):
    (root / "workspace").mkdir()
    (root / "wire").mkdir()
    codex_home = root / "codex"
    codex_home.mkdir()
    for child in ("appdata", "local", "program-data", "xdg-config"):
        (root / child).mkdir()
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH") if key in os.environ}
    environment.update({
        "CODEX_HOME": str(codex_home), "USERPROFILE": str(root), "HOME": str(root),
        "APPDATA": str(root / "appdata"), "LOCALAPPDATA": str(root / "local"),
        "PROGRAMDATA": str(root / "program-data"), "XDG_CONFIG_HOME": str(root / "xdg-config"),
        "TEMP": str(root), "TMP": str(root), "TMPDIR": str(root),
        "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
        "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": "127.0.0.1,localhost",
        "CODEX_SQLITE_HOME": str(codex_home),
    })
    return environment


def write_settings(root, port, server_name, command, arguments, *, required=False):
    (root / "codex" / "config.toml").write_text(f'''model = "{MODEL}"
model_provider = "loopback"
approval_policy = "never"
sandbox_mode = "read-only"
web_search = "disabled"
check_for_update_on_startup = false

[analytics]
enabled = false

[features]
apps = false
shell_tool = false
tool_call_mcp_elicitation = false

[model_providers.loopback]
name = "Loopback fixture"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0

[mcp_servers.{server_name}]
command = {encode(command)}
args = {encode(arguments)}
required = {encode(required)}
startup_timeout_sec = {60 if required else 15}
''', encoding="utf-8")


def fixture_result(result):
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    return json.loads(result["content"][0]["text"])


def tool_params(thread_id, tool, args):
    return {"threadId": thread_id, "server": SERVER, "tool": tool, "arguments": args}


def run_turn(host, thread_id, step):
    turn = host.call("turn/start", {
        "threadId": thread_id, "input": [{"type": "text", "text": f"PROBE:{step}", "text_elements": []}],
    })["turn"]
    turn_id = turn["id"]
    complete = host.wait(lambda msg: (
        msg.get("method") == "turn/completed" and msg["params"].get("threadId") == thread_id
        and msg["params"]["turn"]["id"] == turn_id
    ), "turn/completed")
    if complete["params"]["turn"]["status"] != "completed":
        raise RpcError("synthetic model turn did not complete")
    event = host.wait(lambda msg: (
        msg.get("method") == "item/completed" and msg["params"].get("turnId") == turn_id
        and msg["params"]["item"].get("type") == "mcpToolCall"
    ), "item/completed for MCP")
    return event["params"]["item"]


def compact(host, thread_id):
    host.call("thread/compact/start", {"threadId": thread_id})
    complete = host.wait(lambda msg: (
        msg.get("method") == "turn/completed" and msg["params"].get("threadId") == thread_id
    ), "compact turn/completed")
    if complete["params"]["turn"]["status"] != "completed":
        raise RpcError("compact turn did not complete")
    host.wait(lambda msg: (
        msg["params"].get("threadId") == thread_id and (
            msg.get("method") == "thread/compacted"
            or (msg.get("method") == "item/completed" and msg["params"]["item"].get("type") == "contextCompaction")
        )
    ) if "method" in msg and "params" in msg else False, "compaction event")


def record_result(report, aliases, label, chat, app, result, expected):
    opaque = result["fixture_connection"]
    connection = aliases.setdefault(opaque, f"mcp-{len(aliases) + 1}")
    actual = {key: value for key, value in result.items() if key != "fixture_connection"}
    entry = {
        "step": label, "chat": chat, "app_server": app, "connection": connection, "fixture_process": connection,
        "route": "model_turn" if label in MODEL_STEPS else "app_server_tool_rpc",
        "expected": expected, "actual": actual, "matches": all(actual.get(key) == value for key, value in expected.items()),
    }
    report["calls"].append(entry)
    return entry


def exercise(binary, root, environment, timeout, report, aliases, threads):
    def direct(host, thread_id, tool, **args):
        return fixture_result(host.call("mcpServer/tool/call", tool_params(thread_id, tool, args)))

    with AppServer(binary, root, environment, timeout) as host:
        host.initialize()
        threads.update({label: host.call("thread/start", {})["thread"]["id"] for label in ("A", "B")})
        steps = [
            ("a_boot", "A", {"selected": "alpha", "status": "ok"}),
            ("b_boot", "B", {"selected": "beta", "status": "ok"}),
            ("a_read", "A", {"selected": "alpha", "status": "ok", "body": "alpha body"}),
            ("b_write", "B", {"selected": "beta", "status": "ok", "body": "beta changed"}),
            ("a_reread", "A", {"selected": "alpha", "status": "ok", "body": "same body"}),
        ]
        for label, chat, expected in steps:
            result = fixture_result(run_turn(host, threads[chat], label)["result"])
            record_result(report, aliases, label, chat, "app-1", result, expected)
        report["disk_after_interleaving"] = read_fixture(root / "memories.db")
        try:
            compact(host, threads["A"])
            report["compaction"] = {"completed": True, "event_observed": True}
            for label in ("a_after_compact", "a_after_compact_read"):
                result = fixture_result(run_turn(host, threads["A"], label)["result"])
                expected = {"selected": "alpha", "status": "ok"}
                if label == "a_after_compact_read":
                    expected["body"] = "alpha body"
                record_result(report, aliases, label, "A", "app-1", result, expected)
        except RpcError as exc:
            report["compaction"] = {**report.get("compaction", {}), "failure": str(exc)}

        threads["C"] = host.call("thread/start", {})["thread"]["id"]
        result = direct(host, threads["C"], "memory_boot", profile="alpha")
        record_result(report, aliases, "c_same_profile_boot", "C", "app-1", result, {"selected": "alpha", "status": "ok"})
        requests = []
        for chat in ("A", "C"):
            params = tool_params(threads[chat], "memory_write", {
                "id": "same", "body": f"alpha from {chat}", "expected_hash": sha256(b"same body").hexdigest(),
            })
            requests.append((chat, host.send("mcpServer/tool/call", params)))
        outcomes = []
        for chat, request_id in requests:
            result = fixture_result(host.result(request_id, "mcpServer/tool/call"))
            row = record_result(report, aliases, "same_profile_concurrent_write", chat, "app-1", result, {"selected": "alpha"})
            outcomes.append(row["actual"]["status"])
        report["same_profile_concurrency"] = {"outcomes": sorted(outcomes), "matches": sorted(outcomes) == ["conflict", "ok"]}
        report["fixture_tool_approvals"] = host.fixture_approvals

    with AppServer(binary, root, environment, timeout) as host:
        host.initialize()
        resumed = host.call("thread/resume", {"threadId": threads["A"]})["thread"]["id"]
        report["reconnect"] = {"same_app_server_thread_id": resumed == threads["A"], "new_app_server_process": True}
        for label, tool, args, expected in [
            ("a_reconnect_read_before_boot", "memory_read", {"id": "different"}, {"selected": None, "status": "unbound"}),
            ("a_reconnect_explicit_boot", "memory_boot", {"profile": "alpha"}, {"selected": "alpha", "status": "ok"}),
            ("a_reconnect_read_after_boot", "memory_read", {"id": "different"}, {"selected": "alpha", "status": "ok", "body": "alpha body"}),
        ]:
            result = direct(host, resumed, tool, **args)
            record_result(report, aliases, label, "A", "app-2", result, expected)


def read_fixture(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT role, id, body FROM memories ORDER BY role, id").fetchall()


def capture_wire(root, aliases, threads):
    thread_aliases = {sha256(thread_id.encode()).hexdigest(): chat for chat, thread_id in threads.items()}
    wire = {}
    for path in sorted((root / "wire").glob("*.jsonl")):
        alias = aliases.setdefault(path.stem, f"mcp-{len(aliases) + 1}")
        records = [json.loads(line) for line in path.read_text(encoding="ascii").splitlines()]
        for record in records:
            if "thread_digest" in record:
                digest = record.pop("thread_digest")
                record["mcp_metadata_thread_matches_chat"] = thread_aliases.get(digest)
        wire[alias] = records
    return dict(sorted(wire.items()))


def summarize_connections(report):
    by_thread = {}
    for call in report["calls"]:
        by_thread.setdefault((call["app_server"], call["chat"]), set()).add(call["connection"])
    expected = {("app-1", "A"), ("app-1", "B"), ("app-1", "C"), ("app-2", "A")}
    if expected != by_thread.keys():
        return {"complete": False}
    complete = all(len(connections) == 1 for connections in by_thread.values())
    a, b, c, resumed = (next(iter(by_thread[key])) for key in sorted(expected))
    return {
        "complete": complete,
        "distinct_app_1_chat_connections": len({a, b, c}) == 3,
        "resume_created_new_mcp_connection": resumed not in {a, b, c},
        "all_tool_calls_matched_app_server_thread_id": all(
            wire_call["mcp_metadata_thread_matches_chat"] == chat
            for (_, chat), connections in by_thread.items()
            for connection in connections
            for wire_call in report["wire"][connection] if "call" in wire_call
        ),
    }


def probe(binary, root, timeout):
    report = {
        "host": "Codex CLI app-server",
        "client_transport": "stdio", "mcp_transport": "stdio", "model": "deterministic loopback Responses endpoint",
        "storage": "synthetic SQLite fixture",
        "scope": "Host behavior observation. Production role selection remains fixed per configured MCP connection.",
        "outside_scope": ["Codex desktop UI", "host model instruction adherence", "EchoMemo daemon restart and production data"],
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(), "calls": [],
    }
    aliases = {}
    threads = {}
    with loopback_model() as server:
        environment = isolated_environment(root)
        arguments = [str(Path(__file__).resolve()), "--fixture", str(root)]
        write_settings(root, server.server_port, SERVER, sys.executable, arguments)
        initialize_fixture(root / "memories.db")
        report["codex_version"] = subprocess.check_output(
            [binary, "--version"], cwd=root / "workspace", env=environment, text=True, timeout=10,
            creationflags=FLAGS,
        ).strip()
        try:
            exercise(binary, root, environment, timeout, report, aliases, threads)
        except RpcError as exc:
            report["failure"] = str(exc)
        report["loopback_model_requests"] = server.model_requests
    report["disk_rows"] = read_fixture(root / "memories.db")
    report["wire"] = capture_wire(root, aliases, threads)
    report["total_fixture_processes"] = len(report["wire"])
    report["connections"] = summarize_connections(report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", help="path to the native Codex CLI executable")
    parser.add_argument("--out", type=Path, help="write anonymous JSON evidence to this file")
    parser.add_argument("--timeout", type=float, default=15, help="seconds per app-server event")
    parser.add_argument("--fixture", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture:
        serve_fixture(args.fixture)
        return 0
    binary = args.codex or shutil.which("codex.exe") or shutil.which("codex")
    if not binary:
        parser.error("Codex CLI executable not found")
    binary = str(Path(binary).resolve(strict=True))
    with TemporaryDirectory(prefix="echomemo-codex-probe-") as temporary:
        report = probe(binary, Path(temporary), args.timeout)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "wire"}, indent=2))
    if "failure" in report or any(not row["matches"] for row in report["calls"]):
        return 1
    if not report["same_profile_concurrency"]["matches"] or "failure" in report.get("compaction", {}):
        return 1
    if not report["reconnect"]["same_app_server_thread_id"] or not all(report["connections"].values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
