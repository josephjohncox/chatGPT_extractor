import io
import json
from pathlib import Path

import continuity
from continuity_archive import prepare
from continuity_process import desktop_environment


def test_mcp_reports_errors_without_closing_the_session(monkeypatch, capsys):
    class MissingArtifact:
        plan = {"conversations": [], "assets": []}
        context = {}
        search = get = lambda self, *args: None

        def artifact(self, artifact_id, offset):
            raise FileNotFoundError("private-path")

    messages = [
        "[",
        "[]",
        json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "missing"}}
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_artifact", "arguments": {"artifact_id": "id", "offset": 0}},
            }
        ),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(messages)))
    continuity.serve(MissingArtifact())
    output = capsys.readouterr().out
    responses = [json.loads(line) for line in output.splitlines()]
    assert [r["error"]["code"] for r in responses[:3]] == [-32700, -32600, -32602]
    assert responses[3]["result"]["isError"] and responses[4]["result"] == {}
    assert "private-path" not in output


def test_explicit_registered_bundle_survives_changed_default(tmp_path, monkeypatch, capsys):
    bundle = tmp_path / "bundle"
    prepare(Path("examples/conversations.json"), bundle)
    monkeypatch.setenv("CONTINUITY_DEST", "profile-since-removed")
    monkeypatch.setattr("sys.stdin", io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}'))
    assert continuity.main(["serve-mcp", str(bundle)]) == 0
    assert json.loads(capsys.readouterr().out)["result"] == {}


def test_desktop_subprocess_environment_retains_destination_but_omits_source_secrets(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(
        "CONTINUITY_DESTINATIONS",
        '[one]\nopenwebui_token_env="FIRST_SECRET"\n[two]\nopenwebui_token_env="SECOND_SECRET"',
    )
    private = [
        "CHATGPT_ACCESS_TOKEN",
        "CHATGPT_SESSION_TOKEN_0",
        "OPENWEBUI_TOKEN",
        "FIRST_SECRET",
        "SECOND_SECRET",
        "__MISE_DIFF",
    ]
    for name in private:
        monkeypatch.setenv(name, "fixture")
    monkeypatch.setenv("CODEX_HOME", "original")
    monkeypatch.setenv("OPENAI_API_KEY", "destination provider example")
    env = desktop_environment(tmp_path)
    assert (
        env["CODEX_HOME"] == str(tmp_path)
        and env["OPENAI_API_KEY"] == "destination provider example"
    )
    assert not set(env).intersection(private + ["CONTINUITY_DESTINATIONS"])


def test_registration_migrates_old_launcher_and_preserves_disabled_state(tmp_path, monkeypatch):
    import hashlib
    from unittest.mock import Mock

    import pytest

    name = "continuity-" + hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]
    args = [
        "-C",
        str(Path(continuity.__file__).parent),
        "run",
        "--quiet",
        "continuity:serve-mcp",
        "--",
        str(tmp_path),
    ]
    entry = {"name": name, "enabled": True, "transport": {"command": "/bin/mise", "args": args}}
    monkeypatch.setattr(continuity.shutil, "which", lambda *args: "/bin/mise")
    monkeypatch.setattr(
        continuity.subprocess, "check_output", lambda *args, **kwargs: json.dumps([entry]).encode()
    )
    add = Mock()
    monkeypatch.setattr(continuity.subprocess, "run", add)
    continuity.register_mcp(tmp_path)
    assert "--no-env" in add.call_args.args[0]
    entry["enabled"] = False
    with pytest.raises(ValueError, match="disabled"):
        continuity.register_mcp(tmp_path)
    assert add.call_count == 1
