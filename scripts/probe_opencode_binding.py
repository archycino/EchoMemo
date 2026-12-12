"""Observe OpenCode 2.x chat metadata using a disposable host and model stub.

The tool server simulates roles solely to measure routing. Host session metadata
is a correlation signal. EchoMemo's fixed-role connections do not depend on it.
"""

import argparse
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from secrets import token_urlsafe
from socket import socket
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic, sleep

import httpx

from verify_opencode import isolated_environment


SERVER = "bindingprobe"
MODEL = "probe/local-model"
SESSION_META = "ai.opencode/sessionID"
PROMPT = re.compile(r"\bPROBE_([A-Z0-9_]+)\b")
FIXED_ROLE = "dev/fixed-probe"
FIXED_FIXTURE = "Synthetic fixed-role memory fixture."
FIXED_TOOLS = {"memory_boot", "memory_browse", "memory_recall", "memory_read", "memory_write", "memory_manage"}
IDENTICAL_BODY = "Same synthetic entry."
BETA_UPDATE = "Beta updated."


def node(body: str) -> dict:
    return {"body": body, "hash": sha256(body.encode("utf-8")).hexdigest()}


OPERATIONS = {
    "A_BOOT": ("memory_boot", {"profile": "alpha"}),
    "A_BOOT_RETRY": ("memory_boot", {"profile": "alpha"}),
    "B_BOOT": ("memory_boot", {"profile": "beta"}),
    "B_BOOT_RETRY": ("memory_boot", {"profile": "beta"}),
    "A_READ": ("memory_read", {"node_id": "different"}),
    "B_WRITE": ("memory_write", {"node_id": "identical", "expected_hash": node(IDENTICAL_BODY)["hash"], "body": BETA_UPDATE}),
    "A_REREAD": ("memory_read", {"node_id": "identical"}),
    "A_COMPACT_BOOT": ("memory_boot", {"profile": "alpha"}),
    "B_COMPACT_READ": ("memory_read", {"node_id": "identical"}),
    "A_RECONNECT_READ": ("memory_read", {"node_id": "different"}),
    "B_RECONNECT_READ": ("memory_read", {"node_id": "identical"}),
    "A_RECONNECT_RETRY": ("memory_read", {"node_id": "different"}),
    "A_RESTART_READ": ("memory_read", {"node_id": "different"}),
    "B_RESTART_READ": ("memory_read", {"node_id": "identical"}),
    "A_RESTART_RETRY": ("memory_read", {"node_id": "different"}),
    "FIXED_BOOT": ("memory_boot", {}),
    "FIXED_BOOT_RETRY": ("memory_boot", {}),
    "FIXED_COMPACT_BOOT": ("memory_boot", {}),
}


def read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, value) -> None:
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(value), encoding="utf-8")
    staged.replace(path)


def append_trace(directory: Path, row: dict) -> None:
    with (directory / "trace.jsonl").open("a", encoding="utf-8") as trace:
        trace.write(json.dumps(row) + "\n")


def tool_declarations() -> list[dict]:
    fields = {
        "memory_boot": ["profile"],
        "memory_read": ["node_id"],
        "memory_write": ["node_id", "expected_hash", "body"],
    }
    return [
        {"name": name, "description": "Disposable binding probe", "inputSchema": {
            "type": "object", "properties": {field: {"type": "string"} for field in required},
            "required": required, "additionalProperties": False,
        }}
        for name, required in fields.items()
    ]


def dispatch(directory: Path, tool: str, arguments: dict, chat: str | None) -> dict:
    if chat is None:
        return {"outcome": "missing_host_context", "role": None}
    bindings_path = directory / "bindings.json"
    bindings = read_json(bindings_path, {})
    role = bindings.get(chat)
    if tool == "memory_boot":
        requested = arguments.get("profile")
        if requested not in {"alpha", "beta"} or (role is not None and role != requested):
            return {"outcome": "binding_rejected", "role": None}
        bindings[chat] = requested
        write_json(bindings_path, bindings)
        return {"outcome": "ok", "role": requested}
    if role is None:
        return {"outcome": "unbound", "role": None}
    file = directory / f"{role}.json"
    nodes = read_json(file, {})
    node_id = arguments.get("node_id")
    entry = nodes.get(node_id)
    if entry is None:
        return {"outcome": "unknown_node", "role": role}
    if tool == "memory_write":
        if arguments.get("expected_hash") != entry["hash"]:
            return {"outcome": "version_conflict", "role": role}
        entry = nodes[node_id] = node(arguments["body"])
        write_json(file, nodes)
    return {"outcome": "ok", "role": role, **entry}


