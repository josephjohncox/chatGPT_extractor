"""Local desktop app-server adapter. Archived text is never submitted as a new model turn."""

import asyncio
import hashlib
import json
import os
from itertools import batched
from pathlib import Path

from continuity_archive import lineage, project_thread, stable
from continuity_process import desktop_environment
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
            env=desktop_environment(self.home),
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


def read_routines(path):
    data = read_json(path)
    routines = data.get("automations") if isinstance(data, dict) else data
    validate_routines(routines)
    return routines


def validate_routines(routines):
    if not isinstance(routines, list):
        raise ValueError("Expected a list of automations")
    seen = set()
    for routine in routines:
        fields = ("id", "title", "prompt", "schedule")
        if not isinstance(routine, dict) or not all(
            isinstance(routine.get(k), str) and routine[k].strip() for k in fields
        ):
            raise ValueError("Each routine needs an ID, title, prompt and schedule")
        if routine["id"] in seen or type(routine.get("is_enabled")) is not bool:
            raise ValueError("Duplicate routine ID or missing enabled state")
        seen.add(routine["id"])


def prepare_routines(work, routines):
    # The desktop protocol has no scheduler. Preserve the source and stage text for review.
    folder = work / "routines"
    records = []
    for routine in routines:
        key = stable("routine", routine["id"])
        status = routine.get("schedule_status") or ("active" if routine["is_enabled"] else "paused")
        active = status == "active" and routine["is_enabled"]
        request = (
            "Recreate this scheduled task after checking its connections and destination context. "
            "Check for an existing equivalent task first. Do not run it now."
            if active
            else "Keep this routine inactive. Archive for reference only."
        )
        path = folder / (key + ".txt")
        write_text_file(
            path, request + "\n\n" + json.dumps(routine, ensure_ascii=False, indent=2) + "\n"
        )
        records.append(
            {
                "title": routine["title"],
                "source_status": status,
                "file": str(path),
                "action": "review" if active else "keep inactive",
            }
        )
    return records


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
                "enabled": p.get("enabled", True),
                "local": bool(m.get("path") and not p.get("remotePluginId")),
            }
            for m in plugins["marketplaces"]
            for p in m["plugins"]
            if p["installed"]
        ],
        "connections": [
            {
                "id": a["id"],
                "name": a.get("runtimeName") or a["id"],
                "enabled": a["enabled"],
                "callable": a["callable"],
            }
            for a in apps["apps"]
        ],
    }


def migration_key(bundle, destination, home=None):
    default_home = (Path.home() / ".codex").resolve()
    profile = (home or Path(os.getenv("CODEX_HOME") or default_home)).resolve()
    scoped = stable(str(bundle), destination, str(profile))
    legacy = stable(str(bundle), destination)
    # Reuse earlier scoped journals and staged sessions, including an interrupted import.
    stage = Path.home() / ".claude/projects"
    if (bundle / "desktop" / scoped).exists() or (stage / ("continuity-" + scoped)).exists():
        return scoped
    old = bundle / "desktop" / legacy / "journal.json"
    if old.is_file():
        journal = read_json(old)
        if journal.get("profile") == str(profile):
            return legacy
        if "profile" in journal:
            return scoped
    # Before profile markers, only the native profile's ledger can establish ownership.
    legacy_stage = stage / ("continuity-" + legacy)
    ledger = profile / "external_agent_session_imports.json"
    if legacy_stage.exists() and ledger.is_file():
        if any(
            Path(r["source_path"]).parent == legacy_stage
            for r in read_json(ledger).get("records", [])
        ):
            return legacy
    return legacy if profile == default_home and not old.exists() else scoped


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


async def read_thread(desktop, ident):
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
    return thread, actual


async def verify_thread(desktop, ident, title, rows):
    thread, actual = await read_thread(desktop, ident)
    wanted = expected(rows)
    if (thread.get("name") or "").strip() != title.strip():
        raise ValueError(f"Desktop thread {ident}: title differs from the source projection")
    if actual[: len(wanted)] == wanted:
        return wanted
    # The desktop importer can discard whitespace-only message bodies.
    visible = [pair for pair in wanted if pair[1].strip()]
    if visible and actual[: len(visible)] == visible:
        return visible
    first = next(
        (i for i, pair in enumerate(zip(wanted, actual), 1) if pair[0] != pair[1]), len(actual) + 1
    )
    raise ValueError(
        f"Desktop thread {ident}: historical message prefix differs at message {first} "
        f"({len(wanted)} expected, {len(actual)} present)"
    )


MAX_THREAD_ATTACHMENTS = 100


