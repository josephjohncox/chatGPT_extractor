"""Validated artifact preservation and chat links; never execute or index archived files."""

import hashlib
import html
import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit


@dataclass
class AssetFile:
    key: str
    path: Path
    name: str
    size: int
    sha256: str
    metadata: dict


@dataclass
class ArtifactPlan:
    assets: dict[str, dict] = field(default_factory=dict)
    files: list[AssetFile] = field(default_factory=list)
    conversations: dict[str, list[str]] = field(default_factory=dict)
    gaps: dict[str, int] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    bindings: dict = field(default_factory=dict)


def owned_path(root: Path, relative: str) -> Path:
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.parts[0] != ".chatgpt-assets":
        raise ValueError("Artifact path must stay inside .chatgpt-assets")
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Artifact paths cannot contain symlinks")
    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError("Artifact path escapes export")
    return current


def verify_file(item: AssetFile) -> None:
    if item.path.is_symlink() or not item.path.is_file() or item.path.stat().st_size != item.size:
        raise ValueError(f"Missing or changed artifact: {item.key}")
    with item.path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != item.sha256:
        raise ValueError(f"Artifact checksum mismatch: {item.key}")


def load_artifacts(root: Path, *, canvas_notes: bool = False) -> ArtifactPlan:
    if not root.is_dir():
        raise ValueError("Artifact import requires an export directory")
    manifest = owned_path(root, ".chatgpt-assets/manifest.json")
    # Older exports may have no attachment inventory. Report that, not a false success.
    if not manifest.exists():
        return ArtifactPlan(gaps={"manifest_missing": 1})
    marker = owned_path(root, ".chatgpt-assets/.managed")
    if marker.read_text() != "chatgpt-extractor attachments v1":
        raise ValueError("Unowned artifact manifest")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Cannot read artifact manifest") from exc
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("assets"), dict)
    ):
        raise ValueError("Invalid artifact manifest")
    plan = ArtifactPlan()
    for key, entry in data["assets"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("reference"), dict):
            raise ValueError("Invalid artifact entry")
        outcome = entry.get("outcome")
        if outcome not in {"saved", "partial"}:
            label = str(outcome or "unknown")
            plan.gaps[label] = plan.gaps.get(label, 0) + 1
            continue
        ref = entry["reference"]
        if ref.get("kind") not in {"file", "sandbox", "canvas"}:
            raise ValueError("Unsupported saved artifact kind")
        plan.assets[key] = entry
        for is_history in [False, True] if ref.get("kind") == "canvas" else [False]:
            path_key, size_key, hash_key = (
                ("history", "history_bytes", "history_sha256")
                if is_history
                else ("path", "bytes", "sha256")
            )
            if not isinstance(entry.get(path_key), str):
                raise ValueError(f"Artifact lacks {path_key}: {key}")
            path = owned_path(root, entry[path_key])
            size, sha = entry.get(size_key), entry.get(hash_key)
            if (
                not isinstance(size, int)
                or size < 0
                or not isinstance(sha, str)
                or not re.fullmatch(r"[a-f0-9]{64}", sha)
            ):
                raise ValueError(f"Artifact lacks valid checksum/size: {key}")
            name = str(entry.get("name") or path.name).replace("\\", "/").split("/")[-1]
            name = re.sub(r"[\x00-\x1f\x7f]", "_", name) or "artifact"
            if is_history:
                name += ".history.json"
            item = AssetFile(
                f"{key}:{'history' if is_history else 'file'}",
                path,
                name,
                size,
                sha,
                {
                    "chatgpt_asset_id": key,
                    "chatgpt_reference": ref,
                    "outcome": outcome,
                    "artifact_part": "history" if is_history else "file",
                },
            )
            verify_file(item)
            plan.files.append(item)
            # Only prose canvases become Notes. HTML and code remain downloadable source.
            if (
                canvas_notes
                and not is_history
                and ref.get("kind") == "canvas"
                and path.suffix.lower() in {".md", ".txt"}
            ):
                text = path.read_text(encoding="utf-8")
                warning = (
                    "PARTIAL reconstruction: some Canvas edits could not be replayed.\n\n"
                    if outcome == "partial"
                    else ""
                )
                # Preserve the original file separately; prevent raw HTML in the Note copy.
                plan.notes[key] = warning + html.escape(text, quote=False)
        cid = ref.get("conversation_id")
        if isinstance(cid, str) and cid:
            plan.conversations.setdefault(cid, []).append(key)
    conversations = data.get("conversations", {})
    if not isinstance(conversations, dict):
        raise ValueError("Invalid artifact conversation inventory")
    for cid, record in conversations.items():
        refs = record.get("references") if isinstance(record, dict) else None
        if not isinstance(refs, list) or not all(isinstance(key, str) for key in refs):
            raise ValueError("Invalid conversation artifact references")
        for key in refs:
            if key not in data["assets"]:
                raise ValueError("Conversation references an absent artifact")
            if key in plan.assets and key not in plan.conversations.setdefault(cid, []):
                plan.conversations[cid].append(key)
    return plan


