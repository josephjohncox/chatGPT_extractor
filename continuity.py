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

import continuity_native as native
from chatgpt_client import ExportError
from continuity_archive import Archive, prepare, snapshot_root
from continuity_chatgpt import package
from continuity_desktop import Desktop, apply, inventory, read_routines
from continuity_knowledge import lookup
from continuity_process import desktop_environment
from continuity_verify import verify_destination, verify_web_copy
from destination_config import Destination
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


def serve(archive, *, tools=None):
    if tools is None:
        tools = tools_for(archive)
    for line in sys.stdin:
        result: dict[str, Any]
        response: dict[str, Any]
        ident = None
        try:
            request = json.loads(line)
            if (
                not isinstance(request, dict)
                or request.get("jsonrpc") != "2.0"
                or not isinstance(request.get("method"), str)
            ):
                raise ValueError("Invalid JSON-RPC request")
            if "id" not in request:
                continue
            ident = request["id"]
            if type(ident) not in (str, int):
                ident = None
                raise ValueError("Invalid JSON-RPC id")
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
                            "annotations": {"readOnlyHint": True, "openWorldHint": False},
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
                params = request.get("params")
                if (
                    not isinstance(params, dict)
                    or not isinstance(params.get("name"), str)
                    or params["name"] not in tools
                ):
                    raise TypeError("Invalid tool name")
                _, schema, func = tools[params["name"]]
                arguments = params.get("arguments", {})
                if (
                    not isinstance(arguments, dict)
                    or arguments.keys() != schema.keys()
                    or any(
                        type(arguments[k]) is not {"integer": int, "string": str}[t]
                        for k, t in schema.items()
                    )
                ):
                    raise TypeError("Invalid tool arguments")
                try:
                    data = func(**arguments)
                    result = {
                        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
                    }
                except (KeyError, ValueError, TypeError, sqlite3.Error, OSError, OverflowError):
                    result = {
                        "isError": True,
                        "content": [
                            {"type": "text", "text": "Could not retrieve requested archive data"}
                        ],
                    }
            else:
                raise KeyError(method)
            response = {"result": result}
        except json.JSONDecodeError:
            response = {"error": {"code": -32700, "message": "Parse error"}}
        except ValueError:
            response = {"error": {"code": -32600, "message": "Invalid Request"}}
        except TypeError:
            response = {"error": {"code": -32602, "message": "Invalid params"}}
        except KeyError:
            response = {"error": {"code": -32601, "message": "Method not found"}}
        print(json.dumps({"jsonrpc": "2.0", "id": ident, **response}), flush=True)


async def desktop_command(args):
    async with Desktop(memory=getattr(args, "memories", False), home=args.codex_home) as client:
        if args.command == "inventory":
            data = await inventory(client)
            if args.routines:
                data["routines"] = read_routines(args.routines)
            write_json_file(args.output, data)
            return {
                "plugins": len(data["plugins"]),
                "connections": len(data["connections"]),
                "routines": len(data.get("routines", [])),
                "inventory": str(args.output),
            }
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
            if args.setup_only and not args.no_setup and not args.setup:
                embedded = snapshot_root(archive.root / "source") / "settings/continuity-setup.json"
                if embedded.is_file():
                    args.setup = embedded
            setup = read_json(args.setup) if args.setup else None
            if setup is not None and (
                not isinstance(setup, dict)
                or not all(isinstance(setup.get(k), list) for k in ("plugins", "connections"))
            ):
                raise ValueError(
                    "Expected a desktop inventory. Use --routines for a routine export."
                )
            routines = (
                read_routines(args.routines) if args.routines else (setup or {}).get("routines", [])
            )
            if not routines and not args.routines and args.profile_routines:
                routines = read_routines(args.profile_routines)
            result = await apply(
                archive,
                client,
                email=args.account,
                all_branches=args.all_branches,
                limit=0 if args.setup_only else args.limit,
                conversation_ids=args.conversation,
                memory=args.memories,
                instructions=args.instructions,
                setup=setup,
                routines=routines,
                formatted_copy=args.formatted_copy,
                replace_formatted=args.replace_formatted,
            )
            if args.register_mcp:
                register_mcp(archive.root, home=args.codex_home)
                result["mcp_registered"] = True
            if args.open_connections and setup is not None:
                for link in result.get("connectionUrls", {}).values():
                    url = urlsplit(link)
                    if (
                        url.scheme == "https"
                        and url.hostname == "chatgpt.com"
                        and not url.username
                        and not url.password
                    ):
                        webbrowser.open_new_tab(link)
            if args.setup_only:
                result["inventoryLoaded"] = setup is not None
                result["memorySummary"] = {
                    "snapshotPresent": (
                        snapshot_root(archive.root / "source") / "memories/memories.json"
                    ).is_file(),
                    "entries": len(archive.context["memories"]),
                    "requested": args.memories,
                    "desktopAcknowledged": bool(result.get("memory")),
                    "unrecognized": bool(archive.plan["gaps"].get("unrecognized_memory_snapshot")),
                }
                result = {
                    key: value
                    for key, value in result.items()
                    if key not in {"threads", "receipts"}
                }
            return result


