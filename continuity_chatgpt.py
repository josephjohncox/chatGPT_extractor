"""Prepare private JSON reference files for review and manual upload."""

import json
import tempfile
from pathlib import Path

from continuity_archive import Archive, stable
from continuity_native import inspect_snapshot, messages
from export_io import write_json_file, write_text_file
from openwebui_import import timestamp


def native_threads(sessions, names):
    for ident, path in sessions.items():
        # A rollout records one observed path. Never infer unobserved sibling branches.
        parent = stable("codex", ident, "root")
        nodes: dict[str, dict] = {
            parent: {"id": parent, "parent": None, "children": [], "message": None}
        }
        created = updated = None
        for position, (role, text, date) in enumerate(messages(path)):
            key = stable("codex", ident, position)
            when = timestamp(date)
            if when is not None:
                if created is None:
                    created = when
                updated = when
            nodes[parent]["children"].append(key)
            nodes[key] = {
                "id": key,
                "parent": parent,
                "children": [],
                "message": {
                    "id": key,
                    "author": {"role": role, "name": None, "metadata": {}},
                    "create_time": when,
                    "update_time": None,
                    "content": {"content_type": "text", "parts": [text]},
                    "metadata": {"codex_timestamp": date},
                    "recipient": "all",
                },
            }
            parent = key
        yield {
            "id": ident,
            "conversation_id": ident,
            "title": names.get(ident) or "Untitled",
            "create_time": created,
            "update_time": updated,
            "mapping": nodes,
            "current_node": parent,
        }


def package(root: Path, output: Path, *, native: bool, memories: bool, max_bytes: int):
    if output.exists() or output.is_relative_to(root):
        raise ValueError("Choose a new output folder outside the bundle with --output")
    if max_bytes < 1:
        raise ValueError("The target file size must be positive")
    notes = []
    if native:
        sessions, names, resources = inspect_snapshot(root)
        records = native_threads(sessions, names)
        if memories:
            notes = [path.read_text(encoding="utf-8") for path in resources.values()]
    else:
        archive = Archive(root)
        archive.verify()
        records = (archive.get(item["id"]) for item in archive.plan["conversations"])
        if memories:
            notes = archive.context["memories"]

    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "reference"
        stage.mkdir(mode=0o700)
        oversized = []
        batch: list[str] = []
        size = 3
        parts = count = 0

        def flush(*, final=False):
            nonlocal parts, size
            parts += 1
            name = (
                "conversations.json" if final and parts == 1 else f"conversations-{parts:04}.json"
            )
            write_text_file(stage / name, "[" + ",".join(batch) + "]\n")
            if size > max_bytes:
                oversized.append(name)
            batch.clear()
            size = 3

        for record in records:
            text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            length = len(text.encode("utf-8"))
            if batch and size + 1 + length > max_bytes:
                flush()
            size += length + bool(batch)
            batch.append(text)
            count += 1
        if batch:
            flush(final=True)
        if notes:
            write_json_file(stage / "memories.json", notes)
            if (stage / "memories.json").stat().st_size > max_bytes:
                oversized.append("memories.json")
        stage.rename(output)
    return {
        "output": str(output),
        "conversations": count,
        "parts": parts,
        "memory_entries": len(notes),
        "above_target_size": oversized,
    }
