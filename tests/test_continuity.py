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
    from argparse import Namespace

    from continuity_project import stage_sources

    options = Namespace(
        native=False, instructions=False, memories=False, part_mib=4, attachments=True, file=[]
    )
    staged = stage_sources(bundle, tmp_path / "review", options)
    picture = next(p for p in staged if p.suffix == ".png")
    assert picture.read_bytes() == PNG
    assert picture.name in staged[0].read_text()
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


def test_portable_assistant_layouts(tmp_path):
    from xml.etree import ElementTree

    from continuity_archive import project_thread

    cite = '<Cite ref="turn555312search0"/>'
    rich = r"""A paper. <Cite ref="turn555312search0"/> \(\tau\)
<svg viewBox="0 0 340 205" width="100%">
<path d="M30 15 V175 H325" stroke="currentColor" strokeOpacity=".5" fill="none"/>
{#each [[80,140],[140,111],[200,86],[260,56]] as p}
<circle cx={p[0]} cy={p[1]} r="4" fill="#0d9488"/>
{/each}
<text transform="rotate(-90 10 95)" fontSize="11">Time &amp; date</text>
</svg>
<caption>Moving optimum</caption>
<card gap={2}>
  **[Task](https://example.org/task)**
  <row><caption><icon name="calendar" inline={true}/> Friday</caption><spacer/><badge>P2</badge></row>
  <divider/>
  - Adapt `build-eval`
  - Test
</card>"""
    detail = json.loads(Path("examples/conversations.json").read_text())[0]
    question = detail["mapping"]["question"]["message"]
    question["content"]["parts"] = [cite]
    question["metadata"] = {
        "search_result_groups": [
            {
                "entries": [
                    {
                        "ref_id": "turn555312search0",
                        "url": "https://example.org/source",
                        "title": "Paper",
                    }
                ]
            }
        ]
    }
    answer = detail["mapping"]["answer"]["message"]
    answer["content"]["parts"] = [rich + "\n`" + cite + "`"]
    rows = project_thread(detail, "answer", tmp_path, [])
    assert cite in rows[0]["message"]["content"]
    rendered = rows[1]["message"]["content"][0]["text"]
    assert "[Paper](<https://example.org/source>)" in rendered
    assert rendered.count(cite) == 1
    assert r"\(\tau\)" in rendered
    assert "Moving optimum" in rendered and "Friday · **P2**" in rendered
    assert "- Adapt `build-eval`\n- Test" in rendered
    assert "<card" not in rendered and "<svg" not in rendered
    figure = next((tmp_path / "figures").glob("*.svg"))
    assert figure.name in rendered
    svg = ElementTree.parse(figure)
    assert len(svg.findall(".//{*}circle")) == 4
    assert svg.find(".//{*}path").get("stroke-opacity") == ".5"


@pytest.mark.skipif(not shutil.which("codex"), reason="requires installed desktop app-server")
def test_legacy_format_resume_and_copy(tmp_path, monkeypatch):
    import continuity_archive

    root = source(tmp_path)
    path = root / "conversations.json"
    data = json.loads(path.read_text())
    data[0]["title"] = "Title   "
    data[0]["mapping"]["answer"]["message"]["content"]["parts"] = ["<card>Task</card>"]
    path.write_text(json.dumps(data))
    profile = tmp_path / "home/.codex"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(profile.parent))
    monkeypatch.setenv("CODEX_HOME", str(profile))
    prepare(root, tmp_path / "bundle")
    archive = Archive(tmp_path / "bundle")

    async def run():
        async with Desktop(home=profile) as desktop:
            with monkeypatch.context() as m:
                m.setattr(continuity_archive, "render_message", lambda text, *_: text)
                original = await import_resources(archive, desktop, destination="demo")
            assert await import_resources(archive, desktop, destination="demo") == original
            copy = await import_resources(archive, desktop, destination="demo", formatted_copy=True)
            assert len(copy["threads"]) == 2
            assert len(set(copy["threads"].values())) == 2
            assert (
                await import_resources(archive, desktop, destination="demo", formatted_copy=True)
                == copy
            )
            repaired = await import_resources(
                archive, desktop, destination="demo", replace_formatted=True
            )
            assert len(repaired["threads"]) == 1
            sid, ident = next(iter(original["threads"].items()))
            assert repaired["archivedOriginals"][sid]["thread"] == ident
            old = await desktop.call("thread/read", {"threadId": ident, "includeTurns": False})
            assert Path(old["thread"]["path"]).parent.name == "archived_sessions"
            assert await import_resources(archive, desktop, destination="demo") == repaired
            assert (
                await import_resources(archive, desktop, destination="demo", replace_formatted=True)
                == repaired
            )

    asyncio.run(run())


def test_project_sources_and_dry_run(tmp_path, capsys):
    from continuity import main

    bundle = tmp_path / "bundle"
    prepare(source(tmp_path), bundle)
    args = ["project", str(bundle), "--dry-run"]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "continuity.md" in output and "conversations-0001.json" in output
    assert "memories.json" not in output
    note = tmp_path / "notes.txt"
    note.write_text("private note")
    assert main([*args, "--memories", "--file", str(note)]) == 0
    output = capsys.readouterr().out
    assert "memories.json" in output and "notes.txt" in output and "private note" not in output


