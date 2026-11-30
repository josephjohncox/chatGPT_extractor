"""Continuity CLI and read-only Model Context Protocol server."""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from chatgpt_client import ExportError
from continuity_archive import Archive, prepare
from continuity_desktop import Desktop, apply, inventory
from continuity_knowledge import lookup
from continuity_verify import verify_destination
from export_io import write_json_file
from openwebui_import import read_json


def tools_for(archive):
    return {
        "search_conversations": (
            "Search all exported message nodes with SQLite FTS5",
            {"query": "string"},
            archive.search,
        ),
        "get_conversation": (
            "Read the original conversation including every node and edge",
            {"conversation_id": "string"},
            archive.get,
        ),
        "recall": (
            "Return matching saved memories and dated source passages",
            {"topic": "string"},
            lambda topic: {
                "memories": [
                    m for m in archive.context["memories"] if topic.casefold() in m.casefold()
                ],
                "evidence": lookup(archive, topic=topic),
            },
        ),
        "get_decisions": (
            "Find explicit decision passages for a project ID",
            {"project": "string"},
            lambda project: lookup(archive, kind="decision", project=project),
        ),
        "get_preferences": (
            "Read custom instructions and explicit preference passages",
            {},
            lambda: {
                "instructions": archive.context["instructions"],
                "evidence": lookup(archive, kind="preference"),
            },
        ),
        "get_project_context": (
            "List a project's original chats, branches, files, and dates",
            {"project": "string"},
            lambda project: [
                c
                for c in archive.plan["conversations"]
                if c["project"] and c["project"][0] == project
            ],
        ),
        "get_open_threads": (
            "Find historically marked open questions and follow-ups; current status unknown",
            {},
            lambda: lookup(archive, kind="open_thread"),
        ),
        "get_reading_history": (
            "Find reading references in historical user messages",
            {},
            lambda: lookup(archive, kind="reading"),
        ),
        "knowledge_as_of": (
            "Return dated evidence observed through a Unix or ISO timestamp",
            {"at": "string"},
            lambda at: lookup(archive, at=at),
        ),
        "get_artifact": (
            "Read a 64 KiB chunk of an archived artifact with checksum and next offset",
            {"artifact_id": "string", "offset": "integer"},
            archive.artifact,
        ),
        "list_projects": (
            "List original project identities and names",
            {},
            lambda: sorted(
                {tuple(c["project"]) for c in archive.plan["conversations"] if c["project"]}
            ),
        ),
        "list_artifacts": (
            "List available local files with SHA-256 checksums",
            {},
            lambda: archive.plan["assets"],
        ),
        "get_context": (
            "Read exported memories and custom instructions",
            {},
            lambda: archive.context,
        ),
        "get_node": (
            "Read one original node, including metadata and historical activity",
            {"conversation_id": "string", "node_id": "string"},
            lambda conversation_id, node_id: archive.get(conversation_id)["mapping"][node_id],
        ),
    }


def serve(archive):
    tools = tools_for(archive)
    for line in sys.stdin:
        result: dict[str, Any]
        response: dict[str, Any]
        ident = None
        try:
            request = json.loads(line)
            ident = request.get("id")
            if ident is None:
                continue
            method = request["method"]
            if method == "initialize":
                result = {
                    "protocolVersion": "2025-06-18",
                    "serverInfo": {"name": "continuity", "version": "1"},
                    "capabilities": {"tools": {}},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": name,
                            "description": desc,
                            "inputSchema": {
                                "type": "object",
                                "properties": {k: {"type": v} for k, v in args.items()},
                                "required": list(args),
                                "additionalProperties": False,
                            },
                        }
                        for name, (desc, args, _) in tools.items()
                    ]
                }
            elif method == "tools/call":
                params = request["params"]
                _, _, func = tools[params["name"]]
                data = func(**params.get("arguments", {}))
                result = {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
                }
            else:
                raise KeyError(method)
            response = {"result": result}
        except (KeyError, ValueError, TypeError, sqlite3.Error) as exc:
            response = {
                "error": {
                    "code": -32601 if isinstance(exc, KeyError) else -32602,
                    "message": str(exc),
                }
            }
        print(json.dumps({"jsonrpc": "2.0", "id": ident, **response}), flush=True)


