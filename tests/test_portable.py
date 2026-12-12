from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import sys
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
from anyio.streams.buffered import BufferedByteReceiveStream
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from echomemo import launcher, portable
from echomemo.config import ServerConfig, load_config
from echomemo.installer import create_profile


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    root = tmp_path / "解压目录 EchoMemo"
    root.mkdir()
    monkeypatch.setenv("ECHOMEMO_BUNDLE_ROOT", str(root))
    monkeypatch.setenv("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME", str(tmp_path / "Local State"))
    monkeypatch.delenv("ECHOMEMO_PORT", raising=False)
    return root


def _role(home, name, *, sample=None, port=None):
    if port is None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    return create_profile(home, "demo", name, server=ServerConfig("127.0.0.1", port), sample=sample)


def _mcp_args(config, capsys):
    capsys.readouterr()
    assert portable.main(["doctor", "--mcp-args", "--config", str(config)]) == 0
    return json.loads(capsys.readouterr().out)


def test_personal_setup_installs_an_independent_example_only_once(bundle, tmp_path, capsys, free_tcp_port):
    source = Path(__file__).resolve().parents[1] / "examples" / "shawujing"
    shutil.copytree(source, bundle / "examples" / "shawujing")
    home = tmp_path / "用户 记忆"
    assert portable.main(["init", "--home", str(home), "--profile", "atlas", "--name", "星图",
                          "--identity", "我叫星图。"]) == 0
    personal = home / "profiles/atlas/config.toml"
    with personal.open("a", encoding="utf-8") as stream:
        stream.write(f"\n[server]\nport = {free_tcp_port}\n")
    personal_args = _mcp_args(personal, capsys)
    assert portable.main(["bind", "--config", str(personal)]) == 0
    demo = home / "demo/shawujing/config.toml"
    config = load_config(demo)
    assert config.server == load_config(personal).server
    assert config.persona.self_name == "沙悟净（示例）"
    assert config.memory.core_order_ids[0] == "tpc_self"
    assert config.folder_policy("04_Luggage").id_prefix == "lug_"
    for name, count in (("Memory", 64), ("Vault", 3)):
        documents = list((source / name).rglob("*.md"))
        assert len(documents) == len(list((demo.parent / name).rglob("*.md"))) == count
        for original in documents:
            assert (demo.parent / original.relative_to(source)).read_bytes() == original.read_bytes()
    assert len(list(personal.parent.joinpath("Memory").rglob("*.md"))) == 1
    demo_args = _mcp_args(demo, capsys)
    assert demo_args[-1] != personal_args[-1]
    saved = json.loads((bundle / "deployment/default.json").read_bytes())
    assert saved["library_id"] == personal_args[-1] and Path(saved["config"]) == personal
    original = demo.read_bytes() + b"\n# keep local edits\n"
    demo.write_bytes(original)
    assert portable.main(["bind", "--config", str(personal)]) == 0
    assert _mcp_args(demo, capsys) == demo_args and demo.read_bytes() == original
    demo.parent.rename(tmp_path / "retired")
    assert portable.main(["bind", "--config", str(personal)]) == 0
    assert not demo.parent.exists()


def test_failed_example_import_preserves_personal_library_and_can_retry(bundle, tmp_path, capsys):
    sample = bundle / "examples" / "shawujing"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "shawujing", sample)
    (sample / "Memory/bad.md").write_bytes(b"\xff")
    home = tmp_path / "data"
    assert portable.main(["init", "--home", str(home), "--profile", "atlas"]) == 0
    personal = home / "profiles/atlas/config.toml"
    args = _mcp_args(personal, capsys)
    assert portable.main(["bind", "--config", str(personal)]) == 1
    assert not (bundle / "deployment/default.json").exists()
    assert not (home / "demo/shawujing").exists()
    (sample / "Memory/bad.md").unlink()
    assert portable.main(["bind", "--config", str(personal)]) == 0
    assert _mcp_args(personal, capsys) == args
    assert (home / "demo/shawujing/config.toml").exists()


