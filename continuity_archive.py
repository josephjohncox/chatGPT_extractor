"""Offline archive, lossless node lookup, and branch projections for desktop sessions."""

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from archive_backup import pack_directory, unpack_directory
from attachment_refs import discover_references
from attachments import AttachmentManager
from chatgpt_exporter import archive_records
from continuity_knowledge import evidence
from continuity_render import render_message
from export_config import attachment_limit
from export_io import write_json_file
from openwebui_artifacts import load_artifacts
from openwebui_citations import source_index
from openwebui_import import load_extras, project_for_chat, read_json, render_content, timestamp
from openwebui_reasoning import render_reasoning


def stable(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(parts, ensure_ascii=False)))


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


SIDECAR_DIRS = {"files", "assets", "attachments", "memories", "settings"}


def snapshot_root(directory):
    """Accept an enclosing export folder without treating its sidecars as independent inputs."""
    while not (directory / ".export-index.json").exists():
        children = [
            p for p in directory.iterdir() if not p.name.startswith(".") and p.name != "__MACOSX"
        ]
        if len(children) != 1 or not children[0].is_dir() or children[0].name in SIDECAR_DIRS:
            break
        directory = children[0]
    return directory


def records(directory):
    directory = snapshot_root(directory)
    index = directory / ".export-index.json"
    if index.exists():
        for key, entry in read_json(index).items():
            if key.startswith("json:"):
                path = (directory / entry["path"]).resolve()
                if (
                    not path.is_relative_to(directory.resolve())
                    or checksum(path) != entry["sha256"]
                ):
                    raise ValueError("Invalid path or checksum in export index")
                yield path, read_json(path)
    else:
        official = [
            path
            for path in directory.rglob("conversations*.json")
            if re.fullmatch(r"conversations(?:[-_]\d+)?\.json", path.name)
            and not set(path.relative_to(directory).parts[:-1]) & SIDECAR_DIRS
            and not any(p.startswith(".") for p in path.relative_to(directory).parts)
        ]
        if official and (
            len({p.parent for p in official}) > 1
            or len(official) > 1
            and any(p.name == "conversations.json" for p in official)
        ):
            raise ValueError("Ambiguous official conversation files")
        paths = sorted(official) or sorted(directory.rglob("*.json"))
        for path in paths:
            if any(
                p.startswith(".") or p in SIDECAR_DIRS
                for p in path.relative_to(directory).parts[:-1]
            ) or path.name.startswith("."):
                continue
            data = read_json(path)
            if official:
                for detail in archive_records(data):
                    yield path, detail
                continue
            if isinstance(data, dict) and "conversations" in data:
                data = data["conversations"]
            for detail in data if isinstance(data, list) else [data]:
                if isinstance(detail, dict) and "mapping" in detail:
                    yield path, detail


def history(detail):
    nodes = detail["mapping"]
    parents = {n["parent"] for n in nodes.values() if n.get("parent") is not None}
    checked = set()
    for leaf in nodes:
        seen = set()
        cursor = leaf
        while cursor is not None and cursor not in checked:
            if cursor not in nodes or cursor in seen:
                raise ValueError("Missing parent or cycle in source graph")
            seen.add(cursor)
            cursor = nodes[cursor].get("parent")
        checked.update(seen)
    leaves = [key for key in nodes if key not in parents]
    current = detail.get("current_node")
    if current is None:
        current = leaves[-1] if leaves else None
    if current is not None and current not in nodes:
        raise ValueError("Selected node is absent")
    return list(dict.fromkeys([current, *leaves])) if current else []


def lineage(nodes, leaf):
    chain = []
    while leaf is not None:
        chain.append(leaf)
        leaf = nodes[leaf].get("parent")
    return reversed(chain)


def file_nodes(detail, files, stage):
    """A shared upload can occur on multiple nodes, even when the asset manifest deduplicates it."""
    result: dict[str, list[str]] = {}
    by_key: dict[str, list[str]] = {}
    for item in files:
        path = str(item.path.relative_to(stage))
        ref = item.metadata["chatgpt_reference"]
        if ref["kind"] == "canvas":
            # The exporter materializes the selected branch's final Canvas and its history.
            if detail.get("current_node"):
                result.setdefault(detail["current_node"], []).append(path)
        else:
            by_key.setdefault(item.metadata["chatgpt_asset_id"], []).append(path)
    if by_key:
        for key, node in detail["mapping"].items():
            refs = discover_references(
                {"id": detail.get("id") or detail["conversation_id"], "mapping": {key: node}}
            )
            for ref in refs:
                if ref.key in by_key:
                    result.setdefault(key, []).extend(by_key[ref.key])
    return result


