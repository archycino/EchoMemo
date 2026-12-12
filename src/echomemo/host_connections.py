"""Track live stdio clients in the daemon process."""

from dataclasses import dataclass
from hashlib import sha256
from threading import Lock
from time import monotonic
from uuid import uuid4


HEARTBEAT_SECONDS = 5
LEASE_SECONDS = 20


@dataclass
class _Host:
    library: str
    fingerprint: str
    role: str
    name: str
    version: str
    expires: float


def _label(value: str, limit: int) -> str:
    return "".join(character for character in value[:limit] if character.isprintable()).strip()


class HostConnections:
    def __init__(self):
        self._hosts: dict[str, _Host] = {}
        self._lock = Lock()

    def _expire(self, now: float) -> None:
        for key in [key for key, host in self._hosts.items() if host.expires <= now]:
            del self._hosts[key]

    def open(self, library: str, fingerprint: str, role: str, name: str, version: str) -> str:
        key = uuid4().hex
        with self._lock:
            now = monotonic()
            self._expire(now)
            self._hosts[key] = _Host(library, fingerprint, role, _label(name, 128) or "未知宿主",
                                     _label(version, 64), now + LEASE_SECONDS)
        return key

    def check(self, key: str, library: str, fingerprint: str, action: str = "call") -> bool:
        with self._lock:
            now = monotonic()
            self._expire(now)
            host = self._hosts.get(key)
            if host is None or (host.library, host.fingerprint) != (library, fingerprint):
                return False
            if action == "close":
                del self._hosts[key]
            else:
                host.expires = now + LEASE_SECONDS
            return True

    def expire(self) -> None:
        with self._lock:
            self._expire(monotonic())

    def snapshot(self) -> dict:
        with self._lock:
            self._expire(monotonic())
            return {"hosts": [{"id": sha256(key.encode("ascii")).hexdigest()[:32],
                               "name": host.name, "version": host.version, "role": host.role}
                              for key, host in self._hosts.items()]}