def test_project_upload_checks_target_and_batches(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from continuity_project import upload

    page = Mock()
    target = page.url = "https://chatgpt.com/g/g-p-example-continuity/project"
    chooser = page.wait_for_event.return_value
    chooser.element.owner_frame.return_value = page.main_frame
    files = [tmp_path / f"part-{i}.json" for i in range(5)]
    seen = {files[0].name}
    batches = []

    def receive(paths):
        batches.append(paths)
        seen.update(Path(path).name for path in paths)

    chooser.set_files.side_effect = receive

    def find(name, exact):
        result = Mock()
        result.first.is_visible.return_value = name in seen
        return result

    page.get_by_text.side_effect = find
    monkeypatch.setattr("builtins.input", lambda _: "")
    upload(page, files, target, 3)
    assert [len(batch) for batch in batches] == [3, 1]
    upload(page, files, target, 3)
    assert len(batches) == 2
    page.url = "https://chatgpt.com/g/g-p-other/project"
    with pytest.raises(ValueError):
        upload(page, files, target, 3)
    page.url = "https://chatgpt.com.example.com/g/g-p-example-continuity/project"
    with pytest.raises(ValueError):
        upload(page, files, target, 3)


def test_desktop_prefix_only_ignores_missing_blank_messages(tmp_path):
    from unittest.mock import AsyncMock

    from continuity_desktop import verify_thread

    path = tmp_path / "session.jsonl"
    path.write_text(
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"text": "private question"}],
                },
            }
        )
        + "\n"
    )
    client = AsyncMock()
    client.call.return_value = {"thread": {"name": "Title", "path": str(path)}}
    rows = [
        {"type": "user", "message": {"content": "private question"}},
        {"type": "assistant", "message": {"content": [{"text": "  "}]}},
    ]
    assert asyncio.run(verify_thread(client, "abc", "Title ", rows)) == [
        ("user", "private question")
    ]
    rows[1]["message"]["content"][0]["text"] = "private answer"
    with pytest.raises(ValueError, match="message 2") as mismatch:
        asyncio.run(verify_thread(client, "abc", "Title", rows))
    assert "private" not in str(mismatch.value)
    with pytest.raises(ValueError, match="title differs"):
        asyncio.run(verify_thread(client, "abc", "Other", rows))


