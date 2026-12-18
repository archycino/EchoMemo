"""Only the managed default Windows release may offer and activate updates."""

import json
import os
from pathlib import Path
from secrets import token_hex
import subprocess
import sys
from threading import Lock
import time

import anyio
from pydantic import BaseModel, ConfigDict, Field

from .atomic import replacement
from .daemon_control import WorkerProcess
from .recovery import file_lock
from .release import DIGEST
from .updates import FullPackageRequired, Installation, check, installed, prepare


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=DIGEST)


def _record(install, job, phase, message):
    data = {"job": job, "phase": phase, "message": message, "time": time.time()}
    with replacement(install.deployment / "update.json", json.dumps(data).encode()):
        pass
    return data


def _status(install):
    try:
        state = json.loads((install.deployment / "update.json").read_bytes())
        if not isinstance(state, dict) or not isinstance(state.get("time"), (int, float)):
            return {}
        if state.get("phase") in ("preparing", "switching") and time.time() - state["time"] > 30:
            try:
                with file_lock(install.deployment / "update.lock", timeout=0):
                    return {"phase": "error", "message": "上次更新中断，请重新检查。"}
            except TimeoutError:
                pass
        return state
    except (OSError, ValueError):
        return {}


def _binding(config):
    from .portable import _startup_binding

    binding = _startup_binding()
    if not binding or binding[0] != config:
        raise ValueError("默认角色已变化，请从默认入口重新启动。")
    return binding


def _schedule(install, worker, key):
    install.require_current()
    with file_lock(install.deployment / "update.lock", timeout=0):
        state = _status(install)
        if state.get("phase") in ("preparing", "switching") and time.time() - state["time"] <= 30:
            raise ValueError("已有更新任务，请稍候。")
        job = token_hex(16)
        status = _record(install, job, "preparing", "正在核对本机文件并准备独立的运行目录。")
        try:
            subprocess.Popen(
                [sys.executable, "-I", "-B", "-X", "utf8", "-m", "echomemo.update_control",
                 job, key, str(worker.pid), worker.created],
                cwd=install.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        except OSError:
            _record(install, job, "error", "无法启动更新程序。")
            raise
        return status


def attach(panel, managed):
    """Register local APIs and return a startup task only for a verified default release."""
    from fastapi.responses import JSONResponse

    install = installed() if managed else None
    if install:
        try:
            _binding(managed[0])
        except ValueError:
            install = None

    # Shared by all windows of this daemon. Publish whole snapshots, never a partial result.
    discovery = {"checking": True} if install else {}

    @panel.post("/update/status")
    def status():
        if not install:
            return {"enabled": False}
        return {"enabled": True, "current": install.release.version, **discovery, **_status(install)}

    if not install:
        return

    checking = Lock()

    def refresh():
        nonlocal discovery
        if not checking.acquire(blocking=False):
            raise ValueError("正在检查更新，请稍候。")
        try:
            discovery = {"checking": True}
            _binding(managed[0])
            try:
                item = check(install)
                result = {"version": item.version, "notes": item.notes, "key": item.key} if item else {}
            except FullPackageRequired as exc:
                result = {"version": exc.release.version, "notes": exc.release.notes, "fullPackage": str(exc)}
            discovery = {"candidate": result} if result else {"checked": True}
            return result
        finally:
            if discovery.get("checking"):
                discovery = {}
            checking.release()

    async def startup_check():
        # A slow/offline remote must never hold up opening or closing the local workbench.
        try:
            await anyio.to_thread.run_sync(refresh, abandon_on_cancel=True)
        except Exception:
            pass  # A manual retry can report the problem in the update page.

    @panel.post("/update/check")
    def available():
        try:
            return refresh()
        except (OSError, ValueError) as error:
            return JSONResponse({"message": str(error)}, 409)

    @panel.post("/update/apply")
    def apply(confirmation: Confirmation):
        try:
            _binding(managed[0])
            return _schedule(install, managed[1], confirmation.key)
        except (OSError, TimeoutError, ValueError):
            return JSONResponse({"message": "暂时无法启动更新，请确认版本、安装目录写入权限和更新状态。"}, 409)

    return startup_check


def _start(root: Path):
    result = subprocess.run([str(root / "EchoMemo.exe"), "panel", "start"], cwd=root, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=100, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError("后台启动失败。")


def _point(path: Path, version: str, expected: str):
    with replacement(path, (version + "\n").encode("ascii")):
        if path.read_text("ascii").strip() != expected:
            raise ValueError("运行版本已变化，请核对安装目录。")


def activate(install: Installation, version: str, worker: WorkerProcess, binding):
    from .launcher import _Launcher

    launcher = _Launcher(binding[0])
    pointer = install.deployment / "current.txt"
    old = install.release.version
    with file_lock(install.deployment / "default.lock"):
        install.require_current()
        if _binding(binding[0]) != binding:
            raise ValueError("角色绑定已变化，已取消本次切换。")
        launcher.stop_for_update(binding[1], worker)
        switched = False
        try:
            _point(pointer, version, old)
            switched = True
            _start(install.root)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            try:
                if switched:
                    _point(pointer, old, version)
                if pointer.read_text("ascii").strip() == old:
                    _start(install.root)
                else:
                    raise ValueError
            except (OSError, ValueError, subprocess.SubprocessError) as recovery_error:
                raise ValueError("后台未能恢复，请核对 current.txt 和后台日志。") from recovery_error
            raise ValueError("切换失败，已恢复原程序和后台。") from error


def run(job: str, key: str, worker: WorkerProcess) -> int:
    from .portable import _startup_binding

    install = installed()
    if not install:
        return 1
    with file_lock(install.deployment / "update.lock", timeout=10):
        state = _status(install)
        if state.get("job") != job or state.get("phase") != "preparing":
            return 1
        try:
            binding = _startup_binding()
            if not binding:
                raise ValueError("未找到默认角色，已取消本次更新。")
            target = check(install)
            if not target or target.key != key:
                raise ValueError("发行内容已变化，请重新检查后确认。")
            prepare(install, target, progress=lambda message: _record(install, job, "preparing", message))
            _record(install, job, "switching", "新版已核对，正在重新启动后台。")
            activate(install, target.version, worker, binding)
        except Exception as error:
            message = str(error) if type(error) is ValueError else "更新未完成，请核对安装目录、磁盘空间和后台状态。"
            _record(install, job, "error", message)
            return 1
        _record(install, job, "done", f"已更新至 {target.version}。请重新连接聊天软件。")
        return 0


if __name__ == "__main__":
    job, key, pid, created = sys.argv[1:]
    raise SystemExit(run(job, key, WorkerProcess(int(pid), created)))