def body(msg):
    content = msg.get("content") or {}
    return render_reasoning(msg, render_content(content, "source")) or json.dumps(
        content, ensure_ascii=False
    )


def project_thread(detail, leaf, project, references, *, formatted=True):
    sources = {}
    nodes = detail["mapping"]
    cid = detail.get("conversation_id") or detail["id"]
    sid = stable("chatgpt", cid, leaf)
    rows: list[dict] = []
    pending = []
    parent = None
    for key in lineage(nodes, leaf):
        msg = nodes[key].get("message")
        if not msg:
            continue
        role = (msg.get("author") or {}).get("role")
        if formatted:
            sources.update(source_index(msg.get("metadata")))
        # Keep non-dialogue nodes as evidence, never as executable tool/system messages.
        if role not in ("user", "assistant") or (msg.get("metadata") or {}).get(
            "is_visually_hidden_from_conversation"
        ):
            if role == "tool":
                pending.append(f"[Archived tool result, source node {key}]\n{body(msg)}")
            else:
                pending.append(
                    f"[Archived {role or 'unknown'} node {key}; original available via get_node]"
                )
            continue
        value = body(msg)
        if (
            formatted
            and role == "assistant"
            and (msg.get("content") or {}).get("content_type") != "code"
        ):
            value = render_message(value, sources, project)
        if pending:
            value = "\n\n".join([*pending, value])
            pending.clear()
        date = timestamp(msg.get("create_time"))
        label = datetime.fromtimestamp(date, UTC).isoformat() if date is not None else None
        if label:
            value = f"[Source date {label}]\n{value}"
        if not rows and references:
            value += "\n\nArchived files (local paths):\n" + "\n".join(references)
        uid = stable(sid, key)
        message = {"role": role, "content": value}
        if role == "assistant":
            message.update(
                id="msg_" + uid,
                model="chatgpt-archive",
                type="message",
                content=[{"type": "text", "text": value}],
                stop_reason="end_turn",
            )
        row = dict(
            type=role, uuid=uid, parentUuid=parent, sessionId=sid, cwd=str(project), message=message
        )
        if label:
            row["timestamp"] = label
        rows.append(row)
        parent = uid
    if rows and pending:
        suffix = "\n\n" + "\n\n".join(pending)
        last = rows[-1]["message"]
        if last["role"] == "user":
            last["content"] += suffix
        else:
            last["content"][0]["text"] += suffix
    return rows