def test_project_handoff_uses_regular_browser(tmp_path, monkeypatch):
    import continuity_project
    from continuity import main

    bundle = tmp_path / "bundle"
    prepare(source(tmp_path), bundle)
    opened = []
    monkeypatch.setattr(continuity_project.webbrowser, "open", opened.append)
    monkeypatch.setattr(continuity_project.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(continuity_project, "import_module", lambda name: pytest.fail(name))
    url = "https://chatgpt.com/g/g-p-demo/project"
    args = ["project", str(bundle), "--project-url", url, "--batch-size", "1"]
    assert main(args) == 0
    assert opened == [url]
    (result,) = tmp_path.glob("bundle-project-*")
    assert len(list(result.glob("batch-*/*"))) == 2
    assert next(result.glob("batch-0001/*")).name.endswith("continuity.md")
    output = tmp_path / "upload"
    assert main([*args, "--output", str(output), "--no-open"]) == 0
    assert opened == [url]
    assert sorted(p.name for p in output.glob("*/*")) == sorted(p.name for p in result.glob("*/*"))
    assert main([*args, "--output", str(output)]) == 1


def test_replacement_keeps_continued_original(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    import continuity_desktop as desktop

    client = AsyncMock()
    path = tmp_path / "old.jsonl"
    path.touch()
    monkeypatch.setattr(desktop, "ledger_thread", lambda *_: "old")
    messages = [("user", "question")]
    receipt = {"title": "Title", "turns": 1, "digest": desktop.transcript_digest(messages)}
    state = {"threads": {"first": "old", "second": "new"}, "receipts": {"first": receipt}}
    monkeypatch.setattr(
        desktop,
        "read_thread",
        AsyncMock(return_value=({"name": "Title"}, messages + [("assistant", "new reply")])),
    )
    asyncio.run(
        desktop.archive_original(client, state, tmp_path / "journal.json", path, "first", "second")
    )
    assert "first" in state["keptOriginals"]
    assert state["threads"]["first"] == "old"
    client.call.assert_not_awaited()


def test_project_limit_counts_index_and_resumes(tmp_path, capsys):
    from continuity import main

    bundle = tmp_path / "bundle"
    prepare(source(tmp_path), bundle)
    args = ["project", str(bundle), "--memories", "--no-open"]
    for i in range(25):
        extra = tmp_path / f"note-{i}.txt"
        extra.write_text(str(i))
        args.extend(["--file", str(extra)])
    output = tmp_path / "upload"
    assert main([*args, "--output", str(output)]) == 0
    first, second = sorted(output.glob("project-*"))
    assert len(list(first.glob("batch-*/*"))) == 25
    assert len(list(second.glob("batch-*/*"))) == 4
    assert len(list(output.rglob("*-note-*.txt"))) == 25
    assert len(list(output.rglob("*-continuity.md"))) == 2
    rest = tmp_path / "rest"
    assert main([*args, "--skip-files", "25", "--output", str(rest)]) == 0
    assert sorted(p.name for p in rest.glob("batch-*/*")) == sorted(
        p.name for p in second.glob("batch-*/*")
    )
    assert main([*args, "--dry-run", "--max-files", "40"]) == 0
    assert "Project 1 of 1: 28 files" in capsys.readouterr().out
    assert main([*args, "--dry-run", "--existing-files", "5"]) == 0
    assert "Project 1 of 2: 20 files" in capsys.readouterr().out


def test_project_packing_preserves_whole_records(tmp_path):
    from continuity import main

    root = source(tmp_path)
    path = root / "conversations.json"
    first = json.loads(path.read_text())[0]
    first["metadata"] = "a" * 2200000
    records = [first, {**first, "id": "second"}]
    path.write_text(json.dumps(records))
    bundle = tmp_path / "bundle"
    prepare(root, bundle)
    output = tmp_path / "output"
    assert (
        main(["project", str(bundle), "--max-files", "2", "--no-open", "--output", str(output)])
        == 0
    )
    (part,) = output.rglob("*-conversations-*.json")
    assert json.loads(part.read_text()) == records


FINANCING_CARD = """Before the card.
<card gap={2}>
<caption>Example budget</caption>
<title size="2xl" tabularNums={true}>$10,000</title>
<row gap={1}>
<box height={30} width="40%" background="#64748b" radius="sm"/>
<box height={30} width="20%" background="#94a3b8" radius="sm"/>
<box height={30} width="30%" background="#0d9488" radius="sm"/>
<box height={30} width="10%" background="#cbd5e1" radius="sm"/>
</row>
{#each [{label:"Setup",value:"$4,000",color:"#64748b"},{label:"Rent",value:"$2,000",color:"#94a3b8"},{label:"Staff and supplies",value:"$3,000",color:"#0d9488"},{label:"Reserve",value:"$1,000",color:"#cbd5e1"}] as i}
<row><box size="12px" background={i.color} radius="sm"/>
<text size="sm">{i.label}</text> <spacer/> **{i.value}**</row>
{/each}
<caption>Includes reserves.</caption>
</card>
Following paragraph."""


def test_literal_card_loop_preserves_values_and_prose(tmp_path):
    from continuity_render import render_message

    result = render_message(FINANCING_CARD, {}, tmp_path)
    assert "**$10,000**" in result
    assert "Setup · **$4,000**" in result
    assert "Rent · **$2,000**" in result
    assert "Staff and supplies · **$3,000**" in result
    assert "Reserve · **$1,000**" in result
    assert "Includes reserves." in result
    assert result.endswith("Following paragraph.")
    assert "<card" not in result and "{#each" not in result
    code = "```text\n" + FINANCING_CARD + "\n```"
    assert render_message(code, {}, tmp_path) == code
    bad = FINANCING_CARD.replace("{i.label}", "{i.label.toUpperCase()}")
    assert "Unsupported layout" in render_message(bad, {}, tmp_path)


@pytest.mark.skipif(not shutil.which("codex"), reason="requires desktop runtime")
def test_repair_previously_formatted_card(tmp_path, monkeypatch):
    import continuity_archive
    from continuity_desktop import read_thread

    path = source(tmp_path) / "conversations.json"
    data = json.loads(path.read_text())
    data[0]["mapping"]["answer"]["message"]["content"]["parts"] = [FINANCING_CARD]
    path.write_text(json.dumps(data))
    profile = tmp_path / "home/.codex"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(profile.parent))
    monkeypatch.setenv("CODEX_HOME", str(profile))
    prepare(path.parent, tmp_path / "bundle")
    archive = Archive(tmp_path / "bundle")

    async def run():
        async with Desktop(home=profile) as desktop:

            async def repair():
                return await import_resources(
                    archive, desktop, destination="demo", replace_formatted=True
                )

            with monkeypatch.context() as m:
                m.setattr(continuity_archive, "render_message", lambda text, *_: text)
                await import_resources(archive, desktop, destination="demo")
                m.setattr(
                    continuity_archive,
                    "render_message",
                    lambda text, *_: "Unsupported layout (original source):\n" + text,
                )
                before = await repair()
            assert len(before["archivedOriginals"]) == 1
            assert await import_resources(archive, desktop, destination="demo") == before
            after = await repair()
            assert len(after["archivedOriginals"]) == 2
            (ident,) = after["threads"].values()
            _, turns = await read_thread(desktop, ident)
            assert "Reserve · **$1,000**" in turns[-1][1]
            assert await repair() == after
            assert await import_resources(archive, desktop, destination="demo") == after

    asyncio.run(run())
