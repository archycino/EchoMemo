"""Exercise the fixed Windows entry with a real CPython and isolated probe module."""

import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from time import monotonic, sleep
import tomllib
from uuid import uuid4

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows entry point")

@pytest.mark.parametrize("suffix", [".zip", ".zip.sha256"])
def test_bundle_refuses_to_replace_existing_output(tmp_path, suffix):
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    existing = tmp_path / f"EchoMemo-{version}-windows-x64-preview{suffix}"
    existing.write_bytes(b"previously verified")
    result = subprocess.run(
        [sys.executable, "-I", str(root / "scripts/build_windows_bundle.py"),
         "--offline", "--output-dir", str(tmp_path)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert result.returncode != 0 and "Choose a new output directory" in result.stderr
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"previously verified"


_PROBE = """
import ctypes
import json
import os
import pathlib
import sys

root = pathlib.Path(os.environ["ECHOMEMO_BUNDLE_ROOT"])
if sys.argv[1:2] == ["__tray"]:
    action = sys.argv[2]
    config = pathlib.Path(sys.argv[sys.argv.index("--config") + 1])
    with config.with_suffix(".calls").open("a", encoding="utf-8") as report:
        print(action, file=report)
    print(json.dumps(json.loads(config.read_text(encoding="utf-8"))[action]))
    raise SystemExit
launch = {
    "bundle": str(root),
    "exe": sys.executable,
    "cwd": os.getcwd(),
    "config": os.environ["ECHOMEMO_CONFIG"],
    "args": sys.argv[1:],
    "isolated": sys.flags.isolated,
    "utf8": sys.flags.utf8_mode,
    "console": bool(ctypes.windll.kernel32.GetConsoleWindow()),
}
if not sys.argv[1:]:
    (root / "desktop.json").write_text(json.dumps(launch), encoding="utf-8")
else:
    launch["stdin"] = sys.stdin.read()
    print(json.dumps(launch, ensure_ascii=False))
    print("试验标准错误", file=sys.stderr)
    raise SystemExit(37)
"""


@pytest.fixture(scope="module")
def windows_entry(tmp_path_factory):
    base = Path(sys.base_prefix)
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not powershell or not all((base / name).is_file() for name in ("python.exe", "pythonw.exe")):
        pytest.skip("PowerShell and the CPython Windows GUI executable are required")

    root = tmp_path_factory.mktemp("windows_entry") / "回声 测试"
    entry = root / "EchoMemo.exe"
    script = Path(__file__).resolve().parents[1] / "scripts" / "build_windows_entry.ps1"
    subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
         "-OutputPath", str(entry)],
        check=True, capture_output=True, timeout=30,
    )

    pointer = root / "deployment" / "current.txt"
    pointer.parent.mkdir()
    runtime = root / "app" / "0.5.4+probe"
    runtime.mkdir(parents=True)
    for file in [base / "python.exe", base / "pythonw.exe", *base.glob("*.dll")]:
        shutil.copyfile(file, runtime / file.name)
    tag = f"{sys.version_info.major}{sys.version_info.minor}"
    paths = [".", str(base / f"python{tag}.zip"), str(base / "Lib"), str(base / "DLLs")]
    (runtime / f"python{tag}._pth").write_text("\n".join(paths) + "\n", encoding="utf-8")
    package = runtime / "echomemo"
    package.mkdir()
    (package / "portable.py").write_text(_PROBE, encoding="utf-8")
    return entry, pointer, runtime


@pytest.fixture
def installed_entry(windows_entry):
    entry, pointer, runtime = windows_entry
    pointer.write_bytes(b"\xef\xbb\xbf" + runtime.name.encode("ascii") + b"\r\n")
    return entry, pointer, runtime


