import json
from pathlib import Path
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


def test_chooser(tmp_path):
    page = MagicMock()
    page.url = web.HOME
    chooser = page.wait_for_event.return_value
    chooser.element.owner_frame.return_value = page.main_frame
    composer = page.locator.return_value
    composer.evaluate.return_value = ""
    path = Path(tmp_path, "conversation-abc.json")
    web.compose(page, path)
    chooser.set_files.assert_called_once_with(str(path))
    composer.fill.assert_called_once_with(web.prompt(path.name))
    chooser.set_files.reset_mock()
    page.url = "https://chatgpt.com/c/existing"
    with pytest.raises(ValueError, match="fresh chat"):
        web.compose(page, path)
    chooser.set_files.assert_not_called()


def test_attachment_upgrade_resume_and_integrity(tmp_path, monkeypatch):
    import zipfile

    from test_attachments import PNG, image_chat

    chat = image_chat()
    refs = chat["mapping"]["m"]["message"]["metadata"]["attachments"]
    refs.extend(
        [{"id": "file-other", "name": "other.txt"}, {"id": "file-absent", "name": "missing.txt"}]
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
    assert web.read_json(folder / "missing.json")["c"][0]["name"] == "missing.txt"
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
    (path / group[0]["name"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        web.verify_batch(path, group)
