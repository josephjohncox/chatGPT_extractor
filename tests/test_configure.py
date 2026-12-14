import stat
import tomllib

import pytest

import configure
from destination_config import Destination


def answers(monkeypatch, *values):
    values = iter(values)
    monkeypatch.setattr("builtins.input", lambda _: next(values))


def test_merge_idempotence_and_comments(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    path.write_text("""# Preserve me
[env]
CONTINUITY_DEST = "work"
CONTINUITY_DESTINATIONS = '''
[work]
bundle = "work archive" # existing
[personal]
account = "" # fill this
'''
""")
    answers(monkeypatch, "me@example.org")
    configure.configure(path, "apply", "personal")
    original = path.read_bytes()
    env = tomllib.loads(original.decode())["env"]
    assert env["CONTINUITY_DEST"] == "work"
    assert Destination.load("personal", env=env).account == "me@example.org"
    assert (
        "# existing" in env["CONTINUITY_DESTINATIONS"]
        and "# fill this" in env["CONTINUITY_DESTINATIONS"]
    )
    assert original.startswith(b"# Preserve me") and stat.S_IMODE(path.stat().st_mode) == 0o600
    configure.configure(path, "apply", "personal")
    assert path.read_bytes() == original


def test_secret_input_and_cancel(tmp_path, monkeypatch, capsys):
    path = tmp_path / "mise.local.toml"
    answers(monkeypatch, "split")
    reads = iter(["fixture-part", EOFError()])

    def secret(_):
        value = next(reads)
        if isinstance(value, EOFError):
            raise value
        return value

    monkeypatch.setattr(configure.getpass, "getpass", secret)
    with pytest.raises(EOFError):
        configure.configure(path, "export")
    assert not path.exists()
    answers(monkeypatch, "bearer")
    monkeypatch.setattr(configure.getpass, "getpass", lambda _: "fixture-value")
    configure.configure(path, "export")
    assert tomllib.loads(path.read_text())["env"]["CHATGPT_ACCESS_TOKEN"] == "fixture-value"
    assert "fixture-value" not in capsys.readouterr().out


def test_inherited_credentials_and_no_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    monkeypatch.setenv("OPENWEBUI_URL", "https://example.org")
    monkeypatch.setenv("OPENWEBUI_TOKEN", "inherited")
    configure.configure(path, "openwebui")
    assert not path.exists()

    def edit(_):
        path.write_text("# concurrent edit\n")
        return "new.zip"

    monkeypatch.setattr("builtins.input", edit)
    with pytest.raises(ValueError, match="changed"):
        configure.configure(path, "import")
    assert path.read_text() == "# concurrent edit\n"


def test_optional_settings_used_by_runtime(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    answers(
        monkeypatch,
        "user@example.org",
        "archive",
        "",
        "",
        "true",
        "true",
        "false",
        "false",
        "false",
    )
    configure.configure(path, "apply", "personal", optional=True)
    profile = Destination.load(env=tomllib.loads(path.read_text())["env"])
    assert profile.bundle.name == "archive" and profile.all_branches and profile.memories
    assert profile.codex_home is None and not profile.instructions


def test_similarly_named_destinations_have_independent_token_defaults(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    reads = []

    def read_secret(label):
        reads.append(label)
        return f"fixture-{len(reads)}"

    monkeypatch.setattr(configure.getpass, "getpass", read_secret)
    for name, url in (("lab-team", "https://one.example"), ("LAB_TEAM", "https://two.example")):
        answers(monkeypatch, url, "")
        configure.configure(path, "openwebui", name)
    env = tomllib.loads(path.read_text())["env"]
    first = Destination.load("lab-team", env=env)
    second = Destination.load("LAB_TEAM", env=env)
    assert len(reads) == 2
    assert (
        env[first.openwebui_token_env] == "fixture-1"
        and env[second.openwebui_token_env] == "fixture-2"
    )


def test_resolved_default_takes_precedence_over_disk(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    path.write_text("""[env]
CONTINUITY_DEST = "work"
CONTINUITY_DESTINATIONS = '''
[work]
account = "work@example.org"
[personal]
'''
""")
    monkeypatch.setenv("CONTINUITY_DEST", "personal")
    answers(monkeypatch, "personal@example.org")
    configure.configure(path, "apply")
    env = tomllib.loads(path.read_text())["env"]
    assert Destination.load("personal", env=env).account == "personal@example.org"
    assert env["CONTINUITY_DEST"] == "work"


def test_wizard_leaves_managed_default_untouched(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    original = '[env]\nCONTINUITY_DEST = "{{ env.OPTIONAL_PROFILE }}"\n'
    path.write_text(original)
    monkeypatch.setenv("CONTINUITY_DEST", "")
    answers(monkeypatch, "fixture@example.org")
    with pytest.raises(ValueError, match="managed or overridden"):
        configure.configure(path, "apply", "personal")
    assert path.read_text() == original


def test_interrupted_save_does_not_block_next_configure(tmp_path, monkeypatch):
    import subprocess
    import sys

    path = tmp_path / "mise.local.toml"
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import builtins, os, sys
from pathlib import Path
import configure
builtins.input = lambda _: "source.zip"
configure.write_text_file = lambda *_: os._exit(0)
configure.configure(Path(sys.argv[1]), "import")
""",
            str(path),
        ],
        check=True,
        timeout=10,
    )
    answers(monkeypatch, "another.zip")
    configure.configure(path, "import")
    assert tomllib.loads(path.read_text())["env"]["CHATGPT_IMPORT_ARCHIVE"] == "another.zip"


def test_native_wizard_sets_separate_profiles_and_reuses_settings(tmp_path, monkeypatch):
    path = tmp_path / "mise.local.toml"
    answers(monkeypatch, "src", "dest", "snap", "dest@example.org", "true")
    configure.configure(path, "native", "personal", optional=True)
    profile = Destination.load(env=tomllib.loads(path.read_text())["env"])
    assert profile.source_codex_home.name == "src"
    assert profile.codex_home.name == "dest"
    assert profile.native_snapshot.name == "snap"
    assert profile.account == "dest@example.org" and profile.memories
    configure.configure(path, "native", "personal", optional=True)
