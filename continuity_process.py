"""Environment for the destination desktop and its CLI helpers."""

import os
import tomllib
from pathlib import Path


def desktop_environment(home: Path | None = None) -> dict[str, str]:
    """Keep the user's desktop/provider environment, excluding source migration credentials."""
    try:
        profiles = tomllib.loads(os.environ.get("CONTINUITY_DESTINATIONS", ""))
    except tomllib.TOMLDecodeError:
        raise ValueError("Invalid TOML in CONTINUITY_DESTINATIONS") from None
    private = {
        profile["openwebui_token_env"]
        for profile in profiles.values()
        if isinstance(profile, dict) and isinstance(profile.get("openwebui_token_env"), str)
    }
    # mise's activation diff can contain the values it set in the environment.
    private.update(("__MISE_DIFF", "CONTROL_PLANE_API_KEY"))
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in private and not name.startswith(("CHATGPT_", "OPENWEBUI_", "CONTINUITY_"))
    }
    if home is not None:
        env["CODEX_HOME"] = str(home.resolve())
    return env