def test_one_desktop_entry_registers_libraries_once_and_keeps_each_chat_pinned(
        bundle, tmp_path, monkeypatch, capsys, free_tcp_port):
    home = tmp_path / "data"
    server = ServerConfig("127.0.0.1", free_tcp_port)
    first = create_profile(home, "profiles", "atlas", name="星图", server=server, identity="我是星图。")
    demo = create_profile(home, "demo", "shawujing", name="沙悟净（示例）", server=server, identity="我是沙悟净。")
    external = create_profile(tmp_path / "旧数据", "profiles", "external", name="旧伙伴")
    nested = create_profile(home, "dev", "field", name="野外")
    custom = home / "项目" / "第一组" / "自定义目录"
    custom.parent.mkdir(parents=True)
    nested.parent.rename(custom)
    for path in (demo, create_profile(home, "demo", "other"), create_profile(home, "dev", "test"),
                 custom / "config.toml", external):
        assert portable.main(["rebuild", "--config", str(path)]) == 0
    broken = create_profile(home, "profiles", "broken")
    broken.write_text("invalid =", encoding="utf-8")
    uninitialized = create_profile(home, "profiles", "pending")
    assert portable.main(["bind", "--config", str(first), "--also-config", str(external)]) == 0
    installed = {"atlas", "shawujing", "other", "test", "field", "external"}
    opened, startup = [], []
    if os.name == "nt":
        (bundle / "EchoMemo.exe").touch()
        monkeypatch.setattr(launcher.windows_tray, "launch", lambda *args, **kw: startup.append(kw["startup"]))
        monkeypatch.setattr(launcher.windows_tray, "retire", lambda *args: None)
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url, *, new: opened.append(url) or True)
    monkeypatch.setattr(portable, "_show_open_error", lambda error: pytest.fail(str(error)))
    primary_args = _mcp_args(first, capsys)
    entry = launcher._Launcher(first)
    origin = launcher._address(server)
    headers = {"Origin": origin, "X-EchoMemo-Panel": "1"}
    environment = {key: os.environ[key] for key in
                   ("ECHOMEMO_BUNDLE_ROOT", "HOME", "LOCALAPPDATA", "XDG_STATE_HOME") if key in os.environ}

    async def check_chat(arguments, role, text, *, write=False):
        params = StdioServerParameters(command=sys.executable,
                                       args=["-I", "-X", "utf8", "-m", "echomemo.portable", *arguments],
                                       env=environment)
        async with stdio_client(params) as streams, ClientSession(*streams, read_timeout_seconds=45) as session:
            await session.initialize()
            boot = await session.call_tool("memory_boot", {})
            assert not boot.is_error and boot.content[0].text.startswith("EchoMemo · " + role + "\n")
            assert text in boot.content[0].text
            if write:
                result = await session.call_tool("memory_write", {
                    "mode": "create", "title": "本库约定", "summary": text, "keywords": ["约定"], "content": text,
                })
                assert not result.is_error
                read = await session.call_tool("memory_read", {"node_id": result.structured_content["id"]})
                assert not read.is_error and text in read.structured_content["body"]

    with httpx.Client(base_url=origin, headers=headers, trust_env=False, timeout=30) as client:
        def roles():
            return {r["profile"]: r for r in client.post("/panel/roles").raise_for_status().json()}
        try:
            # Reproduce the old two-role start followed by an argument-free desktop click.
            assert portable.main(["panel", "start", "--also-config", str(demo)]) == 0
            running = entry._instance()
            if os.name == "nt":
                assert startup == [True] and not running.tray.also
                assert entry.tray_action("status", running.tray.generation,
                                         default_binding=portable._startup_binding())["startup"]
            assert portable.main([]) == 0 and entry._instance() == running
            assert parse_qs(urlsplit(opened[-1]).fragment)["library"] == [primary_args[-1]]
            initial = roles()
            assert set(initial) == installed
            assert len({r["library"] for r in initial.values()}) == len(installed)
            assert initial["field"]["memory_path"] == str(custom / "Memory")
            assert not uninitialized.with_name(".data").exists()
            selection = {k: initial["shawujing"][k] for k in ("library", "fingerprint")}
            created = client.post("/panel/roles/create", json=dict(selection, profile="jade", name="青玉"))
            assert created.raise_for_status().json()["environment"] == "profiles"
            jade = home / "profiles/jade/config.toml"
            assert load_config(jade).server == server
            assert not (home / "demo/jade").exists()
            # A new folder is not a request to attach it, even after a full restart.
            assert portable.main(["init", "--home", str(home), "--profile", "later", "--name", "后来者"]) == 0
            later = home / "profiles/later/config.toml"
            later_args = _mcp_args(later, capsys)
            assert set(roles()) == installed | {"jade"}
            assert entry._instance() == running
            assert portable.main(["panel", "restart"]) == 0
            assert portable.main(["boot", "--config", str(jade)]) == 0
            assert "青玉" in capsys.readouterr().out
            assert portable.main([]) == 0
            assert portable.main(["panel", "start", "--also-config", str(demo)]) == 0
            assert set(roles()) == installed | {"jade"}
            attached = client.post("/panel/roles/attach", json=dict(selection, path=str(later.parent)))
            assert attached.raise_for_status().json()["library"] == later_args[-1]
            anyio.run(check_chat, later_args, "profiles/later", "后来者")
            assert set(roles()) == installed | {"jade", "later"}
            assert client.post("/panel/view", json=selection).raise_for_status().json()["doc"]["id"] == "initial_identity"
            jade_args = _mcp_args(jade, capsys)

            async def chats():
                async with anyio.create_task_group() as tasks:
                    async def exercise(args, role, text):
                        await check_chat(args, role, text, write=True)
                    tasks.start_soon(exercise, primary_args, "profiles/atlas", "星图")
                    tasks.start_soon(exercise, jade_args, "profiles/jade", "青玉")

            anyio.run(chats)
            for path, text, other in ((first, "星图", "青玉"), (jade, "青玉", "星图")):
                note, = path.parent.joinpath("Memory").rglob("*本库约定.md")
                body = note.read_text(encoding="utf-8")
                assert text in body and other not in body
            assert not list(demo.parent.joinpath("Memory").rglob("*本库约定.md"))
            assert portable.main([*jade_args[:-1], primary_args[-1]]) == 1
        finally:
            entry.run("stop", [], primary_args[-1])


