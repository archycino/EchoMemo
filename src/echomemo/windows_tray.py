"""Windows process identity and the native tray entry point."""

import os
from pathlib import Path
import subprocess

from .daemon_control import WorkerProcess


def bundle_entry() -> Path | None:
    root = Path(os.environ.get("ECHOMEMO_BUNDLE_ROOT", ""))
    entry = root / "EchoMemo.exe"
    if os.name == "nt" and root.is_absolute() and entry.is_file():
        return entry
    return None


def current_process() -> WorkerProcess | None:
    if os.name != "nt":
        return None
    from ctypes import POINTER, WinDLL, WinError, byref
    from ctypes.wintypes import BOOL, FILETIME, HANDLE

    kernel = WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = HANDLE
    kernel.GetProcessTimes.argtypes = [HANDLE, *[POINTER(FILETIME)] * 4]
    kernel.GetProcessTimes.restype = BOOL
    created, exited, kernel_time, user_time = (FILETIME() for _ in range(4))
    if not kernel.GetProcessTimes(kernel.GetCurrentProcess(), byref(created), byref(exited),
                                  byref(kernel_time), byref(user_time)):
        raise WinError()
    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
    return WorkerProcess(os.getpid(), str(ticks))


def launch(entry: Path, config: Path, key: str, generation: str, *, startup: bool) -> None:
    from ctypes import WinDLL
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

    kernel = WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.argtypes = [DWORD, BOOL, LPCWSTR]
    kernel.OpenMutexW.restype = HANDLE
    kernel.CloseHandle.argtypes = [HANDLE]
    kernel.CloseHandle.restype = BOOL
    synchronize = 0x00100000
    existing = kernel.OpenMutexW(synchronize, False, f"Local\\EchoMemo.Tray.{key}.{generation}")
    if existing:
        kernel.CloseHandle(existing)
        return
    arguments = [str(entry), "--tray", "--config", str(config), "--generation", generation, "--key", key]
    if startup:
        arguments.append("--default")
    subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)


def retire(key: str, generation: str) -> None:
    if os.name != "nt":
        return
    from ctypes import WinDLL
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

    kernel = WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = [DWORD, BOOL, LPCWSTR]
    kernel.OpenEventW.restype = HANDLE
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = [HANDLE]
    kernel.SetEvent.restype = kernel.CloseHandle.restype = BOOL
    event_modify_state = 0x0002
    event = kernel.OpenEventW(event_modify_state, False, f"Local\\EchoMemo.Tray.Stop.{key}.{generation}")
    if event:
        try:
            kernel.SetEvent(event)
        finally:
            kernel.CloseHandle(event)
