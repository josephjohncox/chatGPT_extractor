import base64
import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from continuity_archive import Archive, prepare


def archive_zip(tmp_path, *, wrapped=False, instructions=None):
    path = tmp_path / "official.zip"
    prefix = "export/" if wrapped else ""
    with zipfile.ZipFile(path, "w") as archive:
        archive.write("examples/conversations.json", prefix + "conversations.json")
        archive.writestr(prefix + "files/file-id-report.txt", b"x" * 65538)
        archive.writestr(prefix + "memories/memories.json", '[{"content":"immutable fixture"}]')
        if instructions is not None:
            archive.writestr(prefix + "settings/custom_instructions.json", instructions)
    target = tmp_path / "bundle"
    prepare(path, target)
    return Archive(target)


def test_wrapped_export_keeps_memories(tmp_path):
    bundle = archive_zip(tmp_path, wrapped=True)
    assert bundle.context["memories"] == ["immutable fixture"]


def test_malformed_optional_instructions_do_not_block_archive(tmp_path):
    bundle = archive_zip(tmp_path, instructions="[]")
    assert bundle.plan["gaps"]["missing_or_unrecognized_instruction_text"] == 1
    assert bundle.get("demo-conversation")["mapping"]


def test_chunked_artifact_read_rejects_changed_or_truncated_bytes(tmp_path):
    bundle = archive_zip(tmp_path)
    item = next(entry for entry in bundle.plan["assets"] if entry["path"].endswith(".txt"))
    first = bundle.artifact(item["id"])
    assert len(base64.b64decode(first["base64"])) == 65536
    path = bundle.root / item["path"]
    path.write_bytes(b"y" * item["size"])
    with pytest.raises(ValueError, match="verification failed"):
        bundle.artifact(item["id"], first["next_offset"])
    path.write_bytes(b"x")
    with pytest.raises(ValueError, match="verification failed"):
        bundle.artifact(item["id"], first["next_offset"])


def test_verify_detects_missing_plan_entry_and_changed_context(tmp_path):
    bundle = archive_zip(tmp_path)
    original = bundle.plan["conversations"]
    bundle.plan["conversations"] = []
    with pytest.raises(ValueError):
        bundle.verify()
    bundle.plan["conversations"] = original
    (bundle.root / "context.json").write_text(
        json.dumps({"instructions": "changed", "memories": []})
    )
    with pytest.raises(ValueError):
        Archive(bundle.root).verify()


def test_wrapped_index_project_metadata_does_not_mutate_source(tmp_path):
    raw = json.loads(Path("examples/conversations.json").read_text())[0]
    payload = json.dumps(raw).encode()
    path = tmp_path / "wrapped.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("wrapper/project/chat.json", payload)
        archive.writestr(
            "wrapper/.export-index.json",
            json.dumps(
                {
                    "json:demo-conversation": {
                        "path": "project/chat.json",
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "project_id": "g-p-abc",
                        "project_name": "Research",
                    }
                }
            ),
        )
        archive.writestr("wrapper/project/stale.json", json.dumps(dict(raw, id="stale")))
    bundle = tmp_path / "bundle"
    plan = prepare(path, bundle)
    assert [(c["id"], c["project"]) for c in plan["conversations"]] == [
        ("demo-conversation", ("g-p-abc", "Research"))
    ]
    assert Archive(bundle).get("demo-conversation") == raw
