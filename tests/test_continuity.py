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


def test_personal_context_api_and_knowledge_dates(tmp_path):
    from continuity import tools_for

    root = source(tmp_path)
    path = root / "conversations.json"
    data = json.loads(path.read_text())
    first = data[0]["mapping"]["question"]["message"]
    first["content"]["parts"] = ["I prefer short answers.\nWe decided to read this book."]
    first["create_time"] = 1700000000
    path.write_text(json.dumps(data))
    prepare(root, tmp_path / "bundle")
    tools = tools_for(Archive(tmp_path / "bundle"))
    preferences = tools["get_preferences"][2]()
    assert preferences["evidence"][0]["node_id"] == "question"
    assert not tools["knowledge_as_of"][2]("2020-01-01")
    assert len(tools["knowledge_as_of"][2]("2025-01-01")) == 2
    assert tools["recall"][2]("fixture")["memories"] == ["Fixture memory"]


def test_plugin_and_connection_bootstrap(tmp_path, monkeypatch):
    from continuity_desktop import apply

    class Stub:
        def __init__(self):
            self.installs = []

        async def call(self, method, params):
            if method == "account/read":
                return {"account": {"type": "chatgpt", "email": "dest@example.org"}}
            if method == "plugin/installed":
                return {
                    "marketplaces": [
                        {
                            "name": "catalog",
                            "plugins": [{"installed": True, "name": p} for p in self.installs],
                        }
                    ]
                }
            if method == "app/installed":
                return {"apps": [{"id": "docs", "enabled": True, "callable": False}]}
            if method == "plugin/install":
                self.installs.append(params["pluginName"])
                return {
                    "appsNeedingAuth": [{"id": "docs", "installUrl": "https://chatgpt.com/example"}]
                }
            if method == "app/read":
                return {"apps": [{"id": "docs", "installUrl": "https://chatgpt.com/example"}]}
            raise AssertionError(method)

    async def exercise():
        desktop = Stub()
        bundle = tmp_path / "bundle"
        prepare(source(tmp_path), bundle)
        archive = Archive(bundle)
        archive.plan["conversations"] = []
        monkeypatch.setenv("HOME", str(tmp_path))
        setup = {
            "plugins": [{"name": "docs", "marketplace": "catalog"}],
            "connections": [{"id": "docs", "enabled": True}],
        }
        with pytest.raises(ValueError, match="destination email"):
            await apply(archive, desktop, email="wrong@example.org", setup=setup)
        for _ in range(2):
            state = await apply(archive, desktop, email="dest@example.org", setup=setup)
            assert state["connectionsNeedingSetup"] == ["docs"]
            assert state["connectionUrls"] == {"docs": "https://chatgpt.com/example"}
        assert desktop.installs == ["docs"]

    asyncio.run(exercise())