def select_artifacts(plan: ArtifactPlan, ident: str, detail: dict) -> None:
    keys = set(chat_asset_keys(plan, ident, detail))
    plan.files = [item for item in plan.files if item.metadata["chatgpt_asset_id"] in keys]
    plan.assets = {key: plan.assets[key] for key in sorted(keys)}
    plan.notes = {key: note for key, note in plan.notes.items() if key in keys}


DOWNLOAD = re.compile(
    r"\]\(\s*<?((?:(?:sandbox|sediment|file-service|attachment|oai-library|library-file|oai-libfile):"
    r"|https://chatgpt\.com/library/?\?)(?:[^()\n<>]|\([^()\n]*\))+?)>?\s*\)",
    re.I,
)


def file_locator(url: str) -> str:
    """Normalize the destination only. Never infer identity from the human link label."""
    url = html.unescape(url.strip())
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme == "sandbox":
        return unquote(parsed.path)
    if parsed.scheme == "https":
        value = parse_qs(parsed.query).get("file_id", [""])[0]
    elif parsed.scheme == "sediment" and parsed.fragment.startswith(("file-", "file_")):
        value = parsed.fragment.split("#")[0]
    else:
        value = unquote(parsed.netloc or parsed.path.lstrip("/"))
    return value.removeprefix("file-inline-").split("~", 1)[0]


def answer_parts(message):
    content = message.get("content", "")
    if message.get("chatgpt_activity") and "</details>" in content:
        prefix, separator, content = content.partition("</details>")
        return prefix + separator, content
    return "", content


def repair_downloads(messages, links, grouped_targets):
    # An upload can be recorded on a tool node and cited from multiple later answers.
    # Prefer a node-specific binding over a unique conversation-level alias.
    scoped: dict[tuple[str, str], set[str]] = {}
    aliases: dict[str, set[str]] = {}
    for link in links:
        ref = link["reference"]
        url = link["url"]
        for identifier in [ref.get("locator"), *ref.get("file_ids", [])]:
            if identifier:
                aliases.setdefault(identifier.removeprefix("sandbox:"), set()).add(url)
        if link.get("name"):
            aliases.setdefault("/mnt/data/" + link["name"], set()).add(url)
        for binding in link.get("bindings", []):
            node, locator = binding["node"], binding["locator"]
            aliases.setdefault(locator, set()).add(url)
            for visible in [node] if node in messages else grouped_targets.get(node, []):
                scoped.setdefault((visible, locator), set()).add(url)
    for node, message in messages.items():
        prefix, answer = answer_parts(message)

        def replace(match):
            locator = file_locator(match[1])
            found = scoped.get((node, locator)) or aliases.get(locator, set())
            if len(found) != 1:
                return match[0]
            return "](" + next(iter(found)) + ")"

        message["content"] = prefix + DOWNLOAD.sub(replace, answer)


def journaled_upload(db, scope, key, digest, send):
    db.execute(
        "CREATE TABLE IF NOT EXISTS artifact_uploads (scope TEXT, source_id TEXT, "
        "digest TEXT, remote_id TEXT, PRIMARY KEY(scope, source_id))"
    )
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT digest, remote_id FROM artifact_uploads WHERE scope=? AND source_id=?",
            (scope, key),
        ).fetchone()
        if row:
            if row[0] != digest:
                raise ValueError(f"Artifact changed since upload: {key}")
            if not row[1]:
                raise ValueError(
                    f"Uncertain artifact upload: {key}; reconcile artifact_uploads journal"
                )
            return row[1]
        db.execute("INSERT INTO artifact_uploads VALUES (?, ?, ?, NULL)", (scope, key, digest))
    result = send()
    if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"]:
        raise ValueError("Artifact upload response lacks ID; journal left pending")
    with db:
        db.execute(
            "UPDATE artifact_uploads SET remote_id=? WHERE scope=? AND source_id=?",
            (result["id"], scope, key),
        )
    return result["id"]