def prepare(source, target):
    source, target = source.resolve(), target.resolve()
    if not source.exists():
        raise ValueError(f"Source does not exist: {source}")
    paths = f"Source: {source}\nBundle: {target}"
    if target.is_relative_to(source):
        raise ValueError(
            f"{paths}\nThe bundle must be outside the source. "
            "Pass a sibling directory as the second argument or change bundle in mise.local.toml."
        )
    if target.exists():
        if not target.is_dir():
            raise ValueError(f"{paths}\nThe bundle path is a file. Choose a new directory.")
        if all(
            (target / name).is_file() for name in ("archive.sqlite", "plan.json", "context.json")
        ):
            raise ValueError(
                f"{paths}\nA prepared bundle already exists. If this is the intended snapshot, "
                "run mise run continuity:verify -- "
                + shlex.quote(str(target))
                + " and continue with that bundle. For a different snapshot, choose a new path."
            )
        if any(target.iterdir()):
            raise ValueError(
                f"{paths}\nThe bundle directory contains files. "
                "Pass a new directory as the second argument or change bundle in mise.local.toml."
            )
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "bundle"
        stage.mkdir(mode=0o700)
        archive = stage / "source"
        if source.is_dir():
            backup = Path(temp) / "snapshot.zip"
            pack_directory(source, backup)
            unpack_directory(backup, archive)
            backup.unlink()
        elif zipfile.is_zipfile(source):
            unpack_directory(source, archive)
        else:
            archive.mkdir()
            shutil.copyfile(source, archive / "conversations.json")
            for name in ("files", "assets", "attachments", "memories", "settings"):
                neighbor = source.parent / name
                if neighbor.is_dir():
                    if target.is_relative_to(neighbor):
                        raise ValueError("Choose a bundle outside the sidecar directory")
                    backup = Path(temp) / (name + ".zip")
                    pack_directory(neighbor, backup)
                    unpack_directory(backup, archive / name)
                    backup.unlink()
        archive = snapshot_root(archive)
        asset_root = archive
        if (
            not (archive / ".export-index.json").exists()
            and not (archive / ".chatgpt-assets/manifest.json").exists()
        ):
            asset_root = stage / "resolved"
            candidates = records(archive)
            # Resolve loose files from the frozen copy. ZIP readers also match sandbox artifact names.
            asset_source = (
                source
                if source.is_file() and zipfile.is_zipfile(source)
                else archive / "conversations.json"
            )
            with AttachmentManager(
                asset_root, offline_source=asset_source, max_bytes=attachment_limit(os.environ)
            ) as manager:
                for _, detail in candidates:
                    manager.process(detail)
                manager.finish()
        assets = load_artifacts(asset_root)
        memory = archive / "memories/memories.json"
        instructions = archive / "settings/custom_instructions.json"
        extras, prompt, context_gaps = [], None, {}
        if memory.exists():
            try:
                extras, _ = load_extras(archive, True, None)
            except ValueError:
                context_gaps["unrecognized_memory_snapshot"] = 1
        if instructions.exists():
            try:
                settings = read_json(instructions)
                if not isinstance(settings, dict) or settings.get("enabled") is not False:
                    _, prompt = load_extras(archive, False, "system")
            except ValueError:
                context_gaps["missing_or_unrecognized_instruction_text"] = 1
        setup = dict(memories=[item["content"] for _, _, item in extras], instructions=prompt)
        write_json_file(stage / "context.json", setup)
        gaps = {**assets.gaps, **context_gaps}
        partial = sum(entry.get("outcome") == "partial" for entry in assets.assets.values())
        if partial:
            gaps["partial"] = partial
        manifest: dict[str, Any] = dict(version=1, conversations=[], assets=[], gaps=gaps)
        manifest["context_sha256"] = checksum(stage / "context.json")
        for item in assets.files:
            manifest["assets"].append(
                dict(
                    id=item.key,
                    path=str(item.path.relative_to(stage)),
                    sha256=item.sha256,
                    size=item.size,
                )
            )
        if not (archive / ".export-index.json").exists():
            # Official archives also contain orphaned binaries without message references.
            official_zip = source.is_file() and zipfile.is_zipfile(source)
            tracked = {item["path"] for item in manifest["assets"]}
            for path in sorted(archive.rglob("*")):
                if not path.is_file():
                    continue
                if not official_zip and path.relative_to(archive).parts[0] not in {
                    "files",
                    "assets",
                    "attachments",
                }:
                    continue
                rel = str(path.relative_to(stage))
                if rel not in tracked and not re.fullmatch(
                    r"conversations(?:[-_]\d+)?\.json", path.name
                ):
                    manifest["assets"].append(
                        dict(
                            id=stable("bundle-file", rel),
                            path=rel,
                            sha256=checksum(path),
                            size=path.stat().st_size,
                        )
                    )
        db = sqlite3.connect(stage / "archive.sqlite")
        try:
            db.executescript("""
                CREATE TABLE conversation(id TEXT PRIMARY KEY, raw TEXT NOT NULL);
                CREATE TABLE evidence(kind TEXT, cid TEXT, node TEXT, project TEXT, observed REAL, passage TEXT);
                CREATE VIRTUAL TABLE messages USING fts5(conversation_id UNINDEXED,node_id UNINDEXED,role UNINDEXED,text);
            """)
            index_path = archive / ".export-index.json"
            entries = read_json(index_path) if index_path.exists() else {}
            for path, detail in records(archive):
                cid = detail.get("conversation_id") or detail.get("id")
                if not isinstance(cid, str) or not cid:
                    raise ValueError("Conversation missing ID")
                db.execute(
                    "INSERT INTO conversation VALUES (?,?)",
                    (cid, json.dumps(detail, ensure_ascii=False)),
                )
                project = project_for_chat(detail, path, archive, entries.get(f"json:{cid}"))
                for key, node in detail["mapping"].items():
                    msg = node.get("message")
                    if msg:
                        evidence(db, cid, key, msg, project[0] if project else None)
                        db.execute(
                            "INSERT INTO messages VALUES (?,?,?,?)",
                            (cid, key, (msg.get("author") or {}).get("role"), body(msg)),
                        )
                refs = set(assets.conversations.get(cid, []))
                files = [item for item in assets.files if item.metadata["chatgpt_asset_id"] in refs]
                manifest["conversations"].append(
                    dict(
                        id=cid,
                        title=detail.get("title") or "Untitled",
                        created=detail.get("create_time"),
                        updated=detail.get("update_time"),
                        project=project,
                        nodes=len(detail["mapping"]),
                        source_sha256=hashlib.sha256(
                            json.dumps(detail, ensure_ascii=False).encode()
                        ).hexdigest(),
                        branches=history(detail),
                        files=[str(item.path.relative_to(stage)) for item in files],
                        file_nodes=file_nodes(detail, files, stage),
                    )
                )
            if not manifest["conversations"]:
                raise ValueError("No conversations found. Use an export in JSON format.")
            db.commit()
        finally:
            db.close()
        write_json_file(stage / "plan.json", manifest)
        stage.rename(target)
    return manifest


