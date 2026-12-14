"""Fill missing settings for one workflow in the repository's private mise config."""

import argparse
import getpass
import os
import re
import sys
import warnings
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import tomlkit
from tomlkit.exceptions import TOMLKitError

from destination_config import DEFAULT_EMBEDDING, Destination
from export_config import Config, ConfigError
from export_io import write_text_file

WORKFLOWS = (
    "native",
    "export",
    "import",
    "prepare",
    "inventory",
    "apply",
    "project",
    "verify-destination",
    "openwebui",
    "pack",
    "semantic",
    "tunnel",
)
OPTIONS = {
    "native": ("memories",),
    "project": ("bundle",),
    "pack": ("bundle",),
    "semantic": ("bundle",),
    "prepare": ("source", "bundle"),
    "inventory": ("source_codex_home", "inventory", "routines"),
    "apply": (
        "bundle",
        "codex_home",
        "inventory",
        "all_branches",
        "memories",
        "instructions",
        "register_mcp",
        "open_connections",
    ),
    "verify-destination": ("bundle", "codex_home"),
    "openwebui": ("openwebui_source", "openwebui_state", "openwebui_all"),
}


def prompt(label, *, default="", secret=False, choices=(), optional=False):
    hint = f" ({'/'.join(choices)})" if choices else ""
    if default and not secret:
        hint += f" [{default}]"
    elif optional:
        hint += " [Enter to skip]"
    while True:
        if secret:
            # Never accept getpass's fallback to an echoing input stream.
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                value = getpass.getpass(label + hint + ": ")
        else:
            value = input(label + hint + ": ")
        value = value.strip() or default
        if (value or optional) and (not choices or value in choices):
            if "{{" not in value and "{%" not in value and not any(ord(c) < 32 for c in value):
                return value
        print("Enter a valid value.", file=sys.stderr)


def validate_url(url):
    message = (
        "Use the Open WebUI base URL including https:// or a loopback URL "
        "such as http://localhost:3000, without credentials, query or fragment"
    )
    url = url.strip()
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ConfigError(message) from None
    if (
        not parsed.hostname
        or parsed.username is not None
        or port == 0
        or any(c.isspace() or ord(c) < 32 or c in "?#\\" for c in url)
        or not (
            parsed.scheme == "https"
            or parsed.scheme == "http"
            and parsed.hostname in ("localhost", "127.0.0.1", "::1")
        )
    ):
        raise ConfigError(message)
    return url.rstrip("/")


def default_token_key(name, profiles):
    base = f"OPENWEBUI_{name.upper().replace('-', '_')}_TOKEN"
    used = {
        p.get("openwebui_token_env")
        for p in profiles.values()
        if isinstance(p, Mapping) and isinstance(p.get("openwebui_token_env"), str)
    }
    key = base
    suffix = 2
    while key in used:
        key = f"{base}_{suffix}"
        suffix += 1
    return key


