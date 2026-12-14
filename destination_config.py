"""Resolve named migration destinations from the private mise environment."""

import os
import re
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path

from export_config import ConfigError, output_directory

DEFAULT_EMBEDDING = "qwen3-embedding:0.6b"


@dataclass(frozen=True)
class Destination:
    name: str = ""
    source: Path = Path("chatgpt_export")
    bundle: Path = Path(".local/continuity/bundle")
    native_snapshot: Path | None = None
    inventory: Path | None = None
    routines: Path | None = None
    destination_export: Path | None = None
    account: str = ""
    project_url: str = ""
    project_max_files: int = 25
    codex_home: Path | None = None
    source_codex_home: Path | None = None
    openwebui_source: Path = Path("chatgpt_export")
    memory_model: str = ""
    embedding_model: str = ""
    openwebui_url: str = ""
    openwebui_state: Path = Path(".local/openwebui-import.sqlite3")
    openwebui_token_env: str = "OPENWEBUI_TOKEN"
    openwebui_all: bool = False
    all_branches: bool = False
    memories: bool = False
    instructions: bool = False
    register_mcp: bool = False
    open_connections: bool = False

    @classmethod
    def load(cls, name=None, *, env=None):
        env = os.environ if env is None else env
        name = env.get("CONTINUITY_DEST", "").strip() if name is None else name
        snapshot = output_directory(env.get("CHATGPT_OUTPUT_DIR", "chatgpt_export"))
        source = output_directory(env.get("CONTINUITY_SOURCE") or str(snapshot))
        if not name:
            return cls(
                source=source,
                openwebui_source=snapshot,
                embedding_model=env.get("CONTINUITY_EMBEDDING_MODEL", "").strip(),
                memory_model=env.get("CONTINUITY_MEMORY_MODEL", ""),
                openwebui_url=env.get("OPENWEBUI_URL", ""),
            )
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
            raise ConfigError("Invalid destination name")
        try:
            profiles = tomllib.loads(env.get("CONTINUITY_DESTINATIONS", ""))
        except tomllib.TOMLDecodeError:
            raise ConfigError("Invalid TOML in CONTINUITY_DESTINATIONS") from None
        config = profiles.get(name)
        if not isinstance(config, dict):
            raise ConfigError(f"Unknown destination {name!r} in CONTINUITY_DESTINATIONS")
        base = Path(".local/continuity") / name
        defaults = cls(
            name=name,
            source=source,
            bundle=base / "bundle",
            openwebui_state=base / "openwebui.sqlite3",
            openwebui_source=snapshot,
            openwebui_token_env="",
        )
        allowed = {f.name for f in fields(cls)} - {"name"}
        if not config.keys() <= allowed:
            raise ConfigError(f"Unknown option in destination {name!r}")
        options = {}
        for key, value in config.items():
            if value == "":
                continue
            default = getattr(defaults, key)
            if isinstance(default, bool):
                if type(value) is not bool:
                    raise ConfigError(f"{key} must be a TOML boolean")
            elif key == "project_max_files":
                if type(value) is not int or not 2 <= value <= 40:
                    raise ConfigError("project_max_files must be an integer between 2 and 40")
            elif not isinstance(value, str) or not value.strip():
                raise ConfigError(f"{key} must be a nonempty string")
            elif isinstance(default, Path) or default is None:
                value = output_directory(value)
            elif key == "openwebui_token_env" and not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", value):
                raise ConfigError("openwebui_token_env must name an environment variable")
            options[key] = value
        return replace(defaults, **options)
