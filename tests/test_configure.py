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