def test_windows_entry_is_gui_with_an_explorer_icon(windows_entry):
    entry, _, _ = windows_entry
    pe = entry.read_bytes()
    pe_header = struct.unpack_from("<I", pe, 0x3C)[0]
    assert pe[pe_header:pe_header + 4] == b"PE\0\0"
    assert struct.unpack_from("<H", pe, pe_header + 24 + 68)[0] == 2

    assert b"PerMonitorV2" in pe

    extract = ctypes.windll.shell32.ExtractIconExW
    extract.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON),
                        ctypes.POINTER(wintypes.HICON), wintypes.UINT]
    extract.restype = wintypes.UINT
    large, small = wintypes.HICON(), wintypes.HICON()
    destroy = ctypes.windll.user32.DestroyIcon
    destroy.argtypes = [wintypes.HICON]
    try:
        assert extract(str(entry), -1, None, None, 0) == 1
        assert extract(str(entry), 0, ctypes.byref(large), ctypes.byref(small), 1) == 2
        assert large.value and small.value
    finally:
        for icon in (large, small):
            if icon.value:
                destroy(icon)


def test_windows_entry_diagnoses_missing_system_runtime(windows_entry, tmp_path):
    entry, _, _ = windows_entry
    # Probe the compiled entry with a stand-in directory. Never alter System32.
    script = """
    $ErrorActionPreference = 'Stop'
    $assembly = [Reflection.Assembly]::LoadFile($env:ENTRY)
    $check = $assembly.GetType('Program').GetMethod('RequireVisualCpp', [Reflection.BindingFlags]'Static, NonPublic')
    try { $check.Invoke($null, @($env:PROBE)) }
    catch { Write-Output $_.Exception.GetBaseException().Message }
    """
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", None):
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=dict(os.environ, ENTRY=str(entry), PROBE=str(tmp_path)),
            check=True, capture_output=True, timeout=15,
        )
        if name is None:
            assert result.stdout == b""
        else:
            assert name.encode() in result.stdout
            assert b"https://aka.ms/vc14/vc_redist.x64.exe" in result.stdout
            (tmp_path / name).touch()


def _probe_environment():
    return dict(os.environ, ECHOMEMO_BUNDLE_ROOT="wrong", ECHOMEMO_CONFIG="另一个 配置.toml")


