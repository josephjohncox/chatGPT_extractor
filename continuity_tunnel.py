"""Run OpenAI's tunnel client for one private archive on macOS."""

import argparse
import os
import plistlib
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from continuity_archive import Archive, stable
from continuity_memory import MemoryIndex
from destination_config import Destination
from export_io import write_text_file

ROOT = Path(__file__).resolve().parent


def agent(label, mise, client, name):
    return dict(
        Label=label,
        ProgramArguments=[
            mise,
            "-C",
            str(ROOT),
            "run",
            "--quiet",
            "continuity:tunnel",
            "--",
            "run",
            "--dest=" + name,
        ],
        EnvironmentVariables={
            "PATH": f"{Path(client).parent}:{Path(mise).parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        },
        RunAtLoad=True,
        KeepAlive=True,
        ThrottleInterval=30,
    )


def manage(action, dest):
    profile = "continuity-" + stable(str(ROOT), dest.name)[:12]
    label = "local.chatgpt-extractor." + profile
    path: Path
    domain: str
    loaded: bool
    if action in ("install", "uninstall", "status", "restart"):
        if sys.platform != "darwin":
            raise ValueError("LaunchAgent commands require macOS")
        domain = f"gui/{os.getuid()}"
        path = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        if action == "restart":
            subprocess.run(["launchctl", "kickstart", "-k", domain + "/" + label], check=True)
            return
        if action == "status":
            subprocess.run(["launchctl", "print", domain + "/" + label], check=True)
            return
        loaded = (
            subprocess.run(
                ["launchctl", "print", domain + "/" + label],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
        if action == "uninstall":
            if loaded:
                subprocess.run(["launchctl", "bootout", domain + "/" + label], check=True)
            path.unlink(missing_ok=True)
            return
    mise = shutil.which("mise")
    client = shutil.which("tunnel-client")
    if not mise or not client:
        raise ValueError("Install mise and the OpenAI tunnel-client on PATH")
    if not os.environ.get("CONTROL_PLANE_API_KEY"):
        raise ValueError("Run mise run configure -- --workflow tunnel first")
    archive = Archive(dest.bundle.expanduser())
    with MemoryIndex(archive, dest):
        pass
    if action == "install":
        config = plistlib.dumps(agent(label, mise, client, dest.name)).decode()
        if path.exists() and path.read_text() != config:
            raise ValueError("Existing LaunchAgent differs. Uninstall it before reconfiguring")
        write_text_file(path, config)
        if not loaded:
            subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
        return
    command = [client, action, "--profile", profile]
    if action == "init":
        tunnel = os.environ.get("CONTINUITY_TUNNEL_ID", "")
        if not re.fullmatch("tunnel_[a-zA-Z0-9_-]+", tunnel):
            raise ValueError("Configure CONTINUITY_TUNNEL_ID for the destination workspace")
        server = [
            mise,
            "-C",
            str(ROOT),
            "run",
            "--quiet",
            "continuity:memory",
            "--",
            str(archive.root),
            "--dest=" + dest.name,
        ]
        command.extend(
            [
                "--sample",
                "sample_mcp_stdio_local",
                "--tunnel-id",
                tunnel,
                "--mcp-command",
                shlex.join(server),
            ]
        )
    if action == "doctor":
        command.append("--explain")
    env = {
        name: os.environ[name]
        for name in ("PATH", "HOME", "USER", "TMPDIR", "LANG", "CONTROL_PLANE_API_KEY")
        if name in os.environ
    }
    os.execve(client, command, env)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["init", "doctor", "run", "install", "status", "restart", "uninstall"]
    )
    parser.add_argument("--dest")
    args = parser.parse_args()
    try:
        manage(args.action, Destination.load(args.dest))
    except (ValueError, OSError, subprocess.CalledProcessError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
