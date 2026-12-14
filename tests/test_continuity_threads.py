import json
from unittest.mock import MagicMock

import pytest
from test_continuity import source
from test_continuity_native import profiles

import continuity
import continuity_threads as web
from continuity_archive import prepare


def test_queue_and_resume(tmp_path, monkeypatch):
    export = source(tmp_path)
    path = export / "conversations.json"
    record = json.loads(path.read_text())[0]
    rows = [
        dict(record, id="old"),
        dict(record, id="unknown", create_time=None, update_time=None),
        dict(record, id="new", update_time=100),
        dict(record, id="second", create_time=50, update_time=None),
    ]
    path.write_text(json.dumps(rows))
    root = tmp_path / "bundle"
    prepare(export, root)
    args = ["threads", str(root)]
    assert continuity.main(args) == 0
    folder = next((tmp_path / "bundle-threads").iterdir())
    queue = web.read_json(folder / "queue.json")
    assert [item["id"] for item in queue] == ["new", "second", "old", "unknown"]
    first = queue[0]
    directory = folder / first["key"]
    assert web.read_json(directory / first["file"]) == [rows[2]]
    assert first["file"] in (directory / "prompt.txt").read_text()
    assert continuity.main(args + ["--output", str(root)]) == 1
    compose = MagicMock()
    monkeypatch.setattr(web, "compose", compose)
    answers = iter(
        [
            "",
            "https://chatgpt.com.evil/c/new",
            "https://chatgpt.com/c/new",
            "https://chatgpt.com/c/new",
            "https://chatgpt.com/c/second",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    for _ in range(3):
        assert continuity.main(args + ["--limit", "1", "--run"]) == 0
    assert compose.call_count == 2
    assert list(web.read_json(folder / "receipts.json").values()) == [
        "https://chatgpt.com/c/new",
        "https://chatgpt.com/c/second",
    ]
    monkeypatch.setenv("CONTINUITY_DEST", "second")
    monkeypatch.setenv("CONTINUITY_DESTINATIONS", '[second]\naccount="someone@example.com"')
    assert continuity.main(args) == 0
    assert len(list(folder.parent.iterdir())) == 2


def test_native_queue(tmp_path, monkeypatch):
    profiles(tmp_path, monkeypatch)
    assert continuity.main(["threads", "--native"]) == 0
    path = next((tmp_path / "capture-threads").rglob("conversation-*.json"))
    record = web.read_json(path)[0]
    assert record["title"] == "Title"
    assert record["mapping"][record["current_node"]]["message"]["content"]["parts"] == [
        "local assistant"
    ]


def test_computer_use_keeps_signed_in_tab(tmp_path, monkeypatch):
    root = tmp_path / "bundle"
    prepare(source(tmp_path), root)
    open_tab = MagicMock()
    monkeypatch.setattr(web.webbrowser, "open_new_tab", open_tab)
    monkeypatch.setattr("builtins.input", lambda _: "https://chatgpt.com/c/result")
    assert continuity.main(["threads", str(root), "--computer-use", "--limit", "1"]) == 0
    open_tab.assert_not_called()
    folder = next((tmp_path / "bundle-threads").iterdir())
    assert "--computer-use --limit 1" in (folder / "COMPUTER_USE.md").read_text()
    assert "last three substantive results" in next(folder.rglob("prompt.txt")).read_text()


def test_attachment_upgrade_resume_and_integrity(tmp_path, monkeypatch):
    import zipfile

    from test_attachments import PNG, image_chat

    chat = image_chat()
    refs = chat["mapping"]["m"]["message"]["metadata"]["attachments"]
    refs.extend(
        [{"id": "file-other", "name": "other.txt"}, {"id": "file-absent", "name": "missing.txt"}]
    )
    # A second mention of the same upload via sandbox filename should match the manifest.
    chat["mapping"]["m"]["message"]["content"]["parts"].append(
        "[Photo](sandbox:/mnt/data/picture.png)"
    )
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as source_zip:
        source_zip.writestr("conversations.json", json.dumps([chat]))
        source_zip.writestr("files/file-image-picture.png", PNG)
        source_zip.writestr("files/file-other-other.txt", "notes")
        source_zip.writestr("files/orphan.txt", "exclude")
    root = tmp_path / "bundle"
    prepare(archive, root)
    args = ["threads", str(root), "--run"]
    url = "https://chatgpt.com/c/first"
    compose = MagicMock()
    monkeypatch.setattr(web.webbrowser, "open_new_tab", MagicMock())
    monkeypatch.setattr(web, "compose", compose)
    answers = iter([url, "done", "", "done"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert continuity.main(args) == 0
    args.extend(["--attachments", "--batch-size", "1"])
    assert continuity.main(args) == 0
    folder = next((tmp_path / "bundle-threads").iterdir())
    (item,) = web.read_json(folder / "queue.json")
    assert item["existing_chat"] == url
    assert len(item["batches"]) == 2
    assert [row["name"] for row in web.read_json(folder / "missing.json")["c"]] == ["missing.txt"]
    assert compose.call_count == 3
    for call in compose.call_args_list[1:]:
        _, path, target, group = call.args
        assert target == url and len(group) == 1
        assert group[0]["nodes"] == ["m"]
        assert group[0]["name"] in path.with_suffix(".txt").read_text()
        assert (path / group[0]["name"]).read_bytes() in (PNG, b"notes")
    assert continuity.main(args) == 0
    assert compose.call_count == 3
    assert continuity.main(args) == 0
    assert web.read_json(folder / "queue.json") == []
    recovered = tmp_path / "recovered"
    recovered.mkdir()
    (recovered / "missing.txt").write_text("recovered")
    assert continuity.main(["threads", str(root), "--attachment-dir", str(recovered)]) == 0
    (updated,) = web.read_json(folder / "queue.json")
    assert len(updated["batches"]) == 1 and updated["existing_chat"] == url
    assert (
        "last three substantive results"
        in (folder / updated["key"] / (updated["batches"][0]["key"] + ".txt")).read_text()
    )
    assert web.read_json(folder / "missing.json") == {}
    (path / group[0]["name"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        web.verify_batch(path, group)


def test_fast_combines_or_packs_files_and_reuses_chat(tmp_path):
    import zipfile

    from test_attachments import PNG, image_chat

    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("conversations.json", json.dumps([image_chat()]))
        z.writestr("files/file-image-picture.png", PNG)
    root = tmp_path / "bundle"
    prepare(archive, root)
    args = ["threads", str(root), "--attachments", "--fast"]
    assert continuity.main(args) == 0
    folder = next((tmp_path / "bundle-threads").iterdir())
    (job,) = web.read_json(folder / "fast.json")
    assert job["opening"] and len(job["files"]) == len(job["keys"]) == 2
    assert continuity.main(args + ["--pack"]) == 0
    (packed,) = web.read_json(folder / "fast.json")
    (upload,) = packed["files"]
    with zipfile.ZipFile(folder / upload["path"]) as z:
        graph, picture = z.namelist()
        assert json.loads(z.read(graph)) == [image_chat()]
        assert z.read(picture) == PNG
    web.write_json_file(folder / "receipts.json", {job["thread"]: "https://chatgpt.com/c/known"})
    assert continuity.main(args) == 0
    (resumed,) = web.read_json(folder / "fast.json")
    assert not resumed["opening"] and resumed["files"] == job["files"][1:]