class Archive:
    def __init__(self, bundle):
        self.root = Path(bundle).resolve()
        self.plan = read_json(self.root / "plan.json")
        self.context = read_json(self.root / "context.json")
        self._verified_files: dict[str, tuple[int, ...]] = {}

    def query(self, sql, params):
        with sqlite3.connect((self.root / "archive.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            return db.execute(sql, params).fetchall()

    def get(self, conversation_id):
        found = self.query("SELECT raw FROM conversation WHERE id=?", (conversation_id,))
        if not found:
            raise ValueError("Conversation not found")
        return json.loads(found[0][0])

    def search(self, query, limit=20):
        return [
            dict(conversation_id=c, node_id=n, role=r, excerpt=t)
            for c, n, r, t in self.query(
                "SELECT conversation_id,node_id,role,snippet(messages,3,'[',']',' … ',24) FROM messages WHERE messages MATCH ? ORDER BY rank LIMIT ?",
                (query, max(1, min(limit, 100))),
            )
        ]

    def artifact(self, artifact_id, offset=0):
        item = next((item for item in self.plan["assets"] if item["id"] == artifact_id), None)
        if item is None or not isinstance(offset, int) or not 0 <= offset <= item["size"]:
            raise ValueError("Unknown artifact or invalid offset")
        path = (self.root / item["path"]).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Invalid artifact path")
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            stamp = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            if stat.st_size != item["size"]:
                raise ValueError("Asset verification failed")
            if self._verified_files.get(artifact_id) != stamp:
                if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                    raise ValueError("Asset verification failed")
            stream.seek(offset)
            length = min(64 * 1024, item["size"] - offset)
            chunk = stream.read(length)
            after = os.fstat(stream.fileno())
            if (
                len(chunk) != length
                or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != stamp[2:]
            ):
                raise ValueError("Asset verification failed during read")
            self._verified_files[artifact_id] = stamp
        end = offset + len(chunk)
        return {
            **item,
            "base64": base64.b64encode(chunk).decode(),
            "next_offset": end if end < item["size"] else None,
        }

    def verify(self):
        if (
            "context_sha256" in self.plan
            and checksum(self.root / "context.json") != self.plan["context_sha256"]
        ):
            raise ValueError("Archived context verification failed")
        with sqlite3.connect((self.root / "archive.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            planned_ids = [c["id"] for c in self.plan["conversations"]]
            stored_ids = {cid for (cid,) in db.execute("SELECT id FROM conversation")}
            if len(planned_ids) != len(stored_ids) or set(planned_ids) != stored_ids:
                raise ValueError("Archived conversation inventory verification failed")
            for item in self.plan["conversations"]:
                row = db.execute(
                    "SELECT raw FROM conversation WHERE id=?", (item["id"],)
                ).fetchone()
                if not row or hashlib.sha256(row[0].encode()).hexdigest() != item["source_sha256"]:
                    raise ValueError("Archived conversation verification failed")
        for item in self.plan["assets"]:
            path = (self.root / item["path"]).resolve()
            if not path.is_relative_to(self.root) or checksum(path) != item["sha256"]:
                raise ValueError("Asset verification failed")
        return {"files_verified": len(self.plan["assets"]), "gaps": self.plan["gaps"]}
