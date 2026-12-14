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
    assert len(json.loads(capsys.readouterr().out)["results"]) == 2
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