def test_default_moves_with_bundle_and_rejects_library_replacement(bundle, tmp_path, monkeypatch, capsys, free_tcp_port):
    monkeypatch.setenv("ECHOMEMO_PORT", str(free_tcp_port))
    errors = []
    monkeypatch.setattr(portable, "_show_open_error", lambda error: errors.append(str(error)))
    assert portable.main([]) == 1
    assert "尚未绑定" in errors[-1] and "bind --config" in errors[-1]

    assert portable.main(["init", "--home", str(bundle), "--env", "demo", "--profile", "north"]) == 0
    config = bundle / "demo" / "north" / "config.toml"
    assert portable.main(["bind", "--config", str(config)]) == 0
    stdio_args = _mcp_args(config, capsys)
    original = json.loads((bundle / "deployment" / "default.json").read_text(encoding="utf-8"))
    assert original == {"config": "demo/north/config.toml", "library_id": stdio_args[-1]}

    moved = tmp_path / "移动后"
    bundle.rename(moved)
    monkeypatch.setenv("ECHOMEMO_BUNDLE_ROOT", str(moved))
    monkeypatch.setenv("ECHOMEMO_CONFIG", str(tmp_path / "unused" / "config.toml"))
    assert portable.main(["panel", "status"]) == 0
    assert "No managed service" in capsys.readouterr().out

    replacement_config = _role(tmp_path / "另一套", "north")
    assert portable.main(["rebuild", "--config", str(replacement_config)]) == 0
    replacement_id = _mcp_args(replacement_config, capsys)[-1]
    moved_config = moved / original["config"]
    moved_config.parent.rename(tmp_path / "原角色")
    shutil.move(replacement_config.parent, moved_config.parent)

    assert portable.main([]) == 1
    assert "library pinned" in errors[-1]
    for options in (["panel", "start"], ["mcp"], ["bind", "--config", str(moved_config)]):
        assert portable.main(options) == 1
    assert json.loads((moved / "deployment" / "default.json").read_text(encoding="utf-8")) == original
    assert portable.main(["bind", "--config", str(moved_config), "--library-id", replacement_id]) == 0
    assert portable.main(["panel", "status"]) == 0