def upload_artifacts(
    plan: ArtifactPlan, db, session, base: str, scope: str, request
) -> dict[str, dict]:
    """Upload one file at a time, with processing disabled; create private Canvas Notes."""
    remote: dict[str, str] = {}
    for number, item in enumerate(plan.files, 1):

        def send_file(item=item):
            # Revalidate just before upload, not only during preflight.
            verify_file(item)
            with item.path.open("rb") as stream:
                result = request(
                    session,
                    "POST",
                    base + "/api/v1/files/",
                    params={"process": "false"},
                    files={"file": (item.name, stream, "application/octet-stream")},
                    data={"metadata": json.dumps(item.metadata)},
                )
            meta = result.get("meta", {}) if isinstance(result, dict) else {}
            if meta.get("size") != item.size or meta.get("file_hash") != item.sha256:
                raise ValueError("Server file size/checksum not confirmed; journal left pending")
            return result

        digest = hashlib.sha256(
            json.dumps(
                {"sha256": item.sha256, "name": item.name, "meta": item.metadata}, sort_keys=True
            ).encode()
        ).hexdigest()
        remote[item.key] = journaled_upload(db, scope, item.key, digest, send_file)
        print(f"Artifact files: {number}/{len(plan.files)} ready", flush=True)
    links = {}
    for key, entry in plan.assets.items():
        file_id = remote[f"{key}:file"]
        download = base + "/api/v1/files/" + quote(file_id, safe="") + "/content?attachment=true"
        link: dict[str, Any] = {
            "asset_id": key,
            "name": str(entry.get("name") or "Artifact"),
            "url": download,
            "file_id": file_id,
            "outcome": entry["outcome"],
            "reference": entry["reference"],
            "sha256": entry["sha256"],
        }
        history_id = remote.get(f"{key}:history")
        if history_id:
            link["history_url"] = (
                base + "/api/v1/files/" + quote(history_id, safe="") + "/content?attachment=true"
            )
        if key in plan.notes:
            title = ("[Partial] " if entry["outcome"] == "partial" else "") + link["name"]
            form = {
                "title": title,
                "data": {"content": {"md": plan.notes[key], "html": "", "json": None}},
                "meta": {
                    "chatgpt_asset_id": key,
                    "chatgpt_reference": entry["reference"],
                    "outcome": entry["outcome"],
                    "source_url": download,
                    "history_url": link.get("history_url"),
                },
                "access_grants": [],
            }

            def send_note(form=form):
                result = request(session, "POST", base + "/api/v1/notes/create", json=form)
                content = (
                    ((result.get("data") or {}).get("content") or {})
                    if isinstance(result, dict)
                    else {}
                )
                if content.get("md") != form["data"]["content"]["md"]:
                    raise ValueError("Canvas Note content not confirmed; journal left pending")
                return result

            digest = hashlib.sha256(json.dumps(form, sort_keys=True).encode()).hexdigest()
            note_id = journaled_upload(db, scope, f"{key}:note", digest, send_note)
            link["note_url"] = base + "/notes/" + quote(note_id, safe="")
        links[key] = link
    return links


def chat_asset_keys(plan: ArtifactPlan, ident: str, detail: dict) -> list[str]:
    keys = list(plan.conversations.get(ident, []))
    project = detail.get("gizmo_id") or detail.get("project_id") or detail.get("_project_id")
    if isinstance(project, str) and project.startswith("g-p-"):
        for key, entry in plan.assets.items():
            ref = entry["reference"]
            if (
                ref.get("project_id") == project
                and not ref.get("conversation_id")
                and key not in keys
            ):
                keys.append(key)
    return keys


def chat_asset_links(plan: ArtifactPlan, links: dict, ident: str, detail: dict) -> list[dict]:
    result = []
    for key in chat_asset_keys(plan, ident, detail):
        link = links[key]
        bindings = plan.bindings.get((ident, key))
        if bindings and isinstance(link, dict):
            link = dict(link, bindings=bindings)
        result.append(link)
    return result


def recovered_links(db, scope, ident, links):
    """Keep supplemental downloads on subsequent rebuilds in this destination."""
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS recovered_links (scope TEXT, source_id TEXT, "
            "asset_id TEXT, link TEXT, PRIMARY KEY(scope, source_id, asset_id))"
        )
        for link in links:
            if link["reference"].get("kind") == "recovered":
                db.execute(
                    "INSERT OR REPLACE INTO recovered_links VALUES (?, ?, ?, ?)",
                    (scope, ident, link["asset_id"], json.dumps(link)),
                )
    regular = [link for link in links if link["reference"].get("kind") != "recovered"]
    rows = db.execute(
        "SELECT link FROM recovered_links WHERE scope=? AND source_id=? ORDER BY asset_id",
        (scope, ident),
    )
    return regular + [json.loads(row[0]) for row in rows]


def escape_label(value: str) -> str:
    value = html.escape(value.replace("\n", " ").replace("\r", " "), quote=False)
    return re.sub(r"([\\`*_{}\[\]()!])", r"\\\1", value)