@pytest.mark.skipif(not shutil.which("codex"), reason="requires desktop app-server")
def test_branch_file_scope_and_destination_receipts(tmp_path, monkeypatch):
    from test_attachments import PNG, image_chat

    from continuity_desktop import migration_key
    from continuity_verify import verify_destination

    detail = image_chat()
    detail["mapping"]["sibling"] = {
        "parent": None,
        "message": {"author": {"role": "user"}, "content": {"parts": ["Independent branch"]}},
    }
    source = tmp_path / "original.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.writestr("conversations.json", json.dumps([detail]))
        z.writestr("files/file-image-picture.png", PNG)
    profile = tmp_path / "isolated/.codex"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(profile.parent))
    monkeypatch.setenv("CODEX_HOME", str(profile))
    bundle = tmp_path / "bundle"
    prepare(source, bundle)
    archive = Archive(bundle)
    email = "fixture@example.com"

    async def exercise():
        async with Desktop() as client:
            state = await import_resources(
                archive, client, destination=email, all_branches=True, conversation_ids=["c"]
            )
            exports = []
            for sid, receipt in state["receipts"].items():
                ident = state["threads"][sid]
                attachments = await client.call("thread/attachment/list", {"threadId": ident})
                assert bool(attachments["data"]) == (receipt["leaf"] == "m")
                stage = (
                    profile.parent
                    / ".claude/projects"
                    / ("continuity-" + migration_key(bundle, email))
                )
                row = json.loads((stage / (sid + ".jsonl")).read_text())
                text = row["message"]["content"]
                assert ("Archived files" in text) == (receipt["leaf"] == "m")
                exports.append(
                    {
                        "id": "dest-" + sid,
                        "title": receipt["title"],
                        "current_node": "reply",
                        "mapping": {
                            "first": {
                                "parent": None,
                                "message": {
                                    "author": {"role": "user"},
                                    "content": {"parts": [text]},
                                },
                            },
                            "reply": {
                                "parent": "first",
                                "message": {
                                    "author": {"role": "assistant"},
                                    "content": {"parts": ["continued"]},
                                },
                            },
                        },
                    }
                )
            return exports

    data = asyncio.run(exercise())
    target = tmp_path / "destination.json"
    target.write_text(json.dumps(data))
    assert verify_destination(bundle, target, email)["complete"]
    target.write_text(json.dumps([*data, dict(data[0], id="duplicate")]))
    result = verify_destination(bundle, target, email)
    assert not result["complete"] and {c["status"] for c in result["checks"]} == {
        "ambiguous",
        "verified",
    }
    data[0]["mapping"]["first"]["message"]["content"]["parts"] = ["different"]
    target.write_text(json.dumps(data))
    assert {c["status"] for c in verify_destination(bundle, target, email)["checks"]} == {
        "missing",
        "verified",
    }


@pytest.mark.skipif(
    not shutil.which("mise") or not shutil.which("codex"), reason="requires mise and Codex"
)
def test_registered_mcp_runs_from_outside_checkout(tmp_path, monkeypatch):
    import subprocess

    from continuity import register_mcp

    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(profile))
    bundle = tmp_path / "bundle with spaces"
    prepare(source(tmp_path), bundle)
    register_mcp(bundle)
    register_mcp(bundle)
    servers = json.loads(subprocess.check_output(["codex", "mcp", "list", "--json"]))
    server = next(s for s in servers if s["name"].startswith("continuity-"))
    transport = server["transport"]
    assert Path(transport["command"]).name.startswith("mise")
    result = subprocess.run(
        [transport["command"], *transport["args"]],
        input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
        text=True,
        capture_output=True,
        cwd=tmp_path,
        timeout=60,
        check=True,
    )
    assert "get_node" in {t["name"] for t in json.loads(result.stdout)["result"]["tools"]}


@pytest.mark.skipif(not shutil.which("codex"), reason="requires installed desktop app-server")
def test_resume_full_thread_with_overflow_files(tmp_path, monkeypatch):
    root = source(tmp_path)
    files = root / "files"
    files.mkdir()
    for i in range(203):
        (files / f"{i:03}.txt").write_text(str(i))
    bundle = tmp_path / "bundle"
    prepare(root, bundle)
    archive = Archive(bundle)
    item = archive.plan["conversations"][0]
    # Simulate a legacy archive with all files scoped to one conversation.
    item.pop("file_nodes", None)
    item["files"] = [asset["path"] for asset in archive.plan["assets"]]
    assert len(item["files"]) == 203
    profile = tmp_path / "isolated/.codex"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(profile.parent))
    monkeypatch.setenv("CODEX_HOME", str(profile))

    async def exercise():
        async with Desktop() as client:
            migrate = client.migrate
            imported = []

            async def interrupt_after_primary(kind, details):
                if imported:
                    raise RuntimeError("simulate interruption")
                result = await migrate(kind, details)
                imported.extend(result)
                return result

            with monkeypatch.context() as patch:
                patch.setattr(client, "migrate", interrupt_after_primary)
                with pytest.raises(RuntimeError, match="simulate interruption"):
                    await import_resources(archive, client, destination="fixture")
            state = await import_resources(archive, client, destination="fixture")
            primary, second, third = state["threads"].values()
            assert primary == imported[0]["target"]
            identities = []
            for thread, count in [(primary, 100), (second, 100), (third, 3)]:
                result = await client.call(
                    "thread/attachment/list", {"threadId": thread, "limit": 100}
                )
                assert len(result["data"]) == count
                identities.extend(entry["identityKey"] for entry in result["data"])
            assert set(identities) == {asset["id"] for asset in archive.plan["assets"]}
            for part, receipt in enumerate(list(state["receipts"].values())[1:], 2):
                assert receipt["parent_thread"] == primary
                assert receipt["attachment_part"] == part
            # Reproduce interruption after Desktop saved the thread, before the receipt.
            journal = next((bundle / "desktop").glob("*/journal.json"))
            journal.write_text(json.dumps({**state, "threads": {}, "receipts": {}}))
            assert await import_resources(archive, client, destination="fixture") == state

    asyncio.run(exercise())


