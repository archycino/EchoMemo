"""Run the developer entry from outside a checkout, using an isolated editable install."""

import json
from pathlib import Path
import subprocess
import sys
import venv

import pytest


PROBE = """
from pathlib import Path
import json, os, sys

assert 'ECHOMEMO_RELEASE' not in os.environ
root = Path(os.environ['ECHOMEMO_BUNDLE_ROOT'])
report = [sys.executable, sys.flags.isolated, sys.argv[1:], 'original']
(root / 'launch.json').write_text(json.dumps(report), encoding='utf8')
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop entry")
def test_source_entry_uses_current_checkout(tmp_path, monkeypatch):
    # Even inheriting the release environment must leave a source launch ineligible.
    monkeypatch.setenv("ECHOMEMO_RELEASE", "windows-x64")
    root = tmp_path / "源码 测试" / "Program"
    entry = root / "EchoMemo.exe"
    script = Path(__file__).resolve().parents[1] / "scripts/build_windows_entry.ps1"
    build = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
             "-FromSource", "-OutputPath", str(entry)]
    env = root / ".venv"
    venv.EnvBuilder().create(env)
    editable = env / "Lib/site-packages/checkout.pth"
    for directory in ("src", "other"):
        package = root / directory / "echomemo"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "portable.py").write_text(PROBE, encoding="utf8")

    editable.write_text("../../../other\n", encoding="ascii")
    rejected = subprocess.run(build, capture_output=True, timeout=30)
    assert rejected.returncode != 0 and b"uv sync" in rejected.stderr and not entry.exists()
    editable.write_text("../../../src\n", encoding="ascii")
    subprocess.run(build, capture_output=True, check=True, timeout=30)

    def launch(*args):
        subprocess.run([str(entry), *args], cwd=tmp_path, capture_output=True, check=True, timeout=20)
        return json.loads((root / "launch.json").read_bytes())

    assert launch() == [str(env / "Scripts/pythonw.exe"), 1, [], "original"]
    # Edits must take effect on the next launch without a new EXE.
    module = root / "src/echomemo/portable.py"
    module.write_text(PROBE.replace("original", "updated"), encoding="utf8")
    assert launch("doctor") == [str(env / "Scripts/python.exe"), 1, ["doctor"], "updated"]
