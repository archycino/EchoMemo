"""Verify MCP tool discovery from OpenCode against a disposable synthetic library."""

import argparse
import json
from pathlib import Path
from secrets import token_urlsafe
from socket import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep

import anyio
import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from benchmark_support import MODULES, disposable_environment

TOOLS = {"memory_boot", "memory_browse", "memory_recall", "memory_read", "memory_write", "memory_manage"}

_RELAY = """
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread

trace, python, config, modules = sys.argv[1:]
with subprocess.Popen([python, '-m', 'echomemo.cli', 'mcp', '--offline', '--config', config, '--modules', modules],
                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
    def forward():
        try:
            for line in sys.stdin.buffer:
                server.stdin.write(line)
                server.stdin.flush()
        finally:
            server.stdin.close()

    Thread(target=forward, daemon=True).start()
    for line in server.stdout:
        result = json.loads(line).get('result', {})
        if isinstance(result, dict) and isinstance(tools := result.get('tools'), list):
            Path(trace).write_text(json.dumps([tool['name'] for tool in tools]), encoding='utf-8')
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
"""


def isolated_environment(root: Path) -> dict[str, str]:
    env = disposable_environment(root)
    env.update(
        OPENCODE_DISABLE_AUTOUPDATE="true", OPENCODE_DISABLE_MODELS_FETCH="true",
        HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
        ALL_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost",
    )
    return env


def _private_discovery(opencode, workspace, env, trace):
    with socket() as ephemeral:
        ephemeral.bind(("127.0.0.1", 0))
        port = ephemeral.getsockname()[1]
    password = token_urlsafe(32)
    private_env = {**env, "OPENCODE_SERVER_PASSWORD": password}
    with subprocess.Popen(
        [str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
        env=private_env, cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            endpoint = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=endpoint, auth=("opencode", password), timeout=1, trust_env=False) as client:
                status = None
                deadline = monotonic() + 20
                while monotonic() < deadline and process.poll() is None:
                    try:
                        response = client.get("/api/mcp")
                        status = response.status_code
                        if response.is_success:
                            servers = response.json().get("data", [])
                            if len(servers) > 1:
                                raise RuntimeError("The isolated OpenCode instance loaded unexpected MCP registrations")
                            state = json.dumps(servers).lower()
                            if "echomemo_integration" in state and '"connected"' in state and trace.is_file():
                                return set(json.loads(trace.read_text(encoding="utf-8")))
                    except httpx.RequestError:
                        pass
                    sleep(0.15)
                raise RuntimeError(f"OpenCode did not discover the synthetic MCP tools. Last HTTP status: {status}")
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


async def _verify_public_client(config: Path, workspace: Path, env: dict[str, str]) -> list[str]:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "echomemo.cli", "mcp", "--offline", "--config", str(config), "--modules", str(MODULES)],
        cwd=workspace, env=env,
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        boot = await session.call_tool("memory_boot", {})
        node = await session.call_tool("memory_read", {"node_id": "synthetic_topic"})
        boot_text = getattr(boot.content[0], "text", "") if boot.content else ""
        node_body = (node.structured_content or {}).get("body", "")
        if (boot.is_error or node.is_error or "Synthetic OpenCode fixture" not in boot_text
                or node_body.strip() != "Synthetic OpenCode fixture."):
            raise RuntimeError("Public MCP SDK did not receive the synthetic memory")
    return ["memory_boot", "memory_read"]


def run(opencode: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="echomemo-opencode-") as directory:
        root = Path(directory)
        env = isolated_environment(root)
        workspace = root / "synthetic-project"
        workspace.mkdir()
        profile = root / "dev" / "opencode-test"
        config = profile / "config.toml"

        def init(*options):
            subprocess.run([sys.executable, "-m", "echomemo.cli", "init", *options],
                           env=env, cwd=workspace, check=True, stdout=subprocess.DEVNULL, timeout=30)

        init("--home", str(root), "--env", "dev", "--profile", profile.name)
        init("--rule-file", str(workspace / "AGENTS.md"), "--skill-dir", str(workspace / ".opencode" / "skills"))
        topic = profile / "Memory" / "00_Topics" / "fixture.md"
        topic.parent.mkdir(exist_ok=True)
        topic.write_text("---\nid: synthetic_topic\npinned: core\n---\nSynthetic OpenCode fixture.\n", encoding="utf-8")
        relay = workspace / "relay.py"
        trace = workspace / "tools.json"
        relay.write_text(_RELAY, encoding="utf-8")
        local = {
            "type": "local", "codemode": False,
            "command": [sys.executable, str(relay), str(trace), sys.executable, str(config), str(MODULES)],
        }
        client_config = workspace / "opencode.json"
        client_config.write_text(json.dumps({"mcp": {"servers": {"echomemo_integration": local}}}), encoding="utf-8")
        env["OPENCODE_CONFIG"] = str(client_config)
        version = subprocess.run([str(opencode), "--version"], env=env, cwd=workspace, check=True, capture_output=True,
                                 timeout=30).stdout.decode("utf-8").strip()
        discovered = _private_discovery(opencode, workspace, env, trace)
        if discovered != TOOLS:
            raise RuntimeError(f"Unexpected MCP tools discovered by OpenCode: {sorted(discovered)}")
        calls = anyio.run(_verify_public_client, config, workspace, env)
        return {"opencode": version, "connected": True, "tools_discovered": sorted(discovered),
                "public_mcp_sdk_calls": calls, "fixture": "synthetic"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opencode", type=Path, required=True, help="path to the installed OpenCode executable")
    args = parser.parse_args()
    print(json.dumps(run(args.opencode.resolve()), indent=2))
