"""Use Windows Shell shortcuts in a disposable directory."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Startup shortcuts")

_PROGRAM = """
using System;

internal static class Probe
{
    [STAThread]
    private static void Main(string[] args)
    {
        var startup = new StartupShortcut(args[0], args[1]);
        bool enabled = args[2] == "status" ? startup.IsEnabled() : startup.SetEnabled(args[2] == "on");
        Console.WriteLine(enabled ? "true" : "false");
    }
}
"""

_WRITE_LINK = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:PROBE_LINK)
$link.TargetPath = $env:PROBE_TARGET
$link.Arguments = $env:PROBE_ARGS
$link.Save()
"""

_READ_LINK = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:PROBE_LINK)
@{target = $link.TargetPath; arguments = $link.Arguments; directory = $link.WorkingDirectory} | ConvertTo-Json -Compress
"""


@pytest.fixture(scope="module")
def startup_probe(tmp_path_factory):
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET"
    for architecture in ("Framework64", "Framework"):
        compiler = framework / architecture / "v4.0.30319" / "csc.exe"
        if compiler.is_file():
            break
    else:
        pytest.skip(".NET Framework 4.x C# compiler is required")
    root = tmp_path_factory.mktemp("startup_probe")
    source = root / "Probe.cs"
    source.write_text(_PROGRAM, encoding="utf-8")
    exe = root / "Probe.exe"
    implementation = Path(__file__).resolve().parents[1] / "scripts/windows_entry/StartupShortcut.cs"
    subprocess.run([str(compiler), "/nologo", "/warnaserror+", "/checked+", f"/out:{exe}",
                    str(source), str(implementation)], check=True, timeout=30)
    return exe


def _run(probe, executable, directory, command):
    result = subprocess.run([str(probe), str(executable), str(directory), command],
                            check=True, capture_output=True, encoding="utf-8", timeout=15)
    assert not result.stderr
    return json.loads(result.stdout)


def _powershell(script, path, **environment):
    shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if shell is None:
        pytest.skip("PowerShell is required to create independent Windows shortcuts")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                            env=dict(os.environ, PROBE_LINK=str(path), **environment),
                            check=True, capture_output=True, encoding="utf-8", timeout=15)
    return result.stdout


def _link(path, target, arguments):
    _powershell(_WRITE_LINK, path, PROBE_TARGET=str(target), PROBE_ARGS=arguments)
    return path.read_bytes()


def _installation(tmp_path, name):
    executable = tmp_path / name / "EchoMemo.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"No executable runs in this test")
    return executable


def test_login_shortcut_is_silent_and_tracks_actual_registration(startup_probe, tmp_path):
    executable = _installation(tmp_path, "程序 有空格")
    directory = tmp_path / "Startup"
    link = directory / "EchoMemo.lnk"
    assert _run(startup_probe, executable, directory, "status") is False
    assert not directory.exists()
    assert _run(startup_probe, executable, directory, "on") is True
    assert list(directory.iterdir()) == [link]
    assert json.loads(_powershell(_READ_LINK, link)) == {
        "target": str(executable), "arguments": "panel start", "directory": str(executable.parent),
    }
    previous = link.read_bytes()
    assert _run(startup_probe, executable, directory, "on") is True
    assert link.read_bytes() == previous
    link.unlink()
    assert _run(startup_probe, executable, directory, "status") is False
    assert _run(startup_probe, executable, directory, "on") is True
    assert _run(startup_probe, executable, directory, "off") is False
    assert _run(startup_probe, executable, directory, "off") is False
    assert list(directory.iterdir()) == []


def test_preserves_other_installations_and_explicit_roles(startup_probe, tmp_path):
    executable = _installation(tmp_path, "Main")
    other = _installation(tmp_path, "Alternate")
    directory = tmp_path / "Startup"
    directory.mkdir()
    preserved = {
        "EchoMemo.lnk": _link(directory / "EchoMemo.lnk", other, "panel start"),
        "Extra.lnk": _link(directory / "Extra.lnk", executable, 'panel start --config "D:\\Extra\\config.toml"'),
        "Open.lnk": _link(directory / "Open.lnk", executable, "panel open"),
    }
    assert _run(startup_probe, executable, directory, "status") is False
    assert _run(startup_probe, executable, directory, "on") is True
    assert (directory / "EchoMemo (2).lnk").is_file()
    assert _run(startup_probe, executable, directory, "off") is False
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == preserved


def test_reuses_and_removes_legacy_shortcuts(startup_probe, tmp_path):
    executable = _installation(tmp_path, "Main")
    directory = tmp_path / "Startup"
    directory.mkdir()
    legacy = directory / "EchoMemo.lnk"
    renamed = directory / "Old startup entry.lnk"
    expected = _link(legacy, executable, "panel start")
    assert _run(startup_probe, executable, directory, "status") is True
    assert _run(startup_probe, executable, directory, "on") is True
    assert legacy.read_bytes() == expected
    assert list(directory.iterdir()) == [legacy]
    _link(renamed, executable, '"panel"  "start"')
    assert _run(startup_probe, executable, directory, "off") is False
    assert list(directory.iterdir()) == []
