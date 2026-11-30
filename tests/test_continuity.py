import asyncio
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from chatgpt_exporter import load_archive
from continuity_archive import Archive, prepare
from continuity_desktop import Desktop, import_resources


def source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    data = json.loads(Path("examples/conversations.json").read_text())
    detail = data[0]
    nodes = detail["mapping"]
    nodes["other"] = {
        "parent": "question",
        "message": {"author": {"role": "assistant"}, "content": {"parts": ["alternate answer"]}},
    }
    nodes["hidden"] = {
        "parent": "other",
        "message": {"author": {"role": "tool"}, "content": {"parts": ["historical tool output"]}},
    }
    (root / "conversations.json").write_text(json.dumps(data))
    (root / "memories").mkdir()
    (root / "memories/memories.json").write_text(
        json.dumps({"memories": [{"content": "Fixture memory"}]})
    )
    return root


def test_prepare_branches_and_fts(tmp_path):
    root = source(tmp_path)
    plan = prepare(root, tmp_path / "bundle")
    assert plan["conversations"][0]["branches"] == ["answer", "hidden"]
    archive = Archive(tmp_path / "bundle")
    assert archive.search("historical")[0]["node_id"] == "hidden"
    assert (
        archive.get("demo-conversation") == json.loads((root / "conversations.json").read_text())[0]
    )
    assert archive.context["memories"] == ["Fixture memory"]


def test_sharded_zip(tmp_path):
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("conversations-000.json", Path("examples/conversations.json").read_bytes())
        archive.writestr("conversations-001.json", "[]")
        archive.writestr("attachments/file.txt", "bundled original")
    assert len(load_archive(path)) == 1
    prepare(path, tmp_path / "bundle")
    assert (tmp_path / "bundle/source/attachments/file.txt").read_text() == "bundled original"


@pytest.mark.skipif(not shutil.which("codex"), reason="requires installed desktop app-server")
def test_native_desktop_import_and_retry(tmp_path, monkeypatch):
    root = source(tmp_path)
    home = tmp_path / "isolated"
    profile = home / ".codex"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(profile))
    prepare(root, tmp_path / "bundle")
    archive = Archive(tmp_path / "bundle")

    async def exercise():
        async with Desktop(memory=True) as desktop:
            state = await import_resources(
                archive, desktop, destination="fixture", all_branches=True, memory=True
            )
            assert len(state["threads"]) == 2
            assert state["memory"]
            again = await import_resources(
                archive, desktop, destination="fixture", all_branches=True, memory=True
            )
            assert again == state

    asyncio.run(exercise())


def test_default_export_files_and_native_attachment(tmp_path, monkeypatch):
    import base64

    from test_attachments import PNG, image_chat

    from chatgpt_exporter import main

    path = tmp_path / "official.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("conversations.json", json.dumps([image_chat()]))
        z.writestr("files/file-image-picture.png", PNG)
    snapshot = tmp_path / "snapshot"
    assert main(["import", str(path), "--output", str(snapshot), "--no-progress"]) == 0
    bundle = tmp_path / "bundle"
    prepare(snapshot, bundle)
    archive = Archive(bundle)
    assert archive.verify()["files_verified"] >= 1
    item = next(i for i in archive.plan["assets"] if i["path"].endswith(".png"))
    assert base64.b64decode(archive.artifact(item["id"])["base64"]) == PNG
    if shutil.which("codex"):
        profile = tmp_path / "isolated/.codex"
        profile.mkdir(parents=True)
        monkeypatch.setenv("HOME", str(profile.parent))
        monkeypatch.setenv("CODEX_HOME", str(profile))

        async def check():
            async with Desktop() as client:
                state = await import_resources(archive, client, destination="test")
                thread = next(iter(state["threads"].values()))
                attachments = await client.call("thread/attachment/list", {"threadId": thread})
                assert item["id"] in {a["identityKey"] for a in attachments["data"]}

        asyncio.run(check())
    (bundle / item["path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="verification failed"):
        archive.verify()
