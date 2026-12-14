"""Read local Codex history offline and restore through the desktop app-server."""

import json
import shutil
import tempfile
from pathlib import Path

from continuity_archive import checksum, project_thread, stable
from continuity_desktop import (
    Desktop,
    ensure_account,
    import_session,
    migration_key,
    stage_memory,
    transcript_digest,
)
from export_io import write_json_file
from openwebui_import import read_json

MEMORY_DIRS = ("memories_v2", "memories")


def scan_error(error):
    raise error


def files(home):
    if not home.is_dir():
        raise ValueError(f"Missing Codex profile: {home}")
    for directory in ("sessions", "archived_sessions", *MEMORY_DIRS):
        root = home / directory
        if root.is_symlink():
            raise ValueError(f"Symlinked profile directory: {root}")
        if not root.exists():
            continue
        for parent, dirs, names in root.walk(on_error=scan_error):
            dirs[:] = sorted(
                d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink()
            )
            for name in sorted(names):
                path = parent / name
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                if directory in MEMORY_DIRS:
                    if name.endswith(".md") or name == "scope.json":
                        yield path, "memory"
                elif name.startswith("rollout-") and name.endswith(".jsonl"):
                    yield path, "session"
    index = home / "session_index.jsonl"
    if index.is_file() and not index.is_symlink():
        yield index, "index"


def discover(home):
    counts = {"session": 0, "memory": 0, "index": 0}
    for _, kind in files(home):
        counts[kind] += 1
    return {"profile": str(home), **counts}


def events(path):
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                raise ValueError(f"Invalid JSONL in {path.name}, line {number}") from None
            if not isinstance(event, dict):
                raise ValueError(f"Invalid record in {path.name}, line {number}")
            yield event


def session_id(path):
    first: dict = next(events(path), {})
    meta = first.get("payload") or {}
    ident = meta.get("id") or meta.get("session_id")
    if first.get("type") != "session_meta" or not isinstance(ident, str) or not ident:
        raise ValueError(f"Missing session identity in {path.name}")
    return ident


def snapshot(home, target):
    if target.exists() or target.is_relative_to(home):
        raise ValueError("Choose a new native snapshot outside the source profile")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "snapshot"
        hashes = {}
        for path, _ in files(home):
            relative = path.relative_to(home)
            dest = stage / "source" / relative
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with path.open("rb") as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
            dest.chmod(0o600)
            hashes[str(relative)] = checksum(dest)
        if {str(p.relative_to(home)): checksum(p) for p, _ in files(home)} != hashes:
            raise ValueError("Profile changed during capture. Close the desktop and retry.")
        if not hashes:
            raise ValueError("No local rollout or memory files found")
        write_json_file(stage / "snapshot.json", {"source": str(home), "files": hashes})
        inspect_snapshot(stage)
        stage.rename(target)
    return {"snapshot": str(target), **discover(target / "source")}


def inspect_snapshot(root):
    manifest = read_json(root / "snapshot.json")
    source = root / "source"
    if source.is_symlink():
        raise ValueError("Invalid snapshot source")
    inventory = dict(files(source))
    if {str(p.relative_to(source)): checksum(p) for p in inventory} != manifest["files"]:
        raise ValueError("Native snapshot verification failed")
    sessions = {}
    names = {}
    memories: dict[tuple, Path] = {}
    for path, kind in inventory.items():
        if kind == "session":
            ident = session_id(path)
            if ident in sessions:
                raise ValueError("Duplicate session ID in native snapshot")
            sessions[ident] = path
            for _ in events(path):
                pass
        elif kind == "index":
            for event in events(path):
                if event.get("thread_name"):
                    names[event["id"]] = event["thread_name"]
        elif path.name == "MEMORY.md":
            # Both memory generations can contain the same imported resource.
            scope = path.with_name("scope.json")
            cwd = read_json(scope).get("cwd") if scope in inventory else None
            if cwd is not None and not isinstance(cwd, str):
                raise ValueError("Invalid memory scope")
            memories.setdefault((cwd, checksum(path)), path)
    return sessions, names, memories


def messages(path):
    for event in events(path):
        msg = event.get("payload") or {}
        if event.get("type") != "response_item" or msg.get("type") != "message":
            continue
        role = msg.get("role")
        if role in ("user", "assistant"):
            parts = msg.get("content") or []
            if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
                raise ValueError(f"Unsupported message in {path.name}")
            text = "".join(part.get("text") or "" for part in parts)
            yield role, text, event.get("timestamp")