def test_setup_only_inventory_memory_and_routine_retry(tmp_path, monkeypatch, capsys):
    import continuity

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CONTINUITY_DEST", "test")
    monkeypatch.setenv(
        "CONTINUITY_DESTINATIONS",
        """
[test]
account = "dest@example.org"
bundle = "bundle"
memories = true
""",
    )
    prepare(source(tmp_path), tmp_path / "bundle")
    monkeypatch.chdir(tmp_path)
    routines = [
        dict(
            id=str(i),
            title="Test",
            prompt="Private text",
            schedule="RRULE:FREQ=DAILY",
            default_timezone="America/Los_Angeles",
            is_enabled=bool(i),
        )
        for i in range(2)
    ]
    Path("input.json").write_text(json.dumps({"automations": routines}))
    migrations = []
    batches = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def migrate(self, kind, details):
            migrations.append(kind)
            return [{"status": "ok"}]

        async def call(self, method, params):
            if method == "account/read":
                return {"account": {"type": "chatgpt", "email": "dest@example.org"}}
            if method == "plugin/installed":
                return {"marketplaces": []}
            if method == "app/installed":
                return {
                    "apps": [
                        dict(id=str(i), runtimeName=f"app {i}", enabled=i != 102, callable=i == 101)
                        for i in range(103)
                    ]
                }
            if method == "app/read":
                batches.append(len(params["appIds"]))
                return {"apps": []}
            pytest.fail(method)

    monkeypatch.setattr(continuity, "Desktop", Client)
    assert continuity.main(["inventory", "--routines", "input.json"]) == 0
    capsys.readouterr()
    for _ in range(2):
        assert continuity.main(["apply", "--setup-only"]) == 0
        output = capsys.readouterr().out
        assert "Private text" not in output
        report = json.loads(output)
        assert report["memorySummary"]["desktopAcknowledged"]
        assert report["memorySummary"]["entries"] == 1
        assert report["inventoryLoaded"]
        assert len(report["connectionsNeedingSetup"]) == 101
        assert report["connections"][-1] == {"id": "101", "name": "app 101", "status": "callable"}
        paused, active = report["routineHandoffs"]
        assert paused["action"] == "keep inactive" and active["action"] == "review"
        assert json.loads(Path(active["file"]).read_text().split("\n\n", 1)[1]) == routines[1]
    assert migrations == ["MEMORY"]
    assert batches == [100, 1, 100, 1]
    assert len(list(Path("bundle/desktop").glob("*/routines/*.txt"))) == 2


def test_chatgpt_reference_keeps_whole_graphs(tmp_path):
    from continuity_chatgpt import package

    root = source(tmp_path)
    data = json.loads((root / "conversations.json").read_text())
    data.append({**data[0], "id": "second"})
    (root / "conversations.json").write_text(json.dumps(data))
    bundle = tmp_path / "bundle"
    prepare(root, bundle)
    output = tmp_path / "upload"
    report = package(bundle, output, native=False, memories=False, max_bytes=1)
    assert len(report["above_target_size"]) == 2
    assert not (output / "memories.json").exists()
    assert [json.loads(p.read_text())[0] for p in sorted(output.glob("*.json"))] == data
    with pytest.raises(ValueError, match="new output"):
        package(bundle, output, native=False, memories=True, max_bytes=1024)
