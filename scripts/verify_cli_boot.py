"""Measure clocked CLI boot and daemon access without printing candidate memories."""

import argparse
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import platform
from shutil import which
from socket import socket
import sqlite3
from statistics import median
import subprocess
import sys
import tempfile
from time import monotonic, perf_counter_ns, sleep

from echomemo.config import load_config
from echomemo.daemon import DaemonClient, DaemonUnavailable, _PREFIX
from echomemo.modules import ModuleRegistry

from benchmark_support import MODULES, candidate_manifest, disposable_environment, prepare_candidate


def summarize(timings):
    ordered = sorted(timings)
    return {"samples": len(ordered), "p50_ms": round(median(ordered), 3),
            "p95_ms": round(ordered[ceil(0.95 * len(ordered)) - 1], 3)}


def measure(action):
    begin = perf_counter_ns()
    result = action()
    return result, (perf_counter_ns() - begin) / 1_000_000


def run(stage: Path, samples: int) -> dict:
    manifest, entries = candidate_manifest(stage)
    with tempfile.TemporaryDirectory(prefix="echomemo-cli-boot-") as directory:
        root = Path(directory)
        env = disposable_environment(root)
        with socket() as ephemeral:
            ephemeral.bind(("127.0.0.1", 0))
            port = ephemeral.getsockname()[1]
        path = prepare_candidate(stage, root, port=port)
        config = load_config(path, use_environment=False)
        modules = ModuleRegistry.load(MODULES)
        cli = which("echomemo")
        if not cli:
            raise RuntimeError("Install EchoMemo first so its CLI executable is available")
        options = ["--config", str(path), "--modules", str(MODULES)]

        def invoke(command):
            return subprocess.run(command, env=env, cwd=root, check=True, capture_output=True, timeout=30).stdout

        offline_command = [cli, "boot", *options, "--offline"]
        cold, cold_ms = measure(lambda: invoke(offline_command))
        if not cold.startswith(b"<inner_memory>\n") or not cold.endswith(b"\n</inner_memory>\n"):
            raise RuntimeError("CLI did not emit pure UTF-8 boot text")

        def sample(command):
            timings = []
            for _ in range(samples):
                text, elapsed = measure(lambda: invoke(command))
                if text != cold:
                    raise RuntimeError("CLI output changed between equivalent boot requests")
                timings.append(elapsed)
            return summarize(timings)

        empty = summarize([measure(lambda: invoke([sys.executable, "-S", "-c", "pass"]))[1] for _ in range(samples)])
        offline = sample(offline_command)
        logs = root / "daemon.log"
        with logs.open("wb") as stream, subprocess.Popen(
            [cli, "serve", *options], env=env, cwd=root, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as daemon:
            try:
                with DaemonClient(config, modules) as client:
                    deadline = monotonic() + 20
                    while monotonic() < deadline and daemon.poll() is None:
                        try:
                            client.call("memory_boot", {})
                            break
                        except DaemonUnavailable:
                            sleep(0.10)
                    else:
                        raise RuntimeError(f"The isolated daemon did not start: {logs.read_text(errors='replace')}")

                    calls = []
                    for _ in range(samples):
                        text, elapsed = measure(lambda: client.call("memory_boot", {}))
                        if text.encode("utf-8") + b"\n" != cold:
                            raise RuntimeError("The daemon and standalone CLI boot results differ")
                        calls.append(elapsed)
                    daemon_hot = summarize(calls)
                forwarded_success = f'POST {_PREFIX}/call HTTP/1.1" 200 OK'
                previous = logs.read_text(encoding="utf-8", errors="replace").count(forwarded_success)
                forwarded_cli = sample([cli, "boot", *options])
                published = logs.read_text(encoding="utf-8", errors="replace").count(forwarded_success) - previous
                if published != samples:
                    raise RuntimeError("Some forwarded CLI samples did not use the running daemon")
            finally:
                if daemon.poll() is None:
                    daemon.terminate()
                try:
                    daemon.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    daemon.kill()
                    daemon.wait(timeout=5)

        return {
            "platform": platform.platform(), "processor": platform.processor(), "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version, "candidate_manifest_sha256": sha256(manifest).hexdigest(),
            "candidate_nodes": len(entries), "index_bytes": (root / ".data" / "index.sqlite").stat().st_size,
            "boot_sha256": sha256(cold).hexdigest(), "cold_cli_ms": round(cold_ms, 3), "empty_python": empty,
            "warm_offline_cli": offline, "warm_daemon_http": daemon_hot, "warm_forwarded_cli": forwarded_cli,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("--samples", type=int, default=30)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    print(json.dumps(run(args.stage.resolve(), args.samples), indent=2))