def test_windows_entry_preserves_arguments_and_three_stdio_pipes(installed_entry, tmp_path):
    entry, _, runtime = installed_entry
    args = ["mcp", "中文 空格", "", 'a"b', 'before\\"after', "C:\\quoted path\\"]
    result = subprocess.run(
        [str(entry), *args], cwd=tmp_path, env=_probe_environment(), input="收到\n",
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == 37
    assert result.stderr == "试验标准错误\n"
    assert json.loads(result.stdout) == {
        "bundle": str(entry.parent),
        "exe": str(runtime / "python.exe"),
        "cwd": str(tmp_path),
        "config": "另一个 配置.toml",
        "args": args,
        "isolated": 1,
        "utf8": 1,
        "console": False,
        "stdin": "收到\n",
    }


def test_windows_entry_with_no_args_uses_silent_pythonw(installed_entry, tmp_path):
    entry, _, runtime = installed_entry
    result = subprocess.run(
        [str(entry)], cwd=tmp_path, env=_probe_environment(),
        capture_output=True, check=True, timeout=15,
    )
    assert result.stdout == result.stderr == b""
    report = json.loads((entry.parent / "desktop.json").read_text(encoding="utf-8"))
    assert report == {
        "bundle": str(entry.parent),
        "exe": str(runtime / "pythonw.exe"),
        "cwd": str(tmp_path),
        "config": "另一个 配置.toml",
        "args": [],
        "isolated": 1,
        "utf8": 1,
        "console": False,
    }


@pytest.mark.parametrize("selection", [
    b"..", b"..\\other", b"/absolute", b"C:\\outside", b"first\nsecond",
    b"first\n\n", b"trailing.", b"CON.md", b"valid-name-but-missing",
])
def test_windows_entry_diagnoses_bad_runtime_selection(windows_entry, selection):
    entry, pointer, _ = windows_entry
    pointer.write_bytes(selection)
    result = subprocess.run(
        [str(entry), "mcp"], capture_output=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert str(entry.parent) in result.stderr
    expected = "runtime is missing" if selection.startswith(b"valid-name") else "version directory name"
    assert expected in result.stderr


@pytest.fixture
def native_tray(installed_entry, tmp_path):
    entry, _, _ = installed_entry
    children = []
    config = tmp_path / "角色 配置.json"
    key = sha256(os.path.normcase(str(config)).encode()).hexdigest()
    generation = uuid4().hex
    identity = f"{key}.{generation}"

    def spawn(args, **options):
        process = subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW, **options)
        children.append(process)
        return process

    def worker():
        process = spawn([sys.executable, "-c", "import time; time.sleep(120)"])
        get_times = ctypes.windll.kernel32.GetProcessTimes
        get_times.argtypes = [wintypes.HANDLE, *(ctypes.POINTER(wintypes.FILETIME),) * 4]
        get_times.restype = wintypes.BOOL
        times = [wintypes.FILETIME() for _ in range(4)]
        assert get_times(int(process._handle), *(ctypes.byref(item) for item in times))
        created = times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
        return process, {"state": "running", "pid": process.pid, "created": str(created)}

    def start(next_generation=generation):
        return spawn(
            [str(entry), "--tray", "--config", str(config), "--generation", next_generation, "--key", key],
            env=_probe_environment(),
        )

    def calls():
        path = config.with_suffix(".calls")
        return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []

    yield config, identity, worker, start, calls

    for child in reversed(children):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def _until(check, timeout=8):
    end = monotonic() + timeout
    while monotonic() < end:
        if value := check():
            return value
        sleep(0.025)
    pytest.fail("Timed out waiting for the Windows tray")


def _tray_window(identity):
    find = ctypes.windll.user32.FindWindowW
    find.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    find.restype = wintypes.HWND
    return find(None, f"EchoMemo.Tray.{identity}")


def _signal_tray_stop(identity):
    kernel = ctypes.windll.kernel32
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    event = kernel.OpenEventW(2, False, rf"Local\EchoMemo.Tray.Stop.{identity}")
    assert event
    try:
        assert kernel.SetEvent(event)
    finally:
        kernel.CloseHandle(event)


def test_native_tray_is_singleton_and_recovers_after_worker_exit(native_tray):
    config, identity, worker, start, calls = native_tray
    first, running = worker()
    second, recovered = worker()
    config.write_text(json.dumps({"status": running, "recover": recovered}), encoding="utf-8")
    tray = start()
    _until(lambda: calls() == ["status"])
    assert _tray_window(identity)
    duplicate = start()
    assert duplicate.wait(timeout=5) == 0
    sleep(1.2)
    assert tray.poll() is None
    assert calls() == ["status"]

    first.kill()
    first.wait(timeout=5)
    _until(lambda: calls() == ["status", "recover"])
    sleep(1.2)
    assert tray.poll() is None
    assert calls() == ["status", "recover"]

    config.write_text(json.dumps({"status": recovered}), encoding="utf-8")
    next_generation = uuid4().hex
    next_identity = identity.split(".")[0] + "." + next_generation
    replacement = start(next_generation)
    sleep(0.4)
    assert not _tray_window(next_identity)
    _signal_tray_stop(identity)
    assert tray.wait(timeout=5) == 0
    _until(lambda: calls() == ["status", "recover", "status"])
    assert _tray_window(next_identity)
    _signal_tray_stop(next_identity)
    assert replacement.wait(timeout=5) == 0
    assert second.poll() is None


def test_native_tray_does_not_retry_during_session_end(native_tray):
    config, identity, worker, start, calls = native_tray
    process, running = worker()
    config.write_text(json.dumps({"status": running}), encoding="utf-8")
    tray = start()
    _until(lambda: calls() == ["status"])
    window = _until(lambda: _tray_window(identity))
    send = ctypes.windll.user32.SendMessageW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    send.restype = ctypes.c_ssize_t
    assert send(window, 0x0011, 0, 0) == 1  # WM_QUERYENDSESSION
    process.kill()
    process.wait(timeout=5)
    sleep(1.2)
    assert calls() == ["status"]
    send(window, 0x0016, 1, 0)  # WM_ENDSESSION
    assert tray.wait(timeout=5) == 0


def test_native_tray_ignores_single_click_opens_once_on_double_and_owns_right_menu(native_tray):
    config, identity, worker, start, calls = native_tray
    _, running = worker()
    config.write_text(json.dumps({"status": running, "open": running}), encoding="utf-8")
    tray = start()
    _until(lambda: calls() == ["status"])
    session = _until(lambda: _tray_window(identity))

    # Send shell callbacks only to this isolated WinForms tray, without moving the mouse.
    user = ctypes.WinDLL("user32")
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.EnumThreadWindows.argtypes = [wintypes.DWORD, callback, wintypes.LPARAM]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetWindow.restype = wintypes.HWND
    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    thread = user.GetWindowThreadProcessId(session, None)

    def windows():
        handles = []
        user.EnumThreadWindows(thread, callback(lambda hwnd, _: handles.append(hwnd) or True), 0)
        return handles

    def window_class(hwnd):
        name = ctypes.create_unicode_buffer(256)
        user.GetClassNameW(hwnd, name, len(name))
        return name.value

    # Before any popup, the two NativeWindows are SessionWindow and NotifyIcon.
    icon = _until(lambda: next((hwnd for hwnd in windows()
                                if hwnd != session and window_class(hwnd) == window_class(session)), None))

    def click(*messages):
        for message in messages:
            user.SendMessageW(icon, 0x800, 1, message)  # .NET Framework NotifyIcon.WM_TRAYMOUSEMESSAGE

    left_down, left_up, left_double = 0x201, 0x202, 0x203
    right_down, right_up = 0x204, 0x205
    delay = user.GetDoubleClickTime() / 1000 + 0.15
    click(left_down, left_up)
    sleep(delay)
    assert not any(map(user.IsWindowVisible, windows()))
    assert calls() == ["status"]

    click(left_down, left_up, left_double, left_up)
    _until(lambda: "open" in calls())
    sleep(delay)
    assert not any(map(user.IsWindowVisible, windows()))
    assert calls() == ["status", "open"]

    click(right_down, right_up)
    _until(lambda: calls() == ["status", "open", "status"])
    menu, = filter(user.IsWindowVisible, windows())
    assert user.GetWindow(menu, 4) == icon  # GW_OWNER, not a standalone taskbar window
    _signal_tray_stop(identity)
    assert tray.wait(timeout=5) == 0


def test_native_menu_keeps_its_width_when_connections_arrive(tmp_path):
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET"
    compiler = next((path for arch in ("Framework64", "Framework")
                     if (path := framework / arch / "v4.0.30319" / "csc.exe").is_file()), None)
    if compiler is None:
        pytest.skip("The Windows .NET Framework C# compiler is required")
    tests = Path(__file__).resolve().parent
    sources = tests.parent / "scripts" / "windows_entry"
    probe = tmp_path / "TrayMenuProbe.exe"
    subprocess.run([
        str(compiler), "/nologo", "/codepage:65001", "/main:TrayMenuProbe",
        "/reference:System.Drawing.dll", "/reference:System.Windows.Forms.dll",
        "/reference:System.Runtime.Serialization.dll", f"/win32manifest:{sources / 'EchoMemo.manifest'}",
        f"/out:{probe}", str(tests / "windows" / "TrayMenuProbe.cs"), *map(str, sources.glob("*.cs")),
    ], check=True, timeout=40)
    subprocess.run([str(probe)], check=True, timeout=20)