def stdio_probe(directory: Path) -> None:
    process_tag = token_urlsafe(12)
    connection_counter = 0
    connection_tag = f"{process_tag}:{connection_counter}"
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        params = message.get("params", {})
        method = message.get("method")
        error = None
        if method == "initialize":
            connection_counter += 1
            connection_tag = f"{process_tag}:{connection_counter}"
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                      "serverInfo": {"name": SERVER, "version": "1"}}
        elif method == "tools/list":
            result = {"tools": tool_declarations()}
        elif method == "tools/call":
            meta = params.get("_meta", {})
            raw_id = meta.get(SESSION_META)
            chats = read_json(directory / "chats.json", {})
            chat = chats.get(raw_id) if isinstance(raw_id, str) else None
            tool = params["name"]
            arguments = params.get("arguments", {})
            outcome = dispatch(directory, tool, arguments, chat)
            append_trace(directory, {
                "process": process_tag, "connection": connection_tag, "tool": tool,
                "chat_match": chat, "session_metadata_present": SESSION_META in meta,
                "metadata_keys": sorted(meta), "argument_keys": sorted(arguments), **outcome,
            })
            result = {"content": [{"type": "text", "text": json.dumps(outcome)}],
                      "isError": outcome["outcome"] != "ok"}
        elif method == "ping":
            result = {}
        else:
            error = {"code": -32601, "message": "Method not found"}
        payload = {"error": error} if error else {"result": result}
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], **payload}), flush=True)


def model_action(payload: dict) -> tuple[str | None, str | None, dict]:
    for message in reversed(payload.get("messages", [])):
        if message["role"] in {"tool", "assistant"}:
            break
        if message["role"] != "user":
            continue
        text = message.get("content")
        if isinstance(text, list):
            text = " ".join(part.get("text", "") for part in text)
        if not isinstance(text, str):
            continue
        marker = PROMPT.search(text)
        if marker and marker[1] in OPERATIONS:
            tool, arguments = OPERATIONS[marker[1]]
            for declaration in payload.get("tools", []):
                name = declaration.get("function", {}).get("name", "")
                if name.endswith(tool):
                    return marker[1], name, arguments
            return marker[1], None, {}
    return None, None, {}