@contextmanager
def config_write_lock(path):
    # Lock only the final compare-and-replace. An interrupted process must release
    # ownership even when its Python finally blocks never run.
    if os.name == "nt":
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_TEMPORARY")
        fd = os.open(path.with_suffix(".toml.configure-lock"), flags, 0o600)
    else:
        import fcntl

        fd = os.open(path.parent, os.O_RDONLY)
    try:
        if os.name != "nt":
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def configure(path, workflow=None, dest=None, optional=False):
    if path.is_symlink():
        raise ConfigError("Choose the checkout's regular mise.local.toml file")
    original = path.read_bytes() if path.exists() else None
    doc = tomlkit.parse(original.decode("utf-8") if original is not None else "")
    if "env" not in doc:
        doc.add("env", tomlkit.table())
    env = doc["env"]
    effective = dict(os.environ)
    for key, value in env.items():
        # mise has already evaluated templates and resolved secret providers.
        if isinstance(value, str) and "{{" not in value and "{%" not in value:
            effective.setdefault(key, value)
    changed = []

    def ensure_editable(key):
        if key in env and (
            not isinstance(env[key], str)
            or "{{" in env[key]
            or "{%" in env[key]
            or env[key] != effective.get(key, "")
        ):
            raise ConfigError(
                f"Resolve the managed or overridden mise setting {key} before continuing"
            )

    def fill_env(key, label, **kwargs):
        if not effective.get(key):
            ensure_editable(key)
            answer = prompt(label, **kwargs)
            env[key] = effective[key] = answer
            changed.append(key)
        return effective[key]

    workflow = workflow or prompt("Workflow", choices=WORKFLOWS)
    if workflow == "tunnel":
        fill_env("CONTINUITY_TUNNEL_ID", "Secure MCP Tunnel ID")
        fill_env("CONTROL_PLANE_API_KEY", "Tunnel runtime API key", secret=True)
    elif workflow == "export":
        if not any(
            effective.get(k)
            for k in ("CHATGPT_ACCESS_TOKEN", "CHATGPT_SESSION_TOKEN", "CHATGPT_SESSION_TOKEN_0")
        ):
            auth = prompt(
                "Source authentication", choices=("bearer", "cookie", "split"), default="bearer"
            )
            keys = {
                "bearer": ["CHATGPT_ACCESS_TOKEN"],
                "cookie": ["CHATGPT_SESSION_TOKEN"],
                "split": ["CHATGPT_SESSION_TOKEN_0", "CHATGPT_SESSION_TOKEN_1"],
            }[auth]
            for key in keys:
                fill_env(key, key, secret=True)
        if optional:
            fill_env("CHATGPT_OUTPUT_DIR", "Snapshot directory", default="chatgpt_export")
        Config.from_env(effective)
    elif workflow == "import":
        fill_env("CHATGPT_IMPORT_ARCHIVE", "Official source ZIP or JSON path")
        if optional:
            fill_env("CHATGPT_OUTPUT_DIR", "Snapshot directory", default="chatgpt_export")
    elif workflow == "semantic" and not (dest or effective.get("CONTINUITY_DEST")):
        fill_env(
            "CONTINUITY_EMBEDDING_MODEL", "Local Ollama embedding model", default=DEFAULT_EMBEDDING
        )
    elif workflow in ("openwebui", "pack") and not (dest or effective.get("CONTINUITY_DEST")):
        if workflow == "pack":
            fill_env(
                "CONTINUITY_MEMORY_MODEL", "Open WebUI model ID for processing archived user text"
            )
        validate_url(fill_env("OPENWEBUI_URL", "Open WebUI URL"))
        fill_env("OPENWEBUI_TOKEN", "Open WebUI API token", secret=True)
    else:
        active = effective.get("CONTINUITY_DEST", "").strip()
        name = dest or active or prompt("Destination name", default="personal")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
            raise ConfigError("Invalid destination name")
        key = "CONTINUITY_DESTINATIONS"
        raw = effective.get(key, "")
        profiles = tomlkit.parse(raw)
        before = profiles.as_string()
        if name not in profiles:
            profiles.add(name, tomlkit.table())
        profile = profiles[name]
        effective[key] = profiles.as_string()
        defaults = Destination.load(name, env=effective)

        def setting(field, label, **kwargs):
            if profile.get(field) in (None, ""):
                answer = prompt(label, **kwargs)
                if answer:
                    profile[field] = answer
                    changed.append(f"{name}.{field}")
            return profile.get(field)

        if workflow == "prepare" and not defaults.source.exists():
            setting("source", "Source archive or snapshot directory", default=str(defaults.source))
        if workflow == "native":
            setting("source_codex_home", "Source desktop profile", default="~/.codex")
            setting("codex_home", "Destination desktop profile", default="~/.codex-destination")
            setting(
                "native_snapshot",
                "Native snapshot directory",
                default=str(defaults.bundle.with_name(defaults.bundle.name + "-native")),
            )
            setting("account", "Destination ChatGPT sign-in email")
        if workflow == "inventory":
            setting(
                "inventory",
                "Plugin inventory output",
                default=str(defaults.bundle.with_name(defaults.bundle.name + "-setup.json")),
            )
        if workflow == "project":
            from continuity_project import project_url

            project_url(setting("project_url", "ChatGPT project overview URL"))
        if workflow in ("apply", "verify-destination"):
            setting("account", "Destination ChatGPT sign-in email")
        if workflow == "verify-destination":
            setting("destination_export", "Destination account export path")
        if workflow == "semantic":
            setting("embedding_model", "Local Ollama embedding model", default=DEFAULT_EMBEDDING)
        if workflow == "pack":
            setting("memory_model", "Open WebUI model ID for processing archived user text")
        if workflow in ("openwebui", "pack"):
            url = setting("openwebui_url", "Open WebUI URL")
            validate_url(url)
            token_key = setting(
                "openwebui_token_env",
                "Token environment variable name",
                default=default_token_key(name, profiles),
            )
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_key):
                raise ConfigError("Invalid token environment variable name")
            fill_env(token_key, "Open WebUI API token", secret=True)

        if optional:
            for field in OPTIONS[workflow]:
                if profile.get(field) not in (None, ""):
                    continue
                default = getattr(defaults, field)
                if isinstance(default, bool):
                    value = prompt(field, choices=("true", "false"), default=str(default).lower())
                    profile[field] = value == "true"
                    changed.append(f"{name}.{field}")
                else:
                    setting(
                        field,
                        field,
                        default=str(default) if default is not None else "",
                        optional=default is None,
                    )
        if profiles.as_string() != before:
            # effective[key] currently contains the candidate edit. Compare the original value.
            effective[key] = raw
            ensure_editable(key)
            if not env.get(key) and raw:
                raise ConfigError(
                    "Destination definitions are inherited. Edit them at their source"
                )
            effective[key] = profiles.as_string()
            Destination.load(name, env=effective)
            env[key] = tomlkit.string(effective[key], multiline=True)
            if name not in tomlkit.parse(before):
                changed.append(f"destination {name}")
        if not active:
            ensure_editable("CONTINUITY_DEST")
            env["CONTINUITY_DEST"] = name
            changed.append("CONTINUITY_DEST")

    if changed:
        with config_write_lock(path):
            current = path.read_bytes() if path.exists() else None
            if path.is_symlink() or current != original:
                raise ConfigError("Config changed during setup. Run configure again")
            write_text_file(path, doc.as_string())
        print("Saved settings in mise.local.toml: " + ", ".join(changed))
    else:
        print("All required settings are already available.")
    return effective


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow", choices=WORKFLOWS)
    parser.add_argument("--dest", help="Named migration destination")
    parser.add_argument(
        "--optional", action="store_true", help="Also prompt for unset workflow options"
    )
    args = parser.parse_args(argv)
    if not sys.stdin.isatty():
        parser.exit(
            2,
            "Interactive configuration requires a terminal. Use mise.local.toml in unattended runs.\n",
        )
    try:
        configure(
            Path(__file__).resolve().with_name("mise.local.toml"),
            args.workflow,
            args.dest,
            args.optional,
        )
    except (EOFError, KeyboardInterrupt):
        parser.exit(130, "Configuration cancelled. No settings saved.\n")
    except ConfigError as exc:
        parser.exit(1, f"{exc}. No settings saved.\n")
    except (ValueError, OSError, TOMLKitError, getpass.GetPassWarning):
        parser.exit(
            1,
            "Configuration could not be saved. Check the existing TOML, file access, and entered settings.\n",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
