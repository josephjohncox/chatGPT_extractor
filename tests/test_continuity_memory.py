import base64
import io
import json
import plistlib
import sys
import zipfile
from unittest.mock import Mock

import pytest
from test_continuity import source

import continuity
import continuity_memory as memory
import continuity_tunnel as tunnel
from continuity_archive import Archive, prepare
from destination_config import Destination


def test_memory_cache_provenance_and_conflicts(tmp_path, monkeypatch, capsys):
    export = source(tmp_path)
    path = export / "conversations.json"
    chat = json.loads(path.read_text())[0]
    chat["mapping"]["question"]["message"]["content"]["parts"] = ["I like green. I now prefer red."]
    path.write_text(json.dumps([chat]))
    root = tmp_path / "bundle"
    prepare(export, root)
    monkeypatch.setenv("OPENWEBUI_URL", "http://localhost:3000")
    monkeypatch.setenv("OPENWEBUI_TOKEN", "example")
    monkeypatch.setenv("CONTINUITY_MEMORY_MODEL", "model")

    def response(quote):
        facts = [
            dict(row=0, kind="preference", key="color", statement=text, quote=text)
            for text in ["I like green", quote]
        ]
        return {"choices": [{"message": {"content": json.dumps({"facts": facts})}}]}

    remote = Mock(side_effect=[response("fabrication"), response("I now prefer red")])
    monkeypatch.setattr(memory, "request", remote)
    args = ["pack", str(root)]
    assert continuity.main(args) == 1
    assert not list(tmp_path.glob("*index.sqlite"))
    assert continuity.main(args) == 0
    assert continuity.main(args) == 0
    assert remote.call_count == 2
    assert json.loads(remote.call_args.kwargs["json"]["messages"][1]["content"]) == [
        "I like green. I now prefer red."
    ]
    data = json.loads(next((tmp_path / "bundle-pack").rglob("context.json")).read_text())
    candidates = data["profiles"]["profile"]["learned"]
    assert len(candidates) == 2 and all(row["conflict"] for row in candidates)
    assert candidates[0]["sources"][0]["node"] == "question"
    capsys.readouterr()
    assert continuity.main(args + ["--recall", "color"]) == 0
    hits = json.loads(capsys.readouterr().out)["results"]
    assert len(hits) == 2
    with memory.MemoryIndex(Archive(root), Destination(bundle=root)) as index:
        assert index.context(hits[0]["id"])["passages"][0]["metadata"]["node"] == "question"
    assert continuity.main(args + ["--offline"]) == 0
    assert remote.call_count == 2