def projection(path, ident, project):
    nodes: dict[str, dict] = {}
    parent = None
    for i, (role, text, date) in enumerate(messages(path)):
        if not nodes and role != "user":
            nodes["start"] = {
                "parent": None,
                "message": {
                    "author": {"role": "user"},
                    "content": {"parts": ["[Imported local history]"]},
                },
            }
            parent = "start"
        nodes[str(i)] = {
            "parent": parent,
            "message": {
                "author": {"role": role},
                "create_time": date,
                "content": {
                    "content_type": "text",
                    "parts": [text or "[Non-text content in source rollout]"],
                },
            },
        }
        parent = str(i)
    if not nodes:
        return []
    return project_thread({"id": ident, "mapping": nodes}, parent, project, [], formatted=False)


def profile_sessions(home):
    result = {}
    for path, kind in files(home):
        if kind == "session":
            ident = session_id(path)
            if ident in result:
                raise ValueError("Duplicate destination session ID")
            result[ident] = path
    return result


def compare(root, home, email):
    sessions, names, memories = inspect_snapshot(root)
    target = profile_sessions(home)
    work = root / "desktop" / migration_key(root, email.casefold(), home)
    journal = work / "journal.json"
    state = read_json(journal) if journal.exists() else {"threads": {}, "receipts": {}}
    restored = {
        r["conversation_id"]: (state["threads"][sid], r) for sid, r in state["receipts"].items()
    }
    status: dict[str, list[str]] = {
        "missing": [],
        "present": [],
        "conflicts": [],
        "archive_only": [],
    }
    for ident, path in sessions.items():
        if ident in restored:
            native, receipt = restored[ident]
            actual = target.get(native)
            valid = False
            if actual:
                turns = [(role, text) for role, text, _ in messages(actual)]
                valid = transcript_digest(turns[: receipt["turns"]]) == receipt["digest"]
            status["present" if valid else "conflicts"].append(ident)
        elif ident in target:
            same = checksum(path) == checksum(target[ident])
            status["present" if same else "conflicts"].append(ident)
        elif next(messages(path), None):
            status["missing"].append(ident)
        else:
            status["archive_only"].append(ident)
    pending = {}
    for (cwd, digest), path in memories.items():
        key = stable("memory", cwd, digest)
        scope = work / "projects" / stable(cwd)
        name = "continuity-" + stable(str(work), key)
        found = False
        for directory in MEMORY_DIRS:
            resource = home / directory / "extensions/external_agent_import/resources" / name
            if (resource / "MEMORY.md").is_file():
                found = True
                if checksum(resource / "MEMORY.md") != digest or read_json(
                    resource / "scope.json"
                ).get("cwd") != str(scope):
                    status["conflicts"].append(key)
                    break
        if not found:
            pending[key] = (name, scope, path)
    report = {**status, "memory_entries": len(memories), "pending_memories": len(pending)}
    return report, work, state, sessions, names, pending


async def restore(root, home, email, memory):
    import fcntl

    with (root / ".restore.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report, work, state, sessions, names, pending = compare(root, home, email)
        if report["conflicts"]:
            raise ValueError(
                "Conflicting destination records. Inspect continuity:diff before restoring."
            )
        async with Desktop(home=home, memory=memory) as client:
            await ensure_account(client, email)
            stage = Path.home() / ".claude/projects" / ("continuity-" + stable(str(work)))
            for ident in report["missing"]:
                path = sessions[ident]
                cwd = next(events(path))["payload"].get("cwd")
                project = work / "projects" / stable(cwd)
                project.mkdir(parents=True, exist_ok=True, mode=0o700)
                rows = projection(path, ident, project)
                title = names.get(ident) or f"Local session {ident}"
                if path.parent.is_relative_to(root / "source/archived_sessions"):
                    title = "[Archived] " + title
                await import_session(
                    client,
                    state,
                    stage / (stable(ident) + ".jsonl"),
                    project,
                    title,
                    rows,
                    ident,
                    None,
                )
                write_json_file(work / "journal.json", state)
            if memory:
                for name, scope, path in pending.values():
                    folder = Path.home() / ".claude/projects" / name
                    stage_memory(folder, scope, path.read_bytes().decode("utf-8"))
                    if not await client.migrate("MEMORY", {"memory": [name]}):
                        raise ValueError("Missing desktop memory acknowledgement")
        return compare(root, home, email)[0]