async def attach_files(desktop, thread, root, conversation_id, files, file_index):
    """Reuse native references on retry. All original bytes stay in the bundle."""
    if not files:
        return []
    result = await desktop.call(
        "thread/attachment/list", {"threadId": thread, "limit": MAX_THREAD_ATTACHMENTS}
    )
    existing = {(entry["attachmentType"], entry["identityKey"]): entry for entry in result["data"]}
    overflow = []
    for relative in files:
        resource = file_index[relative]
        key = ("continuity.file", resource["id"])
        metadata = {
            "sourceConversation": conversation_id,
            "path": str(root / relative),
            "sha256": resource["sha256"],
            "size": resource["size"],
        }
        if key not in existing:
            if len(existing) >= MAX_THREAD_ATTACHMENTS:
                overflow.append(relative)
                continue
            receipt = await desktop.call(
                "thread/attachment/add",
                {
                    "threadId": thread,
                    "attachmentType": key[0],
                    "identityKey": key[1],
                    "payload": metadata,
                },
            )
            existing[key] = receipt["attachment"]
        attachment = existing[key]
        if (
            attachment["identityKey"] != key[1]
            or attachment["attachmentType"] != key[0]
            or attachment["payload"] != metadata
        ):
            raise ValueError("Desktop did not acknowledge the archived file reference")
    return overflow


async def import_session(desktop, state, path, project, title, rows, conversation_id, leaf):
    title = title.strip() or "Untitled"
    sid = rows[0]["sessionId"]
    payload = session_payload(rows)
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
    try:
        verified = await verify_thread(desktop, ident, title, rows)
    except ValueError as exc:
        raise ValueError(f"Conversation {conversation_id}, branch {leaf}: {exc}") from exc
    state.setdefault("receipts", {})[sid] = {
        "conversation_id": conversation_id,
        "leaf": leaf,
        "title": title,
        "turns": len(verified),
        "digest": transcript_digest(verified),
    }
    state["threads"][sid] = ident
    return ident


def stage_memory(stage, scope, text):
    scope.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Desktop discovers memory projects from a timestamped session in the same folder.
    if not any(stage.glob("*.jsonl")):
        sid = stable(stage.name, "memory scope")
        row = dict(
            type="user",
            sessionId=sid,
            uuid=stable(sid),
            parentUuid=None,
            cwd=str(scope),
            timestamp="1970-01-01T00:00:00Z",
            message={"role": "user", "content": "[Memory scope]"},
        )
        write_text_file(stage / (sid + ".jsonl"), json.dumps(row) + "\n")
    write_text_file(stage / "memory/MEMORY.md", text)


async def ensure_account(desktop, email):
    account = (await desktop.call("account/read", {})).get("account") or {}
    if (
        account.get("type") != "chatgpt"
        or (account.get("email") or "").casefold() != email.casefold()
    ):
        raise ValueError("Sign in to the requested destination email in this desktop profile")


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
    routines=None,
    formatted_copy=False,
    replace_formatted=False,
):
    await ensure_account(desktop, email)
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
        routines=routines,
        formatted_copy=formatted_copy,
        replace_formatted=replace_formatted,
    )


def rekey_session(rows, sid):
    parent = None
    for row in rows:
        row.update(sessionId=sid, uuid=stable(sid, row["uuid"]), parentUuid=parent)
        parent = row["uuid"]
        if row["type"] == "assistant":
            row["message"]["id"] = "msg_" + parent


def session_payload(rows):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def branch_rows(item, detail, leaf, project, references, *, formatted):
    rows = project_thread(detail, leaf, project, references, formatted=formatted)
    sid = stable("chatgpt", item["id"], leaf)
    needs_preamble = (
        not rows or rows[0]["type"] != "user" or not rows[0]["message"]["content"].strip()
    )
    if needs_preamble:
        # Desktop drops all assistant messages before the first user message.
        # A labelled import record establishes a turn without attributing text to the source user.
        uid = stable(sid, "continuity import preamble", leaf)
        text = f"[Continuity import record] Original conversation {item['id']}."
        if leaf is not None:
            text += f" Source branch {leaf}."
        if not rows:
            text += " This branch contains no visible dialogue. Use get_conversation to read its exported nodes."
        preamble = dict(
            type="user",
            uuid=uid,
            parentUuid=None,
            sessionId=sid,
            cwd=str(project),
            message={"role": "user", "content": text},
        )
        if rows:
            rows[0]["parentUuid"] = uid
            if "timestamp" in rows[0]:
                preamble["timestamp"] = rows[0]["timestamp"]
        rows.insert(0, preamble)
    return rows, needs_preamble