class ModelServer(ThreadingHTTPServer):
    def __init__(self):
        self.tool_unavailable_steps: set[str] = set()
        self.fixed_schemas: dict[str, dict] = {}
        super().__init__(("127.0.0.1", 0), ModelHandler)


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = payload.get("model")
        step, tool, arguments = model_action(payload)
        if step and not tool:
            self.server.tool_unavailable_steps.add(step)
        if step and step.startswith("FIXED_"):
            functions = (item["function"] for item in payload.get("tools", []) if "function" in item)
            self.server.fixed_schemas[step] = {
                function["name"].removeprefix(f"{SERVER}_"): sorted(function.get("parameters", {}).get("properties", {}))
                for function in functions if function["name"].startswith(f"{SERVER}_")
            }
        if tool:
            delta = {"role": "assistant", "tool_calls": [{
                "index": 0, "id": "call_" + token_urlsafe(8), "type": "function",
                "function": {"name": tool, "arguments": json.dumps(arguments)},
            }]}
            finish = "tool_calls"
        else:
            # OpenCode validates the heading when the request is a compaction.
            delta = {"role": "assistant", "content": "## Objective\n- Observe synthetic OpenCode tool routing."}
            finish = "stop"
        common = {"id": "chatcmpl-probe", "model": model, "created": 1}
        usage = {"prompt_tokens": 300, "completion_tokens": 20, "total_tokens": 320}
        if payload.get("stream"):
            common["object"] = "chat.completion.chunk"
            chunks = [
                {**common, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                {**common, "choices": [], "usage": usage},
            ]
            data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            content_type = "text/event-stream"
        else:
            delta.pop("index", None)
            data = json.dumps({**common, "object": "chat.completion", "usage": usage,
                               "choices": [{"index": 0, "message": delta, "finish_reason": finish}]})
            content_type = "application/json"
        encoded = data.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


@contextmanager
def model_endpoint():
    with ModelServer() as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def apply_config(workspace: Path, endpoint: str, mcp_command: list[str]) -> Path:
    config = {
        "model": MODEL,
        "providers": {"probe": {
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": endpoint, "apiKey": "synthetic-local-only"},
            "models": {"local-model": {"name": "Binding probe model", "tool_call": True}},
        }},
        "mcp": {"servers": {SERVER: {
            "type": "local", "codemode": False,
            "command": mcp_command,
        }}},
    }
    path = workspace / "opencode.json"
    write_json(path, config)
    return path


@contextmanager
def ephemeral_port() -> int:
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        yield listener.getsockname()[1]


@contextmanager
def service_process(command: list[str], workspace: Path, env: dict, *, stdout=subprocess.DEVNULL):
    with subprocess.Popen(
        command, env=env, cwd=workspace,
        stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


@contextmanager
def host(opencode: Path, workspace: Path, env: dict):
    with ephemeral_port() as port:
        pass
    password = token_urlsafe(32)
    command = [str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(port)]
    with service_process(command, workspace, {**env, "OPENCODE_SERVER_PASSWORD": password}):
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", auth=("opencode", password),
                          timeout=15, trust_env=False) as client:
            wait_for_mcp(client, "connected")
            yield client


def request(client: httpx.Client, route: str, body=None, *, method="POST"):
    response = client.request(method, route, json=body)
    if not response.is_success:
        safe_route = re.sub(r"/ses_[^/]+", "/{chat}", route)
        raise RuntimeError(f"OpenCode {method} {safe_route} returned HTTP {response.status_code}")
    return response.json()["data"] if response.content else None


def wait_for_chat(client: httpx.Client, session_id: str) -> None:
    request(client, f"/api/experimental/session/{session_id}/wait")


def messages(client: httpx.Client, session_id: str):
    return request(client, f"/api/session/{session_id}/message", method="GET")


def compact(client: httpx.Client, session_id: str) -> list[dict]:
    request(client, f"/api/session/{session_id}/compact", {})
    wait_for_chat(client, session_id)
    return [{"status": row.get("status"), "reason": row.get("reason")}
            for row in messages(client, session_id) if row.get("type") == "compaction"]


def wait_for_mcp(client: httpx.Client, status: str) -> None:
    deadline = monotonic() + 15
    while monotonic() < deadline:
        try:
            response = client.get("/api/mcp", timeout=1)
            if response.is_success:
                servers = response.json()["data"]
                if any(item.get("name") != SERVER for item in servers):
                    raise RuntimeError("Unexpected MCP registration in isolated host")
                if f'"{status}"' in json.dumps(servers):
                    return
        except httpx.RequestError:
            pass
        sleep(0.15)
    raise RuntimeError(f"Isolated OpenCode MCP status did not reach {status}")


def opencode_version(opencode: Path, workspace: Path, env: dict) -> str:
    return subprocess.run([str(opencode), "--version"], env=env, cwd=workspace, check=True,
                          capture_output=True, text=True, timeout=15).stdout.strip()


def run(opencode: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="echomemo-opencode-binding-") as temporary, model_endpoint() as model:
        directory = Path(temporary)
        workspace = directory / "workspace"
        workspace.mkdir()
        env = isolated_environment(directory)
        command = [sys.executable, str(Path(__file__).resolve()), "--stdio", str(directory)]
        env["OPENCODE_CONFIG"] = str(apply_config(workspace, f"http://127.0.0.1:{model.server_port}/v1", command))
        version = opencode_version(opencode, workspace, env)
        for role in ("alpha", "beta"):
            write_json(directory / f"{role}.json", {
                "different": node(f"Synthetic {role} entry."),
                "identical": node(IDENTICAL_BODY),
            })

        rows = []
        checks = {}
        failures = []
        trace = directory / "trace.jsonl"

        def read_trace():
            return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()] if trace.exists() else []

        def prompt(client, step, host_epoch="H1"):
            chat = step[0]
            session_id = sessions[chat]
            before = len(read_trace())
            request(client, f"/api/session/{session_id}/prompt", {"text": f"Run synthetic probe PROBE_{step}."})
            wait_for_chat(client, session_id)
            events = read_trace()[before:]
            if len(events) != 1 or events[0]["tool"] != OPERATIONS[step][0]:
                failures.append({"step": step, "host": host_epoch, "observed_calls": len(events),
                                 "tool_absent_from_model_request": step in model.tool_unavailable_steps})
            for event in events:
                rows.append({"step": step, "host": host_epoch, "expected_chat": chat,
                             "expected_role": {"A": "alpha", "B": "beta"}[chat], **event})
            return len(events) == 1 and events[0]["tool"] == OPERATIONS[step][0]

        with host(opencode, workspace, env) as client:
            sessions = {chat: request(client, "/api/session", {"title": f"Synthetic {chat}"})["id"] for chat in "AB"}
            write_json(directory / "chats.json", {session_id: chat for chat, session_id in sessions.items()})
            for step in ("A_BOOT", "B_BOOT"):
                if not prompt(client, step):
                    prompt(client, f"{step}_RETRY")
            for step in ("A_READ", "B_WRITE", "A_REREAD"):
                prompt(client, step)
            for chat, session_id in sessions.items():
                checks[f"compaction_{chat}"] = compact(client, session_id)
            prompt(client, "A_COMPACT_BOOT")
            prompt(client, "B_COMPACT_READ")
            for action in ("disconnect", "connect"):
                request(client, f"/api/experimental/mcp/{SERVER}/{action}")
            wait_for_mcp(client, "connected")
            a_reconnect = prompt(client, "A_RECONNECT_READ")
            prompt(client, "B_RECONNECT_READ")
            if not a_reconnect:
                prompt(client, "A_RECONNECT_RETRY")
        with host(opencode, workspace, env) as client:
            a_restart = prompt(client, "A_RESTART_READ", "H2")
            prompt(client, "B_RESTART_READ", "H2")
            if not a_restart:
                prompt(client, "A_RESTART_RETRY", "H2")

        for field, prefix in (("connection", "C"), ("process", "P")):
            aliases = {}
            for row in rows:
                value = row[field]
                row[field] = aliases.setdefault(value, f"{prefix}{len(aliases) + 1}")
        by_step = {row["step"]: row for row in rows}

        def changed(before, after, field):
            if before in by_step and after in by_step:
                return by_step[before][field] != by_step[after][field]
            return None

        checks.update(
            shared_connection=len(rows) >= 5 and len({row["connection"] for row in rows[:5]}) == 1,
            observed_chat_context_matches=bool(rows) and all(row["chat_match"] == row["expected_chat"] for row in rows),
            observed_synthetic_role_routing=bool(rows) and all(
                row["role"] == row["expected_role"] and row["outcome"] == "ok" for row in rows
            ),
            connection_rebuilt=changed("B_COMPACT_READ", "B_RECONNECT_READ", "connection"),
            host_restarted=changed("B_RECONNECT_READ", "B_RESTART_READ", "process"),
            alpha_identical_node_preserved=read_json(directory / "alpha.json", {})["identical"] == node(IDENTICAL_BODY),
            beta_identical_node_changed=read_json(directory / "beta.json", {})["identical"] == node(BETA_UPDATE),
        )
        return {"opencode": version, "mode": "loopback serve, direct tools, local stdio, deterministic synthetic model",
                "fixture": "synthetic transport probe, no production binding",
                "scope": "Two chats in one project. EchoMemo daemon and Code Mode were not exercised.", "checks": checks, "calls": rows,
                "unobserved": failures}


