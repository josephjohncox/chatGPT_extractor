import hashlib
import json
import os
import zipfile

import pytest
from test_continuity import source

import continuity
from continuity_archive import prepare
from continuity_threads import acquire_queue
from openwebui_import import main as import_web
from openwebui_import import read_json


def test_pack_scope_and_evidence(tmp_path):
    export = source(tmp_path)
    path = export / "conversations.json"
    item = read_json(path)[0]
    item.update(project_id="g-p-abc", _folder_name="Design")
    item["mapping"]["question"]["message"]["content"]["parts"] = [
        "I prefer sketches. We decided to ship."
    ]
    path.write_text(
        json.dumps([item, dict(item, id="private", project_id=None, title="Private project")])
    )
    bundle = tmp_path / "bundle"
    prepare(export, bundle)
    args = ["pack", str(bundle)]
    assert continuity.main(args) == 0
    folder = next((tmp_path / "bundle-pack").iterdir())
    assert "Fixture memory" in (folder / "profile.md").read_text()
    assert "I prefer sketches" in (folder / "profile.md").read_text()
    assert "decision" in (folder / "g-p-abc.md").read_text()
    out = tmp_path / "shared"
    assert continuity.main(args + ["--project", "g-p-abc", "--output", str(out)]) == 0
    data = next(out.rglob("context.json")).read_text()
    assert "Private project" not in data and "Fixture memory" not in data
    assert "alternate answer" not in data and "historical tool output" not in data
    assert continuity.main(args + ["--project", "unknown"]) == 1
    assert continuity.main(args + ["--output", str(bundle)]) == 1


def test_setup_fast_and_resume(tmp_path):
    export = source(tmp_path)
    settings = export / "settings"
    settings.mkdir()
    task = dict(
        id="a",
        title="Review",
        prompt="Review the week",
        schedule="FREQ=WEEKLY;BYDAY=FR",
        is_enabled=True,
        default_timezone="America/Los_Angeles",
        token="excluded",
    )
    (settings / "continuity-setup.json").write_text(
        json.dumps(
            dict(
                routines=[task, dict(task, id="b", schedule_status="paused")],
                plugins=[],
                connections=[dict(id="app", name="App", token="excluded")],
            )
        )
    )
    (settings / "custom_instructions.json").write_text(
        json.dumps(dict(about_model_message="Use tables"))
    )
    bundle = tmp_path / "bundle"
    prepare(export, bundle)
    args = ["threads", str(bundle), "--fast"]
    assert continuity.main(args) == 0
    folder = next((tmp_path / "bundle-threads").iterdir())
    normal = (folder / "fast.json").read_bytes()
    assert continuity.main(args + ["--setup"]) == 0
    setup = folder / "setup"
    jobs = read_json(setup / "fast.json")
    assert len(jobs) == 5
    for job in jobs:
        data = (setup / job["files"][0]["path"]).read_bytes()
        assert b"excluded" not in data
        assert hashlib.sha256(data).hexdigest() == job["thread"]
    assert "America/Los_Angeles" in (setup / jobs[-2]["files"][0]["path"]).read_text()
    assert "recreate this active task" in jobs[-2]["prompt"]
    assert "Keep this routine inactive" in jobs[-1]["prompt"]
    (setup / "receipts.json").write_text(
        json.dumps({jobs[-2]["thread"]: "https://chatgpt.com/c/saved"})
    )
    assert continuity.main(args + ["--setup", "routines"]) == 0
    assert read_json(setup / "fast.json") == jobs[-1:]
    assert (folder / "fast.json").read_bytes() == normal
    assert "--setup routines" in (setup / "COMPUTER_USE.md").read_text()
    assert continuity.main(args + ["--setup", "memories", "--attachments"]) == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock")
def test_queue_lock_contention(tmp_path):
    path = tmp_path / ".lock"
    with path.open("a") as second:
        with path.open("a") as first:
            acquire_queue(first, 0)
            with pytest.raises(ValueError, match=f"Queue busy.*PID {os.getpid()}"):
                acquire_queue(second, 0)
        acquire_queue(second, 0)


def test_whole_export_loose_files_across_chats(tmp_path, monkeypatch):
    archive = tmp_path / "full.zip"
    item = read_json(source(tmp_path) / "conversations.json")[0]
    item.update(create_time=1700000000, update_time=1700000001)
    item["mapping"]["question"]["message"]["metadata"] = {
        "attachments": [{"id": "file-abc", "name": "Draft.docx"}]
    }
    item["mapping"]["answer"]["message"]["content"]["parts"] = [
        "[Editable](sandbox:/mnt/data/Draft.docx)"
    ]
    other = dict(
        item,
        id="other",
        mapping={
            "answer": {
                "parent": None,
                "message": {
                    "author": {"role": "assistant"},
                    "content": {"parts": ["[Report](sandbox:/mnt/data/plot.svg)"]},
                },
            }
        },
    )
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("export/conversations.json", json.dumps([item, other]))
        z.writestr("export/file-abc", b"DOCX")
        z.writestr("export/subdir/plot.svg", b"SVG")
        z.writestr("export/subdir/unrelated.pdf", b"unrelated")
    report = tmp_path / "report.json"
    assert (
        import_web([str(archive), "--no-all", "--canvas-notes", "--attachment-report", str(report)])
        == 0
    )
    rows = read_json(report)
    assert {r["status"] for r in rows} == {"matched"}
    assert len({r["asset"] for r in rows}) == 2
    assert {r["conversation"] for r in rows} == {"demo-conversation", "other"}
    root = tmp_path / "bundle"
    prepare(archive, root)
    assert continuity.main(["threads", str(root), "--attachments", "--fast", "--pack"]) == 0
    folder = next((tmp_path / "bundle-threads").iterdir())
    assert read_json(folder / "missing.json") == {}
    first, second = read_json(folder / "fast.json")
    assert len(first["keys"]) == 2
    state = folder / "receipts.json"
    state.write_text(json.dumps(dict.fromkeys(first["keys"])))
    args = ["threads", str(root), "--attachments", "--fast", "--pack"]
    assert continuity.main(args) == 0
    assert [job["thread"] for job in read_json(folder / "fast.json")] == [second["thread"]]
    url = "https://chatgpt.com/c/imported"
    monkeypatch.setattr("builtins.input", lambda _: url)
    assert continuity.main(["threads", str(root), "--reconcile"]) == 0
    assert read_json(state) == dict.fromkeys(first["keys"], url)
    state.write_text(json.dumps({first["thread"]: url, first["keys"][1]: None}))
    monkeypatch.setattr("builtins.input", lambda _: "retry")
    assert continuity.main(["threads", str(root), "--reconcile"]) == 0
    assert read_json(state) == {first["thread"]: url}
    assert continuity.main(args) == 0
    resumed = read_json(folder / "fast.json")[0]
    assert resumed["opening"] is False and resumed["keys"] == first["keys"][1:]