def enrich_chat(chat: dict, links: list[dict]) -> dict:
    """Append manifest-backed links, preserving existing branches and original source JSON."""
    result = deepcopy(chat)
    existing = {item["asset_id"]: item for item in result.get("chatgpt_artifacts", [])}
    history = result.get("history") or {}
    messages = history.get("messages") or {}
    source = result.get("chatgpt_source") or {}
    mapping = source.get("mapping") or {}
    grouped_targets: dict[str, list[str]] = {}
    for node_id, message in messages.items():
        for source_id in message.get("chatgpt_source_node_ids", []):
            grouped_targets.setdefault(source_id, []).append(node_id)
    repair_downloads(messages, links, grouped_targets)
    for link in links:
        key = link["asset_id"]
        if key in existing:
            if any(link.get(k) != v for k, v in existing[key].items() if k != "bindings"):
                raise ValueError("Existing artifact links differ; refusing to overwrite")
            if existing[key].get("bindings") == link.get("bindings"):
                continue
        target = link["reference"].get("message_id")
        if target not in mapping and target not in messages:
            target = next(
                (
                    node
                    for node, value in mapping.items()
                    if (value.get("message") or {}).get("id") == target
                ),
                None,
            )
        targets = (
            ([target] if target in messages else grouped_targets.get(target, []))
            if isinstance(target, str)
            else []
        )
        seen = set()
        while not targets and target in mapping and target not in seen:
            seen.add(target)
            target = mapping[target].get("parent")
            targets = (
                ([target] if target in messages else grouped_targets.get(target, []))
                if isinstance(target, str)
                else []
            )
        if not targets:
            target = history.get("currentId")
            if not isinstance(target, str) or target not in messages:
                raise ValueError("No visible message available for artifact links")
            targets = [target]
        locations: dict[str, list[str]] = {}
        for binding in link.get("bindings", []):
            source_node = binding["node"]
            for visible in (
                [source_node] if source_node in messages else grouped_targets.get(source_node, [])
            ):
                locations.setdefault(visible, []).append(binding["locator"])
        if locations:
            targets = list(locations)
        label = escape_label(link["name"])
        partial = " **[Partial reconstruction]**" if link["outcome"] == "partial" else ""
        text = f"\n\nImported artifact{partial}: [{label}]({link['url']})"
        if link.get("history_url"):
            text += f" · [Canvas history]({link['history_url']})"
        if link.get("note_url"):
            text += f" · [Editable Note]({link['note_url']})"
        for target in targets:
            prefix, content = answer_parts(messages[target])
            content = content.replace(
                "[Non-text content retained in chatgpt_source; file not uploaded]",
                "[Media references in source]",
            )
            if (
                link["url"] not in content
                or (partial or link.get("history_url") or link.get("note_url"))
                and text not in content
            ):
                content += text
            messages[target]["content"] = prefix + content
        existing[key] = link
    if links:
        result["chatgpt_artifacts"] = list(existing.values())
        for message in result.get("messages", []):
            if message.get("id") in messages:
                message["content"] = messages[message["id"]]["content"]
    return result


def confirmed_downloads(expected, actual):
    """Require the returned messages to retain downloads as well as the manifest."""
    if not isinstance(actual, dict) or actual.get("chatgpt_artifacts") != expected.get(
        "chatgpt_artifacts"
    ):
        return False
    remote = (actual.get("history") or {}).get("messages") or {}
    for node, message in expected["history"]["messages"].items():
        content = message.get("content", "")
        if "/api/v1/files/" in content and (remote.get(node) or {}).get("content") != content:
            return False
    return True


def update_existing_artifacts(db, session, base, scope, ident, links, allow_update, request):
    row = db.execute(
        "SELECT remote_id FROM imports WHERE scope=? AND source_id=?", (scope, ident)
    ).fetchone()
    if not row or not row[0]:
        raise ValueError("No completed chat import for artifact links")
    endpoint = base + "/api/v1/chats/" + quote(row[0], safe="")
    remote = request(session, "GET", endpoint)
    if (
        not isinstance(remote, dict)
        or remote.get("id") != row[0]
        or not isinstance(remote.get("chat"), dict)
    ):
        raise ValueError("Cannot verify existing chat for artifact links")
    chat = remote["chat"]
    enriched = enrich_chat(chat, links)
    if enriched == chat:
        return
    if not allow_update:
        raise ValueError(
            "Existing chat needs artifact links. Use --update-existing-artifacts to "
            "allow changing its last-update date; avoid editing chats during migration"
        )
    # Send only the message nodes we changed, allowing server history merging to retain others.
    messages = enriched["history"]["messages"]
    changed = {
        key: value
        for key, value in messages.items()
        if value != chat["history"]["messages"].get(key)
    }
    patch = {"history": {"messages": changed}, "chatgpt_artifacts": enriched["chatgpt_artifacts"]}
    if "messages" in enriched:
        patch["messages"] = enriched["messages"]
    result = request(session, "POST", endpoint, json={"chat": patch})
    if not isinstance(result, dict) or not confirmed_downloads(enriched, result.get("chat")):
        raise ValueError("Server did not confirm artifact links; inspect chat before retrying")