def test_explicit_role_is_pinned_independently_of_default(bundle, tmp_path, monkeypatch, capsys):
    first = _role(bundle, "north")
    second = _role(tmp_path / "外部角色目录", "south")
    assert portable.main(["bind", "--config", str(first)]) == 0
    first_args = _mcp_args(first, capsys)
    assert portable.main(["rebuild", "--config", str(second)]) == 0
    second_id = _mcp_args(second, capsys)[-1]
    for options in ([], ["--library-id", first_args[-1]]):
        assert portable.main(["panel", "status", "--config", str(second), *options]) == 1

    assert portable.main(["bind", "--config", str(second), "--library-id", second_id]) == 0
    saved = json.loads((bundle / "deployment" / "default.json").read_text(encoding="utf-8"))
    assert Path(saved["config"]) == second and saved["library_id"] == second_id
    started = []
    monkeypatch.setattr("echomemo.mcp_server.run_stdio", lambda config, modules, **kwargs:
                        started.append((config.path, kwargs)))
    assert portable.main([*first_args, "--offline"]) == 1
    assert "工作台" in capsys.readouterr().err
    assert not started
    assert portable.main(first_args) == 0
    assert started == [(first, {"online": True, "library_id": first_args[-1]})]


def test_mcp_refuses_missing_and_unrelated_daemons_without_starting_or_writing(bundle, capsys):
    config = _role(bundle, "north", sample="north")
    entry = launcher._Launcher(config)
    assert portable.main(["bind", "--config", str(config)]) == 0
    arguments = _mcp_args(config, capsys)
    files = (config, config.parent / ".echomemo-initialized", config.parent / ".data" / "index.sqlite",
             *config.parent.joinpath("Memory").rglob("*.md"))
    baseline = {file: file.read_bytes() for file in files}

    for command in (["mcp"], arguments, [*arguments, "--offline"]):
        assert portable.main(command) == 1
        output = capsys.readouterr()
        assert not output.out and "工作台" in output.err and "panel start" in output.err
    assert not entry.directory.exists()

    requests = []

    class UnrelatedService(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.path)
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", load_config(config).server.port), UnrelatedService) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            assert portable.main(arguments) == 1
            output = capsys.readouterr()
            assert not output.out and "端口" in output.err
            assert requests and all(not path.endswith("/control") for path in requests)
        finally:
            server.shutdown()
            worker.join()
    assert not entry.directory.exists()
    assert {file: file.read_bytes() for file in files} == baseline


