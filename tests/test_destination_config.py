import json
from pathlib import Path

import pytest

import continuity
from chatgpt_exporter import main as export
from destination_config import Destination
from openwebui_import import main as openwebui


def test_shared_snapshot_without_positional_paths(tmp_path, monkeypatch, capsys):
    source = Path("examples/conversations.json").resolve()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CHATGPT_IMPORT_ARCHIVE", str(source))
    monkeypatch.setenv("CHATGPT_OUTPUT_DIR", "snapshot")
    assert export(["import", "--no-progress"]) == 0
    monkeypatch.setenv("CONTINUITY_DEST", "local")
    monkeypatch.setenv(
        "CONTINUITY_DESTINATIONS", '[local]\nbundle="bundle one"\n[another]\nbundle="bundle two"'
    )
    assert continuity.main(["prepare"]) == 0
    assert continuity.main(["verify"]) == 0
    assert continuity.main(["get", "demo-conversation"]) == 0
    assert continuity.main(["search", "offline"]) == 0
    assert continuity.main(["prepare", "--dest", "another"]) == 0
    assert (tmp_path / "bundle two" / "archive.sqlite").exists()
    assert Destination.load().openwebui_source == Path("snapshot")
    capsys.readouterr()
    assert continuity.main(["config"]) == 0
    assert json.loads(capsys.readouterr().out)["destination"] == "local"


def test_apply_precedence(monkeypatch):
    monkeypatch.setenv(
        "CONTINUITY_DESTINATIONS",
        """[personal]
account="me@example.org"
codex_home="destination-profile"
source_codex_home="source-profile"
inventory="setup.json"
memories=true
instructions=true
""",
    )
    captured = []

    async def capture(args):
        captured.append(args)
        return {}

    monkeypatch.setattr(continuity, "desktop_command", capture)
    assert (
        continuity.main(
            [
                "apply",
                "--dest",
                "personal",
                "--no-memories",
                "--no-setup",
                "--account",
                "explicit@example.org",
            ]
        )
        == 0
    )
    args = captured.pop()
    assert (args.account, args.memories, args.instructions, args.setup, args.codex_home) == (
        "explicit@example.org",
        False,
        True,
        None,
        Path("destination-profile"),
    )
    assert continuity.main(["inventory", "--dest", "personal"]) == 0
    assert (captured[0].output, captured[0].codex_home) == (
        Path("setup.json"),
        Path("source-profile"),
    )


def test_named_endpoint_credentials_isolated(tmp_path, monkeypatch, capsys):
    detail = json.loads(Path("examples/conversations.json").read_text())
    detail[0]["create_time"] = detail[0]["update_time"] = 1700000000
    path = tmp_path / "chats.json"
    path.write_text(json.dumps(detail))
    monkeypatch.setenv("CHATGPT_OUTPUT_DIR", str(path))
    monkeypatch.setenv("OPENWEBUI_TOKEN", "unrelated-credential")
    monkeypatch.setenv(
        "CONTINUITY_DESTINATIONS",
        '[lab]\nopenwebui_url="https://lab.example"\nopenwebui_token_env="LAB_TOKEN"',
    )
    assert openwebui(["--dest", "lab"]) == 0
    assert openwebui(["--dest", "lab", "--upload"]) == 1
    assert "LAB_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("LAB_TOKEN", "private-lab-token")
    assert openwebui(["--dest", "lab", "--url", "https://other.example", "--upload"]) == 1
    assert "private-lab-token" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "profiles", ['[lab]\nbundel="typo"', '[lab]\nmemories="false"', "[another]"]
)
def test_reject_bad_or_unknown_named_profile(monkeypatch, profiles):
    monkeypatch.setenv("CONTINUITY_DESTINATIONS", profiles)
    with pytest.raises(ValueError):
        Destination.load("lab")


def test_legacy_endpoint_does_not_send_token_to_override(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENWEBUI_URL", "https://original.example")
    monkeypatch.setenv("OPENWEBUI_TOKEN", "fixture")
    assert openwebui([str(tmp_path), "--url", "https://different.example", "--upload"]) == 1
    assert "matching --url" in capsys.readouterr().err


def test_prepare_reports_paths_and_protects_existing_bundles(tmp_path, monkeypatch, capsys):
    source = tmp_path / "export"
    source.mkdir()
    (source / "conversations.json").write_bytes(Path("examples/conversations.json").read_bytes())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONTINUITY_DEST", "local")
    monkeypatch.setenv("CONTINUITY_DESTINATIONS", '[local]\nbundle="export/nested"')
    assert continuity.main(["prepare", "export"]) == 1
    error = capsys.readouterr().err
    assert str(source / "nested") in error and "outside" in error
    assert not (source / "nested").exists()

    target = tmp_path / "bundle one"
    target.mkdir()
    marker = target / "keep"
    marker.write_text("mine")
    args = ["prepare", "export", str(target)]
    assert continuity.main(args) == 1
    assert "contains files" in capsys.readouterr().err
    assert marker.read_text() == "mine"
    marker.unlink()
    assert continuity.main(args) == 0
    assert json.loads(capsys.readouterr().out)["bundle"] == str(target)
    assert continuity.main(args) == 1
    assert "continuity:verify" in capsys.readouterr().err
    assert continuity.main(["verify", str(target)]) == 0
