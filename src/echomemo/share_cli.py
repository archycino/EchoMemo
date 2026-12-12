"""Local operator interface for role-to-role sharing grants."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from typing import TextIO

from .config import ConfigError
from .errors import IndexErrorState, WriteError
from .recovery import LibraryStateError


def add_share_command(command: argparse.ArgumentParser) -> None:
    command.add_argument("--home", type=Path, required=True, help="runtime root containing profiles/")
    command.set_defaults(handler=_run)
    commands = command.add_subparsers(dest="share_command", required=True)
    commands.add_parser("list", help="list stored grants and the ledger version as JSON")
    effective = commands.add_parser("effective", help="show effective nodes, overlaps and suspended grants")
    preview = commands.add_parser("preview", help="review the exact Markdown and impact before granting access")
    grant = commands.add_parser("grant", help="confirm and save a reviewed grant")
    revoke = commands.add_parser("revoke", help="remove one grant by ID")
    reset = commands.add_parser("reset", help="remove all grants for this runtime root")
    export = commands.add_parser("export", help="write a copy of the ledger for review")

    for parser in (effective, preview, grant):
        parser.add_argument("--owner", required=True, help="name of the source role under profiles/")
        parser.add_argument("--recipient", required=True, help="name of the receiving role under profiles/")
    for parser in (preview, grant):
        parser.add_argument("--scope", required=True, choices=("library", "topic", "detail"))
        parser.add_argument("--node-id", default="", help="required for topic and detail scopes")
    for parser in (grant, revoke, reset):
        parser.add_argument("--expected", required=True, metavar="VERSION", help="current ledger version from the JSON output")
    grant.add_argument("--preview-token", required=True, metavar="TOKEN", help="token from the reviewed preview")
    grant.add_argument("--yes", action="store_true", help="confirm the reviewed Markdown and sharing scope")
    revoke.add_argument("--grant-id", required=True, help="ID of the stored grant")
    reset.add_argument("--yes", action="store_true", help="confirm revocation of all grants for this runtime root")
    export.add_argument("--output", type=Path, required=True, help="destination file for the ledger export")


def _emit_json(payload: dict, stream: TextIO) -> None:
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    if hasattr(stream, "buffer"):
        stream.buffer.write(line.encode("utf-8"))
    else:
        stream.write(line)


def _run(args: argparse.Namespace) -> int:
    from .sharing import Sharing

    try:
        action = args.share_command
        if action in {"grant", "reset"} and not args.yes:
            raise WriteError("confirmation_required", f"Confirm with --yes to {action} access.")
        sharing = Sharing(args.home)
        match action:
            case "list":
                result = sharing.list_grants()
            case "effective":
                result = sharing.effective(args.owner, args.recipient)
            case "preview":
                result = sharing.preview(args.owner, args.recipient, args.scope, args.node_id)
            case "grant":
                result = sharing.grant(
                    args.owner, args.recipient, args.scope, args.node_id,
                    expected=args.expected, preview_token=args.preview_token,
                )
            case "revoke":
                result = sharing.revoke(args.grant_id, expected=args.expected)
            case "reset":
                result = sharing.reset(expected=args.expected)
            case "export":
                result = sharing.export(args.output)
    except WriteError as error:
        _emit_json(error.as_dict(), sys.stderr)
        return 1
    except (ConfigError, IndexErrorState, LibraryStateError, OSError, sqlite3.Error, ValueError) as error:
        _emit_json({"ok": False, "code": "sharing_unavailable", "message": str(error)}, sys.stderr)
        return 1
    _emit_json(result, sys.stdout)
    return 0