def test_stdio_uses_one_independent_background_for_chat_and_panel(bundle, monkeypatch, capsys):
    config = _role(bundle, "north", sample="north")
    port = load_config(config).server.port
    sibling = _role(bundle, "south", port=port)
    unserved = _role(bundle, "west", port=port)
    entry = launcher._Launcher(config)
    assert portable.main(["bind", "--config", str(config)]) == 0
    for role in (sibling, unserved):
        assert portable.main(["rebuild", "--config", str(role)]) == 0
    arguments = _mcp_args(config, capsys)
    unserved_args = _mcp_args(unserved, capsys)
    panel_group = ["--also-config", str(sibling)]
    environment = {key: os.environ[key] for key in
                   ("ECHOMEMO_BUNDLE_ROOT", "HOME", "LOCALAPPDATA", "XDG_STATE_HOME") if key in os.environ}
    params = StdioServerParameters(command=sys.executable,
                                   args=["-I", "-X", "utf8", "-m", "echomemo.portable", *arguments],
                                   env=environment)

    async def chat(node_id=None):
        async with stdio_client(params) as (source, sink), ClientSession(source, sink, read_timeout_seconds=45) as session:
            await session.initialize()
            result = await session.call_tool("memory_boot", {})
            assert not result.is_error
            assert "EchoMemo · demo/north" in result.content[0].text
            instance = entry._instance(arguments[-1])
            assert instance is not None and instance.verified("a" * 32)

            if node_id is not None:
                read = await session.call_tool("memory_read", {"node_id": node_id})
                assert not read.is_error and "白瓷牌" in read.content[0].text
                config.write_text("invalid TOML", encoding="utf-8")
                capsys.readouterr()
                assert await anyio.to_thread.run_sync(portable.main, ["panel", "status"]) == 0
                assert "Managed service at" in capsys.readouterr().out
                assert await anyio.to_thread.run_sync(portable.main, ["panel", "logs"]) == 0
                assert "starting (PID " in capsys.readouterr().out
                assert await anyio.to_thread.run_sync(portable.main, ["panel", "stop"]) == 0
                assert "Managed service stopped" in capsys.readouterr().out
                stopped = await session.call_tool("memory_write", {
                    "mode": "create", "title": "检查掉线", "summary": "后台已停", "keywords": ["停止"],
                    "content": "这份正文不能落盘。",
                })
                assert stopped.is_error and stopped.structured_content["code"] == "daemon_unavailable"
                assert not list(config.parent.joinpath("Memory").rglob("检查掉线.md"))
                assert entry._instance() is None
                return instance, None

            opened = []
            monkeypatch.setattr(launcher.webbrowser, "open", lambda url, *, new: opened.append(url) or True)
            assert await anyio.to_thread.run_sync(portable.main, ["panel", "open", *panel_group]) == 0
            assert entry._instance() == instance
            assert len(opened) == 1
            assert parse_qs(urlsplit(opened[0]).fragment)["library"] == [arguments[-1]]
            assert entry.log.read_text(encoding="utf-8").count("starting (PID ") == 1
            result = await session.call_tool("memory_write", {
                "mode": "create", "title": "虚构交接", "summary": "交接用白瓷牌", "keywords": ["交接"],
                "content": "明天试用白瓷牌。",
            })
            assert not result.is_error
            return instance, result.structured_content["id"]

    try:
        assert portable.main(["panel", "start", *panel_group]) == 0
        started = entry._instance(arguments[-1])
        assert started is not None
        capsys.readouterr()
        assert portable.main(unserved_args) == 1
        output = capsys.readouterr()
        assert not output.out and "端口" in output.err
        assert entry._instance() == started and started.verified("e" * 32)
        first, node_id = anyio.run(chat)
        assert first == started and started.verified("b" * 32)
        second, _ = anyio.run(chat, node_id)
        assert second == started
    finally:
        entry.run("stop", [], arguments[-1])
    assert entry.log.read_text(encoding="utf-8").count("starting (PID ") == 1


def test_stdio_eof_preserves_the_background_and_stdout_is_protocol(bundle, capsys):
    config = _role(bundle, "north")
    entry = launcher._Launcher(config)
    assert portable.main(["bind", "--config", str(config)]) == 0
    arguments = _mcp_args(config, capsys)
    command = [sys.executable, "-I", "-X", "utf8", "-m", "echomemo.portable", *arguments]
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "clientInfo": {"name": "EchoMemo test", "version": "1"}, "capabilities": {},
    }}

    async def chat():
        async with await anyio.open_process(command) as process:
            await process.stdin.send(json.dumps(request).encode("utf-8") + b"\n")
            response = BufferedByteReceiveStream(process.stdout)
            with anyio.fail_after(45):
                message = json.loads(await response.receive_until(b"\n", 128_000))
            assert message["id"] == 1 and "result" in message
            instance = entry._instance(arguments[-1])
            assert instance is not None and instance.verified("c" * 32)
            await process.stdin.aclose()
            with anyio.fail_after(10):
                assert await process.wait() == 0
            return instance

    try:
        assert portable.main(["panel", "start"]) == 0
        instance = entry._instance(arguments[-1])
        before = anyio.run(chat)
        assert before == instance and before.verified("d" * 32)
        assert portable.main(["panel", "start"]) == 0
        assert entry._instance() == before
    finally:
        entry.run("stop", [], arguments[-1])