def register_mcp(bundle, *, home=None):
    env = desktop_environment(home)
    name = "continuity-" + hashlib.sha256(str(bundle).encode()).hexdigest()[:12]
    command = shutil.which("mise")
    if command is None:
        raise ValueError("MCP registration requires mise on PATH")
    script = Path(__file__).resolve()
    previous_args = [
        "-C",
        str(script.parent),
        "run",
        "--quiet",
        "continuity:serve-mcp",
        "--",
        str(bundle),
    ]
    args = ["--no-env", *previous_args]
    current = json.loads(
        subprocess.check_output(["codex", "mcp", "list", "--json"], env=env, timeout=60)
    )
    for server in current:
        if server["name"] == name:
            if server.get("enabled") is False:
                raise ValueError("The archive MCP registration is disabled in this desktop profile")
            transport = server["transport"]
            if transport.get("command") == command and transport.get("args") == args:
                return
            if transport.get("command") == command and transport.get("args") == previous_args:
                break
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
        env=env,
        timeout=60,
        stdout=subprocess.DEVNULL,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("source", type=Path, nargs="?")
    p.add_argument("bundle", type=Path, nargs="?")
    p.add_argument(
        "--bundle", dest="bundle_override", type=Path, help="Override just the output bundle"
    )
    p = sub.add_parser("memory", help="Serve the pack retrieval index over read-only MCP stdio")
    p.add_argument("bundle", type=Path, nargs="?")
    p = sub.add_parser("pack", help="Build portable personal and project context")
    p.add_argument("bundle", type=Path, nargs="?")
    p.add_argument("--output", type=Path)
    p.add_argument("--project", help="Only one project ID, excluding personal context")
    p.add_argument(
        "--semantic",
        action="store_true",
        help="Build local Ollama embeddings, using the configured model or qwen3-embedding:0.6b",
    )
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--status",
        action="store_true",
        help="Check local tunnel inventory counts without contacting ChatGPT",
    )
    modes.add_argument(
        "--evaluate",
        nargs="?",
        const="auto",
        metavar="CASES.json",
        help="Compare keyword and configured retrieval on titles or supplied cases",
    )
    modes.add_argument("--model", help="Extract durable facts using this Open WebUI model")
    modes.add_argument("--offline", action="store_true", help="Index without model calls")
    modes.add_argument(
        "--recall", help="Search indexed passages with keyword and available vector matches"
    )
    modes.add_argument(
        "--recent",
        nargs="?",
        const="",
        metavar="KEYWORDS",
        help="List chats by original activity, optionally matching keywords",
    )
    p.add_argument("--offset", type=int, help="Skip this many chats with --recent")
    p.add_argument(
        "--limit", type=int, default=10, help="Recent chats per project or --recent page size"
    )
    p = sub.add_parser("threads", help="Prepare one new ChatGPT web chat per source thread")
    p.add_argument("bundle", type=Path, nargs="?")
    p.add_argument("--native", action="store_true", help="Use a Codex snapshot")
    p.add_argument("--output", type=Path, help="Parent directory for destination queues")
    p.add_argument("--limit", type=int, help="Maximum pending threads, newest first")
    p.add_argument(
        "--wait-lock",
        type=int,
        default=30,
        metavar="SECONDS",
        help="Queue lock timeout (default 30)",
    )
    p.add_argument(
        "--setup",
        nargs="?",
        const="all",
        choices=(
            "all",
            "profile",
            "projects",
            "connections",
            "instructions",
            "memories",
            "routines",
        ),
        help="Stage account setup instead of conversation replay",
    )
    p.add_argument("--attachments", action="store_true", help="Add verified files to each web chat")
    p.add_argument(
        "--attachment-dir",
        type=Path,
        action="append",
        default=[],
        help="Additional files for missing references",
    )
    p.add_argument(
        "--attachment-zip",
        type=Path,
        action="append",
        default=[],
        help="Additional ZIP for missing references",
    )
    p.add_argument(
        "--batch-size", type=int, default=5, help="Attachment files per follow-up message"
    )
    p.add_argument(
        "--pack",
        action="store_true",
        help="With --fast, combine each thread and its files in one ZIP",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--reconcile",
        action="store_true",
        help="Review only interrupted sends in the staged queue without uploading",
    )
    mode.add_argument(
        "--fast", action="store_true", help="Stage combined sends for the Chrome extension"
    )
    mode.add_argument(
        "--run", action="store_true", help="Walk through uploads in your normal browser"
    )
    mode.add_argument(
        "--computer-use",
        "--automated",
        action="store_true",
        help="Guide an agent in your existing signed-in browser tab",
    )
    p = sub.add_parser(
        "bridge", help="Stage sessions for ChatGPT Settings → Import. Defaults to a synthetic test."
    )
    p.add_argument("bundle", type=Path, nargs="?")
    p.add_argument("--native", action="store_true", help="Read Codex snapshot sessions")
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--conversation", action="append", help="Stage selected source IDs")
    choice.add_argument("--limit", type=int, help="Stage a batch of source conversations")
    choice.add_argument(
        "--verify-export",
        type=Path,
        help="Check staged transcripts against a fresh destination export",
    )
    choice.add_argument(
        "--clean",
        action="store_true",
        help="Remove unchanged bridge session files for this destination",
    )
    p.add_argument("--offset", type=int, default=0)
    references = argparse.ArgumentParser(add_help=False)
    p = references
    p.add_argument("bundle", type=Path, nargs="?")
    p.add_argument("--native", action="store_true")
    p.add_argument(
        "--memories", action="store_true", help="Write a separate memory file for review"
    )
    p = sub.add_parser(
        "chatgpt", parents=[references], help="Prepare reference JSON for manual upload"
    )
    p.add_argument("--output", type=Path)
    p.add_argument("--part-mib", type=int, default=4)
    p = sub.add_parser(
        "project",
        parents=[references],
        help="Prepare sources for a ChatGPT project in your usual browser",
    )
    p.add_argument("--project-url")
    p.add_argument("--max-files", type=int, help="Total files allowed in each project (default 25)")
    p.add_argument(
        "--existing-files",
        type=int,
        default=0,
        help="Slots already occupied in the first target project",
    )
    p.add_argument(
        "--skip-files",
        type=int,
        default=0,
        help="Skip an already uploaded prefix of the original batch order",
    )
    p.add_argument("--part-mib", type=int, help="Override automatic 4–6 MiB conversation packing")
    p.add_argument("--output", type=Path, help="New folder for reviewed project sources")
    p.add_argument(
        "--no-open", action="store_true", help="Stage files without opening the browser or Finder"
    )
    p.add_argument(
        "--automated",
        action="store_true",
        help="Use a separate automated Chrome session for the picker",
    )
    p.add_argument("--attachments", action="store_true", help="Include linked original files")
    p.add_argument(
        "--instructions",
        action="store_true",
        help="Include archived instructions as reference text",
    )
    p.add_argument(
        "--file",
        type=Path,
        action="append",
        default=[],
        help="Add an individual context file (repeatable)",
    )
    p.add_argument("--batch-size", type=int, default=5)
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("discover")
    for command in ("snapshot", "diff", "restore"):
        p = sub.add_parser(command)
        p.add_argument("bundle", type=Path, nargs="?")
        if command == "restore":
            p.add_argument("--memories", action=argparse.BooleanOptionalAction)
    p = sub.add_parser("inventory")
    p.add_argument("output", type=Path, nargs="?")
    p.add_argument("--routines", type=Path)
    for cmd in ["plan", "verify", "search", "get", "apply", "serve-mcp"]:
        p = sub.add_parser(cmd)
        p.add_argument("bundle", type=Path, nargs="?")
        if cmd == "verify":
            p.add_argument("--native", action="store_true")
            p.add_argument("--memories", action=argparse.BooleanOptionalAction)
        if cmd == "apply":
            formatting = p.add_mutually_exclusive_group()
            formatting.add_argument(
                "--replace-formatted",
                action="store_true",
                help="Verify formatted copies and archive matching untouched originals",
            )
            formatting.add_argument(
                "--formatted-copy",
                action="store_true",
                help="Create a separate formatted copy of affected legacy imports",
            )
            p.add_argument("--account")
            p.add_argument(
                "--setup-only", action="store_true", help="Skip conversation and project import"
            )
            p.add_argument("--routines", type=Path, help="Prepare local routine recreation files")
            p.add_argument(
                "--register-mcp",
                action=argparse.BooleanOptionalAction,
                help="Register this archive for local desktop tool access",
            )
            p.add_argument(
                "--open-connections",
                action=argparse.BooleanOptionalAction,
                help="Open outstanding ChatGPT connection setup pages",
            )
            p.add_argument("--all-branches", action=argparse.BooleanOptionalAction)
            p.add_argument("--limit", type=int)
            p.add_argument(
                "--conversation",
                action="append",
                help="Select a source conversation ID; repeat for multiple conversations",
            )
            p.add_argument("--memories", action=argparse.BooleanOptionalAction)
            p.add_argument("--instructions", action=argparse.BooleanOptionalAction)
            group = p.add_mutually_exclusive_group()
            group.add_argument("--setup", type=Path)
            group.add_argument(
                "--no-setup",
                action="store_true",
                help="Skip plugin and connection inventory for this run",
            )
        if cmd in {"search", "get"}:
            p.add_argument("value")
    p = sub.add_parser(
        "verify-destination",
        help="Check a desktop import or native web copy against a destination export",
    )
    p.add_argument("bundle", type=Path, nargs="?")
    p.add_argument("destination_export", type=Path, nargs="?")
    p.add_argument("--destination-export", dest="export_override", type=Path)
    web = p.add_mutually_exclusive_group()
    web.add_argument(
        "--web-all",
        action="store_true",
        help="Check all active source transcripts against a destination export",
    )
    web.add_argument(
        "--web-copy",
        metavar="SOURCE_ID",
        help="Match the active source chat by transcript under a different destination ID",
    )
    p.add_argument("--account")
    sub.add_parser("config", help="Show effective paths and destination without credentials")
    for child in sub.choices.values():
        child.add_argument("--dest", help="Named destination in mise.local.toml")
    args = parser.parse_args(argv)
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("--limit must be positive")
    os.umask(0o077)
    try:
        # Registered servers bind a specific bundle and must survive config/profile edits.
        if args.command == "serve-mcp" and args.bundle is not None and args.dest is None:
            serve(Archive(args.bundle.expanduser()))
            return 0
        dest = Destination.load(args.dest)
        native_root = dest.native_snapshot or dest.bundle.with_name(dest.bundle.name + "-native")
        if args.command == "bridge":
            from continuity_bridge import bridge

            result = asyncio.run(bridge(args, dest, native_root))
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0 if result["complete"] else 1
        if args.command == "memory":
            from continuity_memory import MemoryIndex

            archive = Archive((args.bundle or dest.bundle).expanduser())
            with MemoryIndex(archive, dest) as index:
                serve(archive, tools=index.tools())
            return 0
        if args.command == "pack":
            from continuity_pack import build_pack

            print(
                json.dumps(
                    build_pack((args.bundle or dest.bundle).expanduser().resolve(), args, dest),
                    indent=2,
                )
            )
            return 0
        if args.command in {"project", "chatgpt", "threads"}:
            root = (
                (args.bundle or (native_root if args.native else dest.bundle))
                .expanduser()
                .resolve()
            )
            if args.command == "threads":
                from continuity_threads import threads

                print(json.dumps(threads(root, args, dest), indent=2))
                return 0
            if args.command == "project":
                from continuity_project import project

                print(json.dumps(project(root, args, dest), indent=2))
                return 0
            output = (args.output or root.with_name(root.name + "-chatgpt")).expanduser().resolve()
            result = package(
                root,
                output,
                native=args.native,
                memories=args.memories,
                max_bytes=args.part_mib * 1024**2,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command in ("discover", "snapshot", "diff", "restore") or getattr(
            args, "native", False
        ):
            source = (
                (dest.source_codex_home or Path(os.getenv("CODEX_HOME") or "~/.codex"))
                .expanduser()
                .resolve()
            )
            root = (getattr(args, "bundle", None) or native_root).expanduser().resolve()
            if args.command == "discover":
                print(json.dumps(native.discover(source), indent=2))
                return 0
            if dest.codex_home and root.is_relative_to(dest.codex_home.resolve()):
                raise ValueError("Keep the native snapshot outside the destination profile")
            if args.command == "snapshot":
                print(json.dumps(native.snapshot(source, root), indent=2))
                return 0
            if not dest.codex_home or not dest.account:
                parser.error(
                    "Run mise run configure -- --workflow native to set destination profile and email"
                )
            home = dest.codex_home.resolve()
            original = Path(read_json(root / "snapshot.json")["source"])
            if (
                home.is_relative_to(original)
                or original.is_relative_to(home)
                or home.is_relative_to(root)
            ):
                raise ValueError("Choose a separate destination profile outside the snapshot")
            memory = getattr(args, "memories", None)
            memory = dest.memories if memory is None else memory
            report = (
                asyncio.run(native.restore(root, home, dest.account, memory))
                if args.command == "restore"
                else native.compare(root, home, dest.account)[0]
            )
            print(json.dumps(report, indent=2))
            incomplete = (
                report["missing"] or report["conflicts"] or (memory and report["pending_memories"])
            )
            return int(args.command != "diff" and bool(incomplete))
        if hasattr(args, "bundle"):
            args.bundle = (
                getattr(args, "bundle_override", None) or args.bundle or dest.bundle
            ).expanduser()
        if args.command == "prepare":
            args.source = (args.source or dest.source).expanduser()
        if args.command == "inventory":
            args.routines = args.routines or dest.routines
            if args.routines:
                args.routines = args.routines.expanduser()
            args.output = (
                args.output
                or dest.inventory
                or dest.bundle.with_name(dest.bundle.name + "-setup.json")
            ).expanduser()
            args.codex_home = dest.source_codex_home
        if args.command == "apply" or (
            args.command == "verify-destination" and not (args.web_copy or args.web_all)
        ):
            args.account = args.account or dest.account
            if not args.account:
                parser.error("Supply --account or run mise run configure -- --workflow apply")
        if args.command == "verify-destination":
            args.destination_export = (
                args.export_override or args.destination_export or dest.destination_export
            )
            if not args.destination_export:
                parser.error(
                    "Supply the destination export path or run mise run configure -- --workflow verify-destination"
                )
            args.destination_export = args.destination_export.expanduser()
        if args.command == "apply":
            args.codex_home = dest.codex_home
            args.setup = None if args.no_setup else args.setup or dest.inventory
            if args.setup_only and (
                args.limit or args.conversation or args.replace_formatted or args.formatted_copy
            ):
                parser.error("--setup-only cannot select conversations")
            if args.setup_only and not args.no_setup and not args.setup:
                candidate = args.bundle.with_name(args.bundle.name + "-setup.json")
                if candidate.is_file():
                    args.setup = candidate
            if args.setup:
                args.setup = args.setup.expanduser()
            args.profile_routines = None if args.no_setup else dest.routines
            if args.routines:
                args.routines = args.routines.expanduser()
            for key in (
                "all_branches",
                "memories",
                "instructions",
                "register_mcp",
                "open_connections",
            ):
                if getattr(args, key) is None:
                    setattr(args, key, getattr(dest, key))
        if args.command == "config":
            endpoint = urlsplit(dest.openwebui_url)
            result = {
                "destination": dest.name or "(default)",
                "source": str(dest.source),
                "bundle": str(dest.bundle),
                "native_snapshot": str(native_root),
                "account": dest.account or None,
                "project_url": dest.project_url or None,
                "project_max_files": dest.project_max_files,
                "inventory": str(dest.inventory) if dest.inventory else None,
                "routines": str(dest.routines) if dest.routines else None,
                "destination_export": str(dest.destination_export)
                if dest.destination_export
                else None,
                "memory_model": dest.memory_model or None,
                "embedding_model": dest.embedding_model or None,
                "openwebui_host": endpoint.hostname,
                "openwebui_source": str(dest.openwebui_source),
                "openwebui_state": str(dest.openwebui_state),
                "codex_home": str(dest.codex_home) if dest.codex_home else None,
                "source_codex_home": str(dest.source_codex_home)
                if dest.source_codex_home
                else None,
                "apply_options": {
                    k: getattr(dest, k)
                    for k in (
                        "all_branches",
                        "memories",
                        "instructions",
                        "register_mcp",
                        "open_connections",
                    )
                },
            }
        elif args.command == "prepare":
            plan = prepare(args.source, args.bundle)
            result = {
                "source": str(args.source.resolve()),
                "bundle": str(args.bundle.resolve()),
                "conversations": len(plan["conversations"]),
                "assets": len(plan["assets"]),
                "gaps": plan["gaps"],
            }
        elif args.command == "verify-destination":
            if args.web_copy or args.web_all:
                result = verify_web_copy(args.bundle, args.destination_export, args.web_copy)
            else:
                result = verify_destination(
                    args.bundle, args.destination_export, args.account, home=dest.codex_home
                )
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
