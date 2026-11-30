"""Local desktop app-server adapter. Archived text is never submitted as a new model turn."""

import asyncio
import hashlib
import json
import os
from pathlib import Path

from continuity_archive import lineage, project_thread, stable
from export_io import write_json_file, write_text_file
from openwebui_import import read_json


class Desktop:
    def __init__(self, *, memory=False, home=None):
        self.home = home.resolve() if home else None
        self.args = ["--enable", "external_agent_memory_import"] if memory else []
        self.sequence = 0
        self.events = {}

    async def __aenter__(self):
        self.process = await asyncio.create_subprocess_exec(
            "codex",
            *self.args,
            "app-server",
            env={**os.environ, "CODEX_HOME": str(self.home)} if self.home else None,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=128 * 1024 * 1024,
        )
        try:
            await self.call(
                "initialize",
                {
                    "clientInfo": {"name": "continuity", "version": "1"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            await self.send({"method": "initialized", "params": {}})
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *args):
        if self.process.returncode is None:
            self.process.terminate()
        await self.process.wait()

    async def send(self, data):
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(data).encode() + b"\n")
        await self.process.stdin.drain()

    async def read(self):
        assert self.process.stdout is not None
        line = await asyncio.wait_for(self.process.stdout.readline(), 120)
        if not line:
            raise RuntimeError("Desktop app-server closed the connection")
        response = json.loads(line)
        if response.get("method") == "externalAgentConfig/import/completed":
            event = response["params"]
            self.events[event["importId"]] = event
        return response

    async def call(self, method, params):
        self.sequence += 1
        await self.send({"method": method, "params": params, "id": self.sequence})
        async with asyncio.timeout(180):
            while True:
                result = await self.read()
                if result.get("id") == self.sequence:
                    if "error" in result:
                        raise ValueError(f"{method}: {result['error']['message']}")
                    return result["result"]

    async def migrate(self, kind, details):
        item = {"itemType": kind, "description": "Continuity archive", "details": details}
        result = await self.call("externalAgentConfig/import", {"migrationItems": [item]})
        ident = result["importId"]
        async with asyncio.timeout(180):
            while ident not in self.events:
                await self.read()
        results = self.events.pop(ident)["itemTypeResults"]
        for group in results:
            if group["failures"]:
                raise ValueError(f"{kind} import: {group['failures'][0]['message']}")
        return [s for group in results for s in group["successes"]]


async def inventory(desktop):
    plugins = await desktop.call("plugin/installed", {})
    if plugins.get("marketplaceLoadErrors"):
        raise ValueError("Plugin inventory incomplete: marketplace load errors")
    apps = await desktop.call("app/installed", {"forceRefresh": True})
    return {
        "plugins": [
            {
                "name": p["name"],
                "marketplace": m["name"],
                "local": bool(m.get("path") and not p.get("remotePluginId")),
            }
            for m in plugins["marketplaces"]
            for p in m["plugins"]
            if p["installed"]
        ],
        "connections": [
            {"id": a["id"], "enabled": a["enabled"], "callable": a["callable"]}
            for a in apps["apps"]
        ],
    }


def migration_key(bundle, destination, home=None):
    if home:
        return stable(str(bundle), destination, str(home.resolve()))
    return stable(str(bundle), destination)


def ledger_thread(path, home=None):
    home = home or Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    ledger = home / "external_agent_session_imports.json"
    if ledger.exists():
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for record in reversed(read_json(ledger).get("records", [])):
            if record.get("source_path") == str(path) and record.get("content_sha256") == digest:
                return record.get("imported_thread_id")
    return None


def transcript_digest(turns):
    return hashlib.sha256(
        json.dumps(turns, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def expected(rows):
    return [
        (
            row["type"],
            row["message"]["content"]
            if row["type"] == "user"
            else row["message"]["content"][0]["text"],
        )
        for row in rows
    ]


async def verify_thread(desktop, ident, title, rows):
    thread = (await desktop.call("thread/read", {"threadId": ident, "includeTurns": False}))[
        "thread"
    ]
    # Read underlying replay messages; turn summaries can coalesce adjacent assistant items.
    path = Path(thread["path"])
    actual = []
    with path.open() as stream:
        for line in stream:
            event = json.loads(line)
            msg = event.get("payload", {})
            if (
                event.get("type") == "response_item"
                and msg.get("type") == "message"
                and msg.get("role") in ("user", "assistant")
            ):
                actual.append((msg["role"], "".join(c.get("text", "") for c in msg["content"])))
    if actual[: len(rows)] != expected(rows) or thread.get("name") != title:
        raise ValueError(
            "Desktop title or historical message prefix differs from the source projection"
        )


async def apply(
    archive,
    desktop,
    *,
    email,
    all_branches=False,
    limit=None,
    conversation_ids=None,
    memory=False,
    instructions=False,
    setup=None,
):
    account = (await desktop.call("account/read", {})).get("account") or {}
    if (
        account.get("type") != "chatgpt"
        or (account.get("email") or "").casefold() != email.casefold()
    ):
        raise ValueError("Sign in to the requested destination email in this desktop profile")
    return await import_resources(
        archive,
        desktop,
        destination=email.casefold(),
        all_branches=all_branches,
        limit=limit,
        conversation_ids=conversation_ids,
        memory=memory,
        instructions=instructions,
        setup=setup,
    )


async def import_resources(
    archive,
    desktop,
    *,
    destination,
    all_branches=False,
    limit=None,
    conversation_ids=None,
    memory=False,
    instructions=False,
    setup=None,
):
    # A separate desktop profile gives each destination its own local history and import ledger.
    key = migration_key(archive.root, destination, getattr(desktop, "home", None))
    work = archive.root / "desktop" / key
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    journal = work / "journal.json"
    state = read_json(journal) if journal.exists() else {"threads": {}, "plugins": {}}
    stage = Path.home() / ".claude" / "projects" / ("continuity-" + key)
    stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    file_index = {item["path"]: item for item in archive.plan["assets"]}
    items = archive.plan["conversations"]
    if conversation_ids:
        selected = set(conversation_ids)
        items = [item for item in items if item["id"] in selected]
        if len(items) != len(selected):
            raise ValueError("Selected conversation ID is absent from this archive")
    for item in items[:limit]:
        detail = archive.get(item["id"])
        project = work / "projects" / stable((item["project"] or ["personal"])[0])
        project.mkdir(parents=True, exist_ok=True)
        if instructions and archive.context["instructions"]:
            target = project / "AGENTS.md"
            if target.exists() and target.read_text() != archive.context["instructions"]:
                raise ValueError("Existing project instructions changed; review before applying")
            if not target.exists():
                write_text_file(target, archive.context["instructions"])
        for pos, leaf in enumerate(item["branches"] if all_branches else item["branches"][:1]):
            files = item["files"]
            if "file_nodes" in item:
                branch_files = {
                    f
                    for key in lineage(detail["mapping"], leaf)
                    for f in item["file_nodes"].get(key, [])
                }
                files = [f for f in files if f in branch_files]
            rows = project_thread(detail, leaf, project, [str(archive.root / f) for f in files])
            if not rows:
                continue
            sid = rows[0]["sessionId"]
            title = item["title"] + (f" [branch {pos + 1}]" if pos else "")
            path = stage / (sid + ".jsonl")
            payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
            if path.exists() and path.read_text() != payload:
                raise ValueError("Previously staged session changed; inspect before reimport")
            if not path.exists():
                write_text_file(path, payload)
            ident = state["threads"].get(sid) or ledger_thread(path, getattr(desktop, "home", None))
            if not ident:
                result = await desktop.migrate(
                    "SESSIONS",
                    {"sessions": [{"path": str(path), "cwd": str(project), "title": title}]},
                )
                ident = next(
                    (r["target"] for r in result if r.get("source") == str(path)), None
                ) or ledger_thread(path, getattr(desktop, "home", None))
                if not ident:
                    raise ValueError("Missing desktop thread ID after import")
            if sid not in state["threads"]:
                await desktop.call("thread/name/set", {"threadId": ident, "name": title})
            await verify_thread(desktop, ident, title, rows)
            # The generic desktop attachment API stores metadata, while original bytes
            # stay in the verified bundle. Its identity key makes retries safe.
            for relative in files:
                resource = file_index[relative]
                receipt = await desktop.call(
                    "thread/attachment/add",
                    {
                        "threadId": ident,
                        "attachmentType": "continuity.file",
                        "identityKey": resource["id"],
                        "payload": {
                            "sourceConversation": item["id"],
                            "path": str(archive.root / relative),
                            "sha256": resource["sha256"],
                            "size": resource["size"],
                        },
                    },
                )
                if receipt["attachment"]["identityKey"] != resource["id"]:
                    raise ValueError("Desktop did not acknowledge the archived file reference")
            state.setdefault("receipts", {})[sid] = {
                "conversation_id": item["id"],
                "leaf": leaf,
                "title": title,
                "turns": len(rows),
                "digest": transcript_digest(expected(rows)),
            }
            state["threads"][sid] = ident
            write_json_file(journal, state)
    if memory and archive.context["memories"] and not state.get("memory"):
        write_text_file(stage / "memory/MEMORY.md", "\n\n".join(archive.context["memories"]))
        successes = await desktop.migrate("MEMORY", {"memory": [stage.name]})
        if not successes:
            raise ValueError("Desktop did not acknowledge memory import")
        state["memory"] = True
        write_json_file(journal, state)
    if setup is not None:
        installed = await inventory(desktop)
        known = {(p["marketplace"], p["name"]) for p in installed["plugins"]}
        for p in setup["plugins"]:
            plugin_key = stable(p["marketplace"], p["name"])
            if (p["marketplace"], p["name"]) in known:
                continue
            if p.get("local"):
                state["plugins"][plugin_key] = {
                    "name": p["name"],
                    "status": "requires original local marketplace",
                }
            else:
                response = await desktop.call(
                    "plugin/install",
                    {"remoteMarketplaceName": p["marketplace"], "pluginName": p["name"]},
                )
                state["plugins"][plugin_key] = {
                    "name": p["name"],
                    "appsNeedingAuth": response["appsNeedingAuth"],
                }
            write_json_file(journal, state)
        active = {
            a["id"]
            for a in (await inventory(desktop))["connections"]
            if a["enabled"] and a["callable"]
        }
        state["connectionsNeedingSetup"] = [
            a["id"] for a in setup["connections"] if a["enabled"] and a["id"] not in active
        ]
        pending = state["connectionsNeedingSetup"]
        urls = {}
        for start in range(0, len(pending), 100):
            metadata = await desktop.call("app/read", {"appIds": pending[start : start + 100]})
            urls.update(
                {app["id"]: app["installUrl"] for app in metadata["apps"] if app.get("installUrl")}
            )
        for entry in state["plugins"].values():
            for app in entry.get("appsNeedingAuth", []):
                if app.get("installUrl") and app["id"] not in active:
                    urls[app["id"]] = app["installUrl"]
        state["connectionUrls"] = urls
        write_json_file(journal, state)
    return state