async def desktop_command(args):
    async with Desktop(memory=getattr(args, "memories", False)) as client:
        if args.command == "inventory":
            data = await inventory(client)
            write_json_file(args.output, data)
            return {"plugins": len(data["plugins"]), "connections": len(data["connections"])}
        from contextlib import contextmanager

        @contextmanager
        def exclusive():
            # Kernel releases the lock after a crash. POSIX desktop hosts only.
            import fcntl

            with (args.bundle / ".apply.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield

        with exclusive():
            archive = Archive(args.bundle)
            archive.verify()
            result = await apply(
                archive,
                client,
                email=args.account,
                all_branches=args.all_branches,
                limit=args.limit,
                conversation_ids=args.conversation,
                memory=args.memories,
                instructions=args.instructions,
                setup=read_json(args.setup) if args.setup else None,
            )
            if args.register_mcp:
                register_mcp(archive.root)
                result["mcp_registered"] = True
            if args.open_connections:
                for link in result.get("connectionUrls", {}).values():
                    url = urlsplit(link)
                    if (
                        url.scheme == "https"
                        and url.hostname == "chatgpt.com"
                        and not url.username
                        and not url.password
                    ):
                        webbrowser.open_new_tab(link)
            return result


def register_mcp(bundle):
    name = "continuity-" + hashlib.sha256(str(bundle).encode()).hexdigest()[:12]
    command = shutil.which("mise")
    if command is None:
        raise ValueError("MCP registration requires mise on PATH")
    script = Path(__file__).resolve()
    args = ["-C", str(script.parent), "run", "--quiet", "continuity:serve-mcp", "--", str(bundle)]
    current = json.loads(subprocess.check_output(["codex", "mcp", "list", "--json"], timeout=60))
    for server in current:
        if server["name"] == name:
            transport = server["transport"]
            if transport.get("command") == command and transport.get("args") == args:
                return
            if transport.get("command") == sys.executable and transport.get("args") == [
                str(script),
                "serve-mcp",
                str(bundle),
            ]:
                break
            raise ValueError("An existing MCP registration with this name differs")
    subprocess.run(
        ["codex", "mcp", "add", name, "--", command, *args],
        check=True,
        timeout=60,
        stdout=subprocess.DEVNULL,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("source", type=Path)
    p.add_argument("bundle", type=Path)
    p = sub.add_parser("inventory")
    p.add_argument("output", type=Path)
    for cmd in ["plan", "verify", "search", "get", "apply", "serve-mcp"]:
        p = sub.add_parser(cmd)
        p.add_argument("bundle", type=Path)
        if cmd == "apply":
            p.add_argument("--account", required=True)
            p.add_argument(
                "--register-mcp",
                action="store_true",
                help="Register this archive for local desktop tool access",
            )
            p.add_argument(
                "--open-connections",
                action="store_true",
                help="Open outstanding ChatGPT connection setup pages",
            )
            p.add_argument("--all-branches", action="store_true")
            p.add_argument("--limit", type=int)
            p.add_argument(
                "--conversation",
                action="append",
                help="Select a source conversation ID; repeat for multiple conversations",
            )
            p.add_argument("--memories", action="store_true")
            p.add_argument("--instructions", action="store_true")
            p.add_argument("--setup", type=Path)
        if cmd in {"search", "get"}:
            p.add_argument("value")
    p = sub.add_parser(
        "verify-destination", help="Compare desktop import receipts with a fresh destination export"
    )
    p.add_argument("bundle", type=Path)
    p.add_argument("destination_export", type=Path)
    p.add_argument("--account", required=True)
    args = parser.parse_args(argv)
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("--limit must be positive")
    os.umask(0o077)
    try:
        if args.command == "prepare":
            plan = prepare(args.source, args.bundle)
            result = {
                "conversations": len(plan["conversations"]),
                "assets": len(plan["assets"]),
                "gaps": plan["gaps"],
            }
        elif args.command == "verify-destination":
            result = verify_destination(args.bundle, args.destination_export, args.account)
            print(json.dumps(result, indent=2))
            return 0 if result["complete"] else 1
        elif args.command in {"inventory", "apply"}:
            result = asyncio.run(desktop_command(args))
        else:
            archive = Archive(args.bundle)
            if args.command == "serve-mcp":
                serve(archive)
                return 0
            if args.command == "plan":
                result = archive.plan
            elif args.command == "verify":
                result = archive.verify()
            elif args.command == "search":
                result = archive.search(args.value)
            else:
                result = archive.get(args.value)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (
        ValueError,
        OSError,
        RuntimeError,
        ExportError,
        sqlite3.Error,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