def run_fixed(opencode: Path, echomemo: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="echomemo-opencode-fixed-") as temporary, model_endpoint() as model:
        directory = Path(temporary)
        workspace = directory / "workspace"
        workspace.mkdir()
        env = isolated_environment(directory)

        def echo(*args):
            result = subprocess.run([str(echomemo), *args], env=env, cwd=workspace, capture_output=True, timeout=25)
            if result.returncode:
                raise RuntimeError(f"Installed EchoMemo {args[0]} exited with {result.returncode}")
            return result.stdout.decode("utf-8")

        echo("init", "--home", str(directory), "--env", "dev", "--profile", "fixed-probe")
        role_dir = directory / FIXED_ROLE
        config = role_dir / "config.toml"
        with ephemeral_port() as port:
            pass
        with config.open("a", encoding="utf-8") as settings:
            settings.write(f'\n[server]\nhost = "127.0.0.1"\nport = {port}\n')
        note = role_dir / "Memory" / "00_Topics" / "fixture.md"
        note.write_text(f"---\nid: synthetic_fixed_fixture\npinned: core\n---\n{FIXED_FIXTURE}\n", encoding="utf-8")
        echo("rebuild", "--config", str(config))
        parameters = json.loads(echo("doctor", "--config", str(config), "--mcp-args"))
        if parameters[:4] != ["mcp", "--config", str(config), "--library-id"] or len(parameters) != 5:
            raise RuntimeError("Installed EchoMemo doctor did not emit a fixed-role command")
        echo("init", "--rule-file", str(workspace / "AGENTS.md"))
        command = [str(echomemo), *parameters]
        env["OPENCODE_CONFIG"] = str(apply_config(workspace, f"http://127.0.0.1:{model.server_port}/v1", command))
        version = opencode_version(opencode, workspace, env)
        daemon = [str(echomemo), "serve", "--config", str(config)]
        log = directory / "daemon.log"
        with log.open("wb") as stream, service_process(daemon, workspace, env, stdout=stream) as process:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=1, trust_env=False) as daemon_client:
                deadline = monotonic() + 10
                while process.poll() is None and monotonic() < deadline:
                    try:
                        if daemon_client.get("/health").json() == {"status": "ok"}:
                            break
                    except (httpx.RequestError, ValueError):
                        pass
                    sleep(0.15)
                else:
                    raise RuntimeError("Isolated fixed-role daemon did not become ready")

            with host(opencode, workspace, env) as client:
                session = request(client, "/api/session", {"title": "Synthetic fixed-role chat"})["id"]
                seen: set[str] = set()

                def boot(step):
                    request(client, f"/api/session/{session}/prompt", {"text": f"Run synthetic probe PROBE_{step}."})
                    wait_for_chat(client, session)
                    result = {"step": step, "argument_keys": None, "role": None, "fixture_present": False}
                    for row in messages(client, session):
                        for part in row.get("content", []) if row.get("type") == "assistant" else []:
                            if part.get("type") != "tool" or not part.get("name", "").endswith("memory_boot"):
                                continue
                            if part["id"] in seen:
                                continue
                            seen.add(part["id"])
                            state = part["state"]
                            text = "\n".join(item.get("text", "") for item in state.get("content", []))
                            result.update(
                                state=state["status"],
                                argument_keys=sorted(state["input"]) if isinstance(state.get("input"), dict) else None,
                                role=FIXED_ROLE if text.partition("\n")[0] == f"EchoMemo · {FIXED_ROLE}" else None,
                                fixture_present=FIXED_FIXTURE in text,
                            )
                    return result

                boot_steps = [boot("FIXED_BOOT")]
                if boot_steps[0].get("state") is None:
                    boot_steps.append(boot("FIXED_BOOT_RETRY"))
                before = boot_steps[-1]
                compaction = compact(client, session)
                after = boot("FIXED_COMPACT_BOOT")
                boot_steps.append(after)

        schemas = model.fixed_schemas
        expected_tool_surface = all(set(schemas.get(step["step"], {})) == FIXED_TOOLS for step in (before, after))
        forwarded_calls = len(re.findall(r'"POST /[^ ]+/call HTTP/[^ ]+" 200 OK', log.read_text(encoding="utf-8")))
        checks = {
            "only_six_echomemo_tools": expected_tool_surface,
            "boot_schema_without_role_selection": all(schemas.get(step["step"], {}).get("memory_boot") == ["refresh"]
                                                     for step in (before, after)),
            "boot_with_empty_arguments": all(step["argument_keys"] == [] for step in (before, after)),
            "fixed_role_and_fixture_before_and_after_compaction": all(
                step.get("state") == "completed" and step["role"] == FIXED_ROLE and step["fixture_present"]
                for step in (before, after)
            ),
            "manual_compaction_completed": {"status": "completed", "reason": "manual"} in compaction,
            "boot_calls_forwarded_to_daemon": forwarded_calls == 2,
        }
        return {"opencode": version, "mode": "direct stdio, installed EchoMemo CLI, fixed-role loopback daemon",
                "fixture": "synthetic", "doctor_pinned_arguments": True,
                "advertised_echomemo_argument_keys": schemas, "boots": boot_steps, "compaction": compaction,
                "forwarded_daemon_calls": forwarded_calls, "checks": checks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opencode", type=Path, help="installed OpenCode native executable")
    parser.add_argument("--echomemo", type=Path, help="also select the fixed-role test using an installed EchoMemo executable")
    parser.add_argument("--output", type=Path, help="write anonymous result JSON here")
    parser.add_argument("--stdio", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.stdio:
        stdio_probe(args.stdio)
    else:
        if not args.opencode:
            parser.error("--opencode is required")
        opencode = args.opencode.resolve(strict=True)
        evidence = run_fixed(opencode, args.echomemo.resolve(strict=True)) if args.echomemo else run(opencode)
        report = json.dumps(evidence, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(report + "\n", encoding="utf-8")
        print(report)