def test_offline_mcp_and_tunnel(tmp_path, monkeypatch, capsys):
    export = source(tmp_path)
    folder = export / "files"
    folder.mkdir()
    with zipfile.ZipFile(folder / "note.docx", "w") as doc:
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="urn:word"><w:t>Cardinality</w:t></w:document>',
        )
    root = tmp_path / "bundle"
    prepare(export, root)
    assert continuity.main(["pack", str(root), "--offline"]) == 0
    dest = Destination(bundle=root)
    with memory.MemoryIndex(Archive(root), dest) as index:
        result = index.search("Cardinality")["results"][0]
        detail = index.fetch(result["id"])
        assert detail["title"] == "note.docx"
        assert detail["text"] == "Cardinality"
        asset = index.artifact(detail["metadata"]["artifact_id"], 0)
        assert base64.b64decode(asset["base64"]) == (folder / "note.docx").read_bytes()
        assert not index.search("historical")["results"]
        assert index.search("alternate")["results"][0]["metadata"]["active"] is False
        with pytest.raises(ValueError):
            index.artifact("../../other", 0)
    capsys.readouterr()
    calls = [
        {"method": "tools/list"},
        {"method": "tools/call", "params": {"name": "search", "arguments": {"query": "Fixture"}}},
    ]
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            "".join(json.dumps(dict(c, id=i, jsonrpc="2.0")) + "\n" for i, c in enumerate(calls))
        ),
    )
    assert continuity.main(["memory", str(root)]) == 0
    tools, answer = [json.loads(line)["result"] for line in capsys.readouterr().out.splitlines()]
    assert all(t["annotations"]["readOnlyHint"] for t in tools["tools"])
    assert (
        json.loads(answer["content"][0]["text"])["results"][0]["title"] == "Exported saved memory"
    )
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: "/opt/bin/" + name)
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", "private-example")
    monkeypatch.setenv("CONTINUITY_TUNNEL_ID", "tunnel_test")
    monkeypatch.setenv("OPENWEBUI_TOKEN", "other-private")
    execute = Mock()
    monkeypatch.setattr(tunnel.os, "execve", execute)
    tunnel.manage("init", dest)
    _, cmd, env = execute.call_args.args
    assert "continuity:memory" in cmd[-1] and str(root) in cmd[-1]
    assert "private-example" not in str(cmd) and "OPENWEBUI_TOKEN" not in env
    plist = plistlib.dumps(
        tunnel.agent("test", "/opt/bin/mise", "/opt/bin/tunnel-client", "personal")
    )
    assert b"private-example" not in plist
    assert plistlib.loads(plist)["KeepAlive"]

    monkeypatch.setattr(tunnel.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    runner = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr(tunnel.subprocess, "run", runner)
    tunnel.manage("install", dest)
    assert runner.call_args.args[0][:2] == ["launchctl", "bootstrap"]
    installed = next((tmp_path / "Library/LaunchAgents").glob("*.plist"))
    assert "private-example" not in installed.read_text()
    runner.return_value.returncode = 0
    tunnel.manage("uninstall", dest)
    assert runner.call_args.args[0][:2] == ["launchctl", "bootout"]
    assert not installed.exists()


def test_hybrid_retrieval_and_atomic_rebuild(tmp_path, monkeypatch):
    import requests

    from destination_config import DEFAULT_EMBEDDING

    export = source(tmp_path)
    chat = json.loads((export / "conversations.json").read_text())[0]
    chat["project_id"] = "g-p-abc"
    chat["mapping"]["question"]["message"]["content"]["parts"] = ["Reduce factory queue delays"]
    (export / "conversations.json").write_text(json.dumps([chat]))
    root = tmp_path / "bundle"
    prepare(export, root)
    archive = Archive(root)
    dest = Destination(bundle=root)
    digest = "v1"
    calls = []

    def fake(self, method, url, **kwargs):
        assert url.startswith("http://127.0.0.1:11434/")
        assert not kwargs["allow_redirects"] and not self.trust_env
        if not digest:
            raise requests.ConnectionError()
        reply = Mock(status_code=200)
        if method == "GET":
            reply.json.return_value = {"models": [{"name": DEFAULT_EMBEDDING, "digest": digest}]}
            return reply
        batch = kwargs["json"]["input"]
        assert not kwargs["json"]["truncate"]
        calls.append(batch)
        vectors = []
        for item in batch:
            if "Reduce factory" in item or "production bottleneck" in item:
                vectors.append([4, -1, 0])
            else:
                vectors.append([-1, 2, 0])
        reply.json.return_value = {"embeddings": vectors if digest != "bad" else []}
        return reply

    monkeypatch.setattr("requests.Session.request", fake)
    args = ["pack", str(root), "--semantic"]
    assert continuity.main(args) == 0
    assert len(calls) == 1 and len(calls[0]) == 4
    assert continuity.main(args) == 0
    assert len(calls) == 1
    query = "production bottleneck"
    with memory.MemoryIndex(archive, dest) as index:
        results = index.search(query)
        assert results["retrieval"] == "hybrid"
        first = results["results"][0]
        assert first["metadata"]["matched_by"] == ["semantic"]
        assert first["text"] == "Reduce factory queue delays"
        assert [r["metadata"]["role"] for r in index.context(first["id"])["passages"]] == [
            "user",
            "assistant",
        ]
        assert index.search(query, "g-p-abc")["results"][0] == first
        assert index.search(query, "unfiled")["results"] == []
        with pytest.raises(ValueError):
            index.search(query, "")
        assert index.search("factory production bottleneck")["results"][0]["metadata"][
            "matched_by"
        ] == ["keyword", "semantic"]
        digest = "bad"
        assert continuity.main(args) == 1
        assert "warning" in index.search(query)
        digest = "v1"
        assert index.search(query) == results
        digest = ""
        fallback = index.search("factory")
        assert fallback["retrieval"] == "keyword" and "warning" in fallback
        assert fallback["results"][0]["id"] == first["id"]
    assert continuity.main(["pack", str(root), "--offline"]) == 0
    with memory.MemoryIndex(archive, dest) as index:
        assert index.search(query)["results"] == []


def test_tunnel_files_and_setup_pages(tmp_path, capsys):
    export = source(tmp_path)
    files = export / "files"
    files.mkdir()
    data = "Queue planning Δ\n" * 5000
    (files / "Throughput.txt").write_text(data)
    (files / "Partial.txt").write_text("Throughput.txt")
    for i in range(21):
        (files / f"doc{i}.bin").write_bytes(b"test")
    chat = json.loads((export / "conversations.json").read_text())[0]
    chat["mapping"]["question"]["message"]["content"]["parts"] = [
        "My objective is to reduce queue time."
    ]
    (export / "conversations.json").write_text(json.dumps([chat]))
    settings = export / "settings"
    settings.mkdir()
    (settings / "custom_instructions.json").write_text(
        json.dumps({"about_model_message": "Use tables"})
    )
    (settings / "continuity-setup.json").write_text(
        json.dumps(
            {
                "routines": [
                    dict(
                        id="task",
                        title="Review",
                        prompt="Read notes",
                        schedule="FREQ=WEEKLY",
                        is_enabled=False,
                        token="secret",
                    )
                ],
                "connections": [dict(id="app", name="Example", token="secret")],
                "plugins": [],
            }
        )
    )
    (export / "memories/memories.json").write_text(json.dumps([f"Saved {i}" for i in range(12)]))
    root = tmp_path / "bundle"
    prepare(export, root)
    args = ["pack", str(root)]
    assert continuity.main(args + ["--offline"]) == 0
    capsys.readouterr()
    assert continuity.main(args + ["--status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["files"] == 23 and status["files_with_text"] == 2
    assert status["setup"] == dict(
        memories=12, objectives=1, routines=1, instructions=1, connections=1
    )
    with memory.MemoryIndex(Archive(root), Destination(bundle=root)) as index:
        assert index.files("", 0)["next_offset"] == 20
        assert len(index.files("", 20)["files"]) == 3
        record = index.files("throughput", 0)["files"][0]
        key = record["artifact_id"]
        assert index.search("Throughput.txt")["results"][0]["metadata"]["artifact_id"] == key

        def pages(tool):
            offset = 0
            while offset is not None:
                page = tool(key, offset)
                yield page
                offset = page["next_offset"]

        assert "".join(page["text"] for page in pages(index.file_text)) == data
        assert (
            b"".join(base64.b64decode(page["base64"]) for page in pages(index.artifact))
            == data.encode()
        )
        assert index.setup("memories", 0)["next_offset"] == 10
        assert len(index.setup("memories", 10)["items"]) == 2
        assert not index.setup("routines", 0)["items"][0]["active"]
        assert "secret" not in json.dumps(index.setup("connections", 0))
        assert "Use tables" in index.setup("instructions", 0)["items"][0]["text"]
        assert index.setup("objectives", 0)["items"][0]["node"] == "question"
        with pytest.raises(ValueError):
            index.file_text("../private", 0)
    assert continuity.main(args + ["--evaluate", "--limit", "2"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["metrics"]["configured"]["hit_at_5"] == 1


def test_chat_recency_and_local_upgrade(tmp_path, capsys):
    export = source(tmp_path)
    path = export / "conversations.json"
    chats = []
    for cid, updated, created, turn in [
        ("z", "2025-01-01T01:00:00+01:00", 0, 1),
        ("a", None, 0, 1735689600),
        ("old", None, 0, None),
        ("unknown", None, None, None),
    ]:
        chat = json.loads(path.read_text())[0]
        chat.update(id=cid, update_time=updated, create_time=created)
        if cid == "z":
            chat["project_id"] = "g-p-abc"
        nodes = chat["mapping"]
        nodes["question"]["message"]["create_time"] = None
        nodes["answer"]["message"]["create_time"] = turn
        nodes["other"]["message"]["create_time"] = 1900000000
        chats.append(chat)
    path.write_text(json.dumps(chats))
    root = tmp_path / "bundle"
    prepare(export, root)
    args = ["pack", str(root)]
    assert continuity.main(args + ["--offline"]) == 0
    capsys.readouterr()
    archive = Archive(root)
    dest = Destination(bundle=root)
    with memory.MemoryIndex(archive, dest) as index:
        recent = index.tools()["recent_chats"][2]
        rows = recent("", "", 0)["results"]
        assert [row["conversation_id"] for row in rows] == ["a", "z", "old", "unknown"]
        assert [row["date_source"] for row in rows] == [
            "message.create_time",
            "update_time",
            "create_time",
            None,
        ]
        assert rows[2]["last_activity"] == "1970-01-01T00:00:00+00:00"
        assert rows[3]["last_activity"] is None
        assert not recent("alternate", "", 0)["results"]
        (hit,) = recent("offline example", "g-p-abc", 0)["results"]
        assert index.fetch(hit["id"])["metadata"]["conversation"] == "z"
        with pytest.raises(ValueError):
            recent("", "", -1)
    with memory.closing(memory.sqlite3.connect(memory.store_path(archive, dest, "index"))) as db:
        db.execute("DROP TABLE chat_recency")
    assert continuity.main(args + ["--recent", "example", "--offset", "1", "--limit", "1"]) == 0
    page = json.loads(capsys.readouterr().out)
    assert page["next_offset"] == 2
    assert page["results"] == [hit]
