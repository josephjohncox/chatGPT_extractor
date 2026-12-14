import asyncio
import json
import shutil
from pathlib import Path

import pytest
from test_continuity_native import profiles

from continuity import main
from continuity_archive import prepare
from continuity_bridge import probe
from continuity_desktop import Desktop

pytestmark = pytest.mark.skipif(not shutil.which("codex"), reason="requires desktop runtime")


def test_bridge_discovery_and_independent_export(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    assert main(["bridge"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["detected_by_cli"] == 1
    stage = Path(report["stage"])
    (path,) = stage.glob("*.jsonl")
    payload = path.read_text()
    assert not list((tmp_path / ".codex").rglob("rollout-*.jsonl"))
    assert main(["bridge"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert path.read_text() == payload

    async def consume():
        async with Desktop() as client:
            detected = await client.call("externalAgentConfig/detect", {"includeHome": True})
            session = next(
                session
                for item in detected["items"]
                if item["itemType"] == "SESSIONS"
                for session in item["details"]["sessions"]
                if session["path"] == str(path)
            )
            assert session["title"] == report["titles"][0]
            await client.migrate("SESSIONS", {"sessions": [session]})

    asyncio.run(consume())
    assert main(["bridge"]) == 0
    repeated = json.loads(capsys.readouterr().out)
    assert repeated["already_imported_locally"] == 1
    assert repeated["scope"] == "local_codex_discovery"
    assert repeated["web_history"] == "unverified"
    assert repeated["detected_by_cli"] == 0
    token = report["titles"][0].split()[-1]
    exported = probe(token)
    exported["id"] = "remote-id"
    source = tmp_path / "conversations.json"
    cmd = ["bridge", "--verify-export", str(source)]
    source.write_text(json.dumps([exported]))
    assert main(cmd) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0]["destination_ids"] == ["remote-id"]
    exported["mapping"]["answer"]["message"]["content"]["parts"] = ["wrong response"]
    source.write_text(json.dumps([exported]))
    assert main(cmd) == 1
    assert main(["bridge", "--clean"]) == 0
    assert not path.exists()


def test_selected_bridge_preserves_edited_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    bundle = tmp_path / "bundle"
    prepare(Path("examples/conversations.json"), bundle)
    args = ["bridge", str(bundle), "--conversation", "demo-conversation"]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["titles"] == ["Synthetic offline example"]
    (path,) = Path(report["stage"]).glob("*.jsonl")
    assert "1970-01-01" in path.read_text()
    path.write_text("changed")
    assert main(args) == 1
    assert main(["bridge", "--clean"]) == 1
    assert path.read_text() == "changed"


def test_native_bridge(tmp_path, monkeypatch, capsys):
    profiles(tmp_path, monkeypatch)
    capsys.readouterr()
    assert main(["bridge", "--native", "--limit", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    (path,) = Path(report["stage"]).glob("*.jsonl")
    assert "local assistant" in path.read_text()
    assert "Local memory" not in path.read_text()
    assert main(["bridge", "--native", "--limit", "1", "--offset", "1"]) == 1
