"""Optional account setup snapshots from the same read-only web session as export."""

import asyncio
from typing import Any

from chatgpt_client import ExportError, HTTPError, RetryStopped
from continuity_desktop import Desktop, inventory, read_routines, validate_routines
from openwebui_import import load_extras

MEMORY_KEYS = ("memories", "memory_entries", "items")


def collection(client, token, endpoint, keys, params=None):
    """Keep single responses intact and combine explicitly paginated lists."""
    params = dict(params or {})
    first = page = client.json(endpoint, token, params=params or None, label=endpoint)
    fields = [k for k in keys if isinstance(first.get(k), list)]
    field = next((k for k in fields if first[k]), fields[0] if fields else None)
    seen: set[str] = set()
    while cursor := page.get("next_cursor") or page.get("nextCursor") or page.get("cursor"):
        if not field or not isinstance(cursor, str) or cursor in seen or len(seen) >= 1000:
            raise ExportError(f"{endpoint}: invalid pagination")
        seen.add(cursor)
        page = client.json(endpoint, token, params={**params, "cursor": cursor}, label=endpoint)
        if not isinstance(page.get(field), list):
            raise ExportError(f"{endpoint}: changed response shape")
        first[field].extend(page[field])
    if page.get("has_more") or page.get("hasMore"):
        raise ExportError(f"{endpoint}: missing pagination cursor")
    if seen:
        for key in ("next_cursor", "nextCursor", "cursor", "has_more", "hasMore"):
            if key in first:
                first[key] = page.get(key)
    return first, field


def web_connections(client, token):
    payload, key = collection(
        client, token, "connectors/directory/list", ("connectors", "items", "apps")
    )
    if not key:
        raise ValueError("Unknown connector directory")
    connections = {}
    marked = False
    for app in payload[key]:
        flags = [app.get(k) for k in ("is_connected", "connected", "is_installed", "installed")]
        if any(type(flag) is bool for flag in flags):
            marked = True
        if not any(flag is True for flag in flags):
            continue
        ident = app.get("id") or app.get("connector_id")
        if not isinstance(ident, str) or not ident:
            raise ValueError("Missing connector ID")
        connections[ident] = {
            "id": ident,
            "name": app.get("name") or ident,
            "enabled": app.get("is_enabled", app.get("enabled", True)) is True,
        }
    if not marked:
        raise ValueError("No connection state in directory")
    return list(connections.values())


def web_routines(client, token):
    payload, key = collection(client, token, "tasks", ("automations", "tasks", "items"))
    if not key:
        raise ValueError("Unknown task response")
    routines = []
    for task in payload[key]:
        record = {
            k: task[k]
            for k in (
                "id",
                "title",
                "prompt",
                "schedule",
                "is_enabled",
                "schedule_status",
                "default_timezone",
                "timing_mode",
                "thread_mode",
                "conversation_id",
                "model",
                "reasoning_effort",
                "environment_selection",
                "display_schedule",
            )
            if k in task
        }
        if "is_enabled" not in record and record.get("schedule_status") in (
            "active",
            "paused",
            "finished",
        ):
            record["is_enabled"] = record["schedule_status"] == "active"
        routines.append(record)
    validate_routines(routines)
    return routines


async def desktop_inventory(home):
    async with Desktop(home=home) as desktop:
        return await inventory(desktop)


def capture_setup(client, token, root, dest, desktop_enabled, report, memory_saved):
    status: dict[str, Any] = {}
    data: dict[str, Any] = {"plugins": [], "connections": [], "routines": [], "capture": status}
    if memory_saved:
        try:
            memories, _ = load_extras(root, True, None)
            status["memories"] = {"source": "web", "usable": len(memories)}
        except ValueError:
            status["memories"] = {"source": "web", "usable": None}
            report.warning("Raw memory JSON saved but its entries could not be read")
    else:
        status["memories"] = {"source": "unavailable"}

    for key, fetch in (("connections", web_connections), ("routines", web_routines)):
        try:
            data[key] = fetch(client, token)
            status[key] = "web"
        except HTTPError as exc:
            if isinstance(exc, RetryStopped) or exc.status == 401 or exc.browser_challenge:
                raise
            status[key] = f"unavailable (HTTP {exc.status})"
        except (ExportError, ValueError, TypeError, AttributeError, KeyError):
            status[key] = "unrecognized or unavailable"

    if dest.routines and not data["routines"] and dest.routines.is_file():
        data["routines"] = read_routines(dest.routines)
        status["routines"] = "configured file"
    status["plugins"] = "desktop disabled"
    if desktop_enabled:
        try:
            local = asyncio.run(desktop_inventory(dest.source_codex_home))
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            status["plugins"] = "desktop unavailable"
            report.warning("Source desktop inventory unavailable")
        else:
            data["plugins"] = local["plugins"]
            status["plugins"] = "desktop"
            merged = {a["id"]: a for a in data["connections"]}
            merged.update({a["id"]: a for a in local["connections"]})
            data["connections"] = list(merged.values())
            status["connections"] = "web + desktop" if status["connections"] == "web" else "desktop"
    for key in ("connections", "routines"):
        if status[key].startswith(("unavailable", "unrecognized")):
            report.warning(f"Account export: {key} {status[key]}")
    report.result(
        f"Account export: {len(data['connections'])} connectors, {len(data['plugins'])} plugins, {len(data['routines'])} routines, usable web memories: {status['memories'].get('usable', 'unavailable')}"
    )
    return data