def previous_projection(desktop, state, sid, path, item, detail, leaf, project, references):
    """Accept raw legacy staging or a prior renderer authenticated by both import records."""
    payload = path.read_text()
    if sid == stable("chatgpt", item["id"], leaf):
        legacy, _ = branch_rows(item, detail, leaf, project, references, formatted=False)
        if payload == session_payload(legacy):
            return legacy
    receipt = state.get("receipts", {}).get(sid)
    ident = state["threads"].get(sid)
    if (
        ident
        and receipt
        and receipt["conversation_id"] == item["id"]
        and receipt["leaf"] == leaf
        and ledger_thread(path, getattr(desktop, "home", None)) == ident
    ):
        previous = [json.loads(line) for line in payload.splitlines()]
        turns = expected(previous)
        visible = [pair for pair in turns if pair[1].strip()]
        if (
            previous
            and all(row["sessionId"] == sid for row in previous)
            and any(
                len(messages) == receipt["turns"]
                and transcript_digest(messages) == receipt["digest"]
                for messages in (turns, visible)
            )
        ):
            return previous
    raise ValueError(f"Previously staged session changed for {item['id']}; inspect before reimport")


async def archive_original(desktop, state, journal, path, original, replacement):
    """Retire a verified original and its overflow threads only after the copy is durable."""
    old_id = state["threads"].get(original)
    if not old_id:
        if path.exists() and ledger_thread(path, getattr(desktop, "home", None)):
            state.setdefault("keptOriginals", {})[original] = "Missing verified original receipt"
            write_json_file(journal, state)
        return
    parts = [
        key for key, receipt in state["receipts"].items() if receipt.get("parent_thread") == old_id
    ]
    pending = []
    for key in [*parts, original]:
        ident = state["threads"][key]
        source = path if key == original else path.with_name(f"{key}.jsonl")
        receipt = state["receipts"].get(key)
        if (
            not receipt
            or not source.exists()
            or ledger_thread(source, getattr(desktop, "home", None)) != ident
            or ident == state["threads"][replacement]
        ):
            state.setdefault("keptOriginals", {})[original] = (
                "Cannot verify original import identity"
            )
            write_json_file(journal, state)
            return
        thread, messages = await read_thread(desktop, ident)
        if (
            thread.get("name") != receipt["title"]
            or len(messages) != receipt["turns"]
            or transcript_digest(messages) != receipt["digest"]
        ):
            state.setdefault("keptOriginals", {})[original] = "Original title or messages changed"
            write_json_file(journal, state)
            return
        if Path(thread["path"]).parent.name != "archived_sessions":
            pending.append(ident)

    # A retry after an interruption recognizes already archived rollouts.
    for ident in pending:
        await desktop.call("thread/archive", {"threadId": ident})
    for key in [*parts, original]:
        state.setdefault("archivedOriginals", {})[key] = {
            "thread": state["threads"].pop(key),
            "receipt": state["receipts"].pop(key),
            "replacement": replacement,
        }
    state.get("keptOriginals", {}).pop(original, None)
    write_json_file(journal, state)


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
    routines=None,
    formatted_copy=False,
    replace_formatted=False,
):
    if routines is not None:
        validate_routines(routines)
    # A separate desktop profile gives each destination its own local history and import ledger.
    key = migration_key(archive.root, destination, getattr(desktop, "home", None))
    work = archive.root / "desktop" / key
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    journal = work / "journal.json"
    state = read_json(journal) if journal.exists() else {"threads": {}, "plugins": {}}
    if "profile" not in state:
        state["profile"] = str(
            (
                getattr(desktop, "home", None)
                or Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
            ).resolve()
        )
        write_json_file(journal, state)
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
        branches = item["branches"] or [None]  # A chat can be exported with no message nodes.
        for pos, leaf in enumerate(branches if all_branches else branches[:1]):
            files = item["files"]
            if "file_nodes" in item:
                branch_files = {
                    f
                    for key in lineage(detail["mapping"], leaf)
                    for f in item["file_nodes"].get(key, [])
                }
                files = [f for f in files if f in branch_files]
            references = [str(archive.root / f) for f in files]
            rows, needs_preamble = branch_rows(
                item, detail, leaf, project, references, formatted=True
            )
            sid = rows[0]["sessionId"]
            title = item["title"] + (f" [branch {pos + 1}]" if pos else "")
            # Earlier unsuccessful preamble-free staging must not block a corrected import.
            path = stage / (sid + ("-preamble.jsonl" if needs_preamble else ".jsonl"))
            superseded = []
            while True:
                archived = sid in state.get("archivedOriginals", {})
                repaired = archived or sid in state.get("keptOriginals", {})
                if not repaired:
                    if not path.exists() or path.read_text() == session_payload(rows):
                        break
                    previous = previous_projection(
                        desktop, state, sid, path, item, detail, leaf, project, references
                    )
                    if not (formatted_copy or replace_formatted):
                        rows = previous
                        break
                if not archived:
                    superseded.append((sid, path))
                # Advance one generation per earlier repair. Replaying the same
                # generation must produce the original staged IDs on every retry.
                sid = stable(sid, "formatted-v1")
                path = stage / f"{sid}.jsonl"
                rekey_session(rows, sid)
            if sid != stable("chatgpt", item["id"], leaf):
                title += " [formatted]"
            primary = await import_session(
                desktop, state, path, project, title, rows, item["id"], leaf
            )
            remaining = await attach_files(
                desktop, primary, archive.root, item["id"], files, file_index
            )
            for part, batch in enumerate(batched(remaining, MAX_THREAD_ATTACHMENTS), start=2):
                part_sid = stable(sid, "attachments", part)
                part_title = f"{title} [attachments {part}]"
                text = (
                    f"[Continuity attachment record] {title}\n"
                    f"Original conversation: {item['id']}\nDesktop thread: {primary}\n"
                    f"Attachment part {part}\n\nArchived files (local paths):\n"
                    + "\n".join(str(archive.root / relative) for relative in batch)
                )
                row = dict(
                    type="user",
                    uuid=stable(part_sid, "record"),
                    parentUuid=None,
                    sessionId=part_sid,
                    cwd=str(project),
                    message={"role": "user", "content": text},
                )
                if "timestamp" in rows[0]:
                    row["timestamp"] = rows[0]["timestamp"]
                thread = await import_session(
                    desktop,
                    state,
                    stage / f"{part_sid}.jsonl",
                    project,
                    part_title,
                    [row],
                    item["id"],
                    leaf,
                )
                state["receipts"][part_sid].update(parent_thread=primary, attachment_part=part)
                overflow = await attach_files(
                    desktop, thread, archive.root, item["id"], batch, file_index
                )
                if overflow:
                    raise ValueError(
                        "Attachment continuation has insufficient capacity for its assigned files"
                    )
            write_json_file(journal, state)
            if replace_formatted:
                for old_sid, old_path in superseded:
                    await archive_original(desktop, state, journal, old_path, old_sid, sid)
    if memory and archive.context["memories"] and not state.get("memory"):
        stage_memory(
            stage, work / "projects" / stable("personal"), "\n\n".join(archive.context["memories"])
        )
        successes = await desktop.migrate("MEMORY", {"memory": [stage.name]})
        if not successes:
            raise ValueError("Desktop did not acknowledge memory import")
        state["memory"] = True
        write_json_file(journal, state)
    if routines:
        state["routineHandoffs"] = prepare_routines(work, routines)
        write_json_file(journal, state)
    if setup is not None:
        installed = await inventory(desktop)
        known = {(p["marketplace"], p["name"]): p for p in installed["plugins"]}
        state["disabledPlugins"] = []
        for p in setup["plugins"]:
            plugin_key = stable(p["marketplace"], p["name"])
            if not p.get("enabled", True):
                continue
            current = known.get((p["marketplace"], p["name"]))
            if current:
                if not current["enabled"]:
                    state["disabledPlugins"].append(p["name"])
                if (
                    state["plugins"].get(plugin_key, {}).get("status")
                    == "requires original local marketplace"
                ):
                    state["plugins"].pop(plugin_key)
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
        wanted = {a["id"]: a for a in setup["connections"] if a["enabled"]}
        disabled = {a["id"] for a in setup["connections"] if not a["enabled"]}
        urls = {}
        for plugin in setup["plugins"]:
            if not plugin.get("enabled", True):
                continue
            entry = state["plugins"].get(stable(plugin["marketplace"], plugin["name"]), {})
            for app in entry.get("appsNeedingAuth", []):
                if app["id"] in disabled or app["id"] in active:
                    continue
                wanted.setdefault(app["id"], app)
                if app.get("installUrl"):
                    urls[app["id"]] = app["installUrl"]
        pending = [ident for ident in wanted if ident not in active]
        names = {ident: app.get("name") or ident for ident, app in wanted.items()}
        for batch in batched(pending, 100):
            metadata = await desktop.call("app/read", {"appIds": list(batch)})
            for app in metadata["apps"]:
                ident = app["id"]
                if ident in batch:
                    names[ident] = app.get("name") or names[ident]
                    if app.get("installUrl"):
                        urls[ident] = app["installUrl"]
        state["connectionsNeedingSetup"] = pending
        state["connectionUrls"] = urls
        state["connections"] = [
            {"id": ident, "name": name, "status": "callable" if ident in active else "needs setup"}
            for ident, name in names.items()
        ]
        write_json_file(journal, state)
    if setup is None:
        for key in ("connectionUrls", "connections", "connectionsNeedingSetup", "disabledPlugins"):
            state.pop(key, None)
    if not routines:
        state.pop("routineHandoffs", None)
    return state
