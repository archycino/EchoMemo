"""Loopback readiness and authenticated shutdown for the local launcher."""

from base64 import b64decode, b64encode
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
import hmac
from importlib.metadata import PackageNotFoundError, version
from ipaddress import ip_address
import json
from pathlib import Path
import re
import tomllib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI


PROTOCOL = 10
CONTROL = "/_echomemo/local"
CHALLENGE = "X-EchoMemo-Challenge"
PROOF = "X-EchoMemo-Proof"


def package_version() -> str:
    try:
        return version("echomemo")
    except PackageNotFoundError:
        manifest = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if manifest.is_file():
            project = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]
            if project["name"] == "echomemo":
                return project["version"]
        raise


def signature(secret: str, action: str, challenge: str) -> str:
    return hmac.digest(bytes.fromhex(secret), f"{action}:{challenge}".encode("ascii"), "sha256").hex()


def _read_proof(secret: str, action: str, payload: str, challenge: str) -> str:
    return signature(secret, f"{action}-reply:{payload}", challenge)


def read_payload(reply: dict, secret: str, action: str, challenge: str) -> dict | None:
    payload, proof = reply.get("payload"), reply.get("proof")
    if (not isinstance(payload, str) or not payload.isascii() or not isinstance(proof, str)
            or not re.fullmatch(r"[0-9a-f]{64}", proof)
            or not hmac.compare_digest(proof, _read_proof(secret, action, payload, challenge))):
        return None
    try:
        result = json.loads(b64decode(payload, validate=True))
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def group_hosts(hosts: list[dict], role_names: dict[str, str]) -> list[dict]:
    counts = Counter((host["name"], host["version"], host["role"]) for host in hosts)
    return [{"name": name, "version": version, "role_key": role, "role_name": role_names.get(role, role),
             "count": count} for (name, version, role), count in counts.items()]


@dataclass(frozen=True)
class WorkerProcess:
    pid: int
    created: str

    def sign(self, secret: str, challenge: str) -> str:
        return signature(secret, f"process:{self.pid}:{self.created}", challenge)

    @classmethod
    def from_payload(cls, payload: dict) -> "WorkerProcess | None":
        pid, created = payload.get("pid"), payload.get("created")
        if (type(pid) is not int or not 1 <= pid < 2**32
                or not isinstance(created, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", created)
                or int(created) >= 2**63):
            return None
        return cls(pid, created)

    @classmethod
    def from_reply(cls, reply: dict, secret: str, challenge: str) -> "WorkerProcess | None":
        process = cls.from_payload(reply)
        proof = reply.get("process_proof")
        if process is None or not isinstance(proof, str) or not re.fullmatch(r"[0-9a-f]{64}", proof):
            return None
        return process if hmac.compare_digest(proof, process.sign(secret, challenge)) else None


@dataclass(frozen=True)
class Control:
    secret: str
    stop: Callable[[], None]
    process: WorkerProcess | None = None


def install(app: "FastAPI", routes, control: Control | None, *, connections) -> None:
    from fastapi import Request, Response
    from .errors import WriteError
    from .roles import checked_settings

    running_version = package_version()

    def local(request: Request) -> bool:
        # These are CLI requests, never browser requests. Require a numeric
        # loopback Host so a DNS name cannot turn this into a browser endpoint.
        if "origin" in request.headers:
            return False
        try:
            return ip_address(request.url.hostname).is_loopback
        except ValueError:
            return False

    def settings(selected, *, listing=False):
        bindings = {}
        for library, slot in selected:
            try:
                if listing:
                    _, bindings[library] = slot.listing()
                else:
                    _, _, bindings[library] = checked_settings(slot.config, library, slot.module_path)
            except WriteError:
                bindings[library] = None
        return {"protocol": PROTOCOL, "version": running_version, "bindings": bindings}

    def signed_open(challenge: str):
        # Opening the managed entry never waits for unrelated sibling databases.
        payload = settings(routes.initial.items())
        if control.process is not None:
            payload.update(pid=control.process.pid, created=control.process.created)
        encoded = b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
        return {"payload": encoded, "proof": _read_proof(control.secret, "open", encoded, challenge)}

    @app.post(CONTROL + "/status", include_in_schema=False)
    def status(request: Request):
        if not local(request):
            return Response(status_code=403)
        routes.refresh()
        return settings(routes.snapshot(), listing=True)

    @app.post(CONTROL + "/control", include_in_schema=False)
    def manage(request: Request):
        challenge = request.headers.get(CHALLENGE, "")
        if not local(request) or control is None or not re.fullmatch(r"[a-f0-9]{32}", challenge):
            return Response(status_code=403)
        proof = request.headers.get(PROOF)
        details = False
        if proof is not None:
            if not re.fullmatch(r"[a-f0-9]{64}", proof):
                return Response(status_code=403)
            if hmac.compare_digest(proof, signature(control.secret, "stop", challenge)):
                control.stop()
                return {"proof": signature(control.secret, "stopping", challenge)}
            if hmac.compare_digest(proof, signature(control.secret, "open", challenge)):
                return signed_open(challenge)
            details = hmac.compare_digest(proof, signature(control.secret, "details", challenge))
            if not details:
                return Response(status_code=403)

        # A launcher can verify us before making any shutdown request.
        reply = {"proof": signature(control.secret, "identity", challenge)}
        if control.process is not None:
            process = control.process
            reply.update(pid=process.pid, created=process.created,
                         process_proof=process.sign(control.secret, challenge))
        if details:
            reply.update(connections())
        return reply
