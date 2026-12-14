"""Offer conversation transcripts to the graphical importer without importing them locally."""

import fcntl
import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path

from continuity_archive import Archive, checksum, history, stable
from continuity_chatgpt import native_threads
from continuity_desktop import (
    Desktop,
    branch_rows,
    expected,
    ledger_thread,
    rekey_session,
    session_payload,
    transcript_digest,
)
from continuity_native import inspect_snapshot
from continuity_verify import compare_receipts
from export_io import write_json_file, write_text_file
from openwebui_import import read_json


def probe(token):
    title = f"Continuity test {token}"
    return {
        "id": token,
        "title": title,
        "mapping": {
            "question": {
                "parent": None,
                "message": {"author": {"role": "user"}, "content": {"parts": [title]}},
            },
            "answer": {
                "parent": "question",
                "message": {
                    "author": {"role": "assistant"},
                    "content": {"parts": [f"Bridge reply {token}"]},
                },
            },
        },
        "current_node": "answer",
    }


def selection(args, root, token):
    if not args.conversation and not args.limit:
        yield probe(token)
        return
    if args.native:
        sessions, names, _ = inspect_snapshot(root)
        ids = sorted(sessions)
    else:
        archive = Archive(root)
        archive.verify()
        ids = [item["id"] for item in archive.plan["conversations"]]
    chosen = (
        list(dict.fromkeys(args.conversation))
        if args.conversation
        else ids[args.offset : args.offset + args.limit]
    )
    if not chosen or not set(chosen).issubset(ids):
        raise ValueError("Empty batch or unknown conversation ID")
    if args.native:
        yield from native_threads({key: sessions[key] for key in chosen}, names)
    else:
        for key in chosen:
            yield archive.get(key)


def stage_chat(detail, project, stage, state, journal):
    cid = detail.get("conversation_id") or detail["id"]
    leaf = next(iter(history(detail)), None)
    sid = stable("desktop-bridge", state["token"], cid, leaf)
    title = str(detail.get("title") or "Untitled").strip() or "Untitled"
    rows, _ = branch_rows({"id": cid}, detail, leaf, project, [], formatted=True)
    rekey_session(rows, sid)
    turns = expected(rows)
    for row in rows:
        row.setdefault("timestamp", state["created"])
    rows.append({"type": "custom-title", "sessionId": sid, "customTitle": title})
    payload = session_payload(rows)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    path = stage / f"{sid}.jsonl"
    receipt = {
        "conversation_id": cid,
        "leaf": leaf,
        "title": title,
        "turns": len(turns),
        "digest": transcript_digest(turns),
        "sha256": digest,
    }
    previous = state["receipts"].get(sid)
    if previous and previous != receipt:
        raise ValueError(
            f"Source changed for {cid}. Review the staged session before replacing it."
        )
    if path.is_symlink() or (path.exists() and (not previous or checksum(path) != digest)):
        raise ValueError(f"Preserving an existing or edited session at {path}")
    if not previous:
        state["receipts"][sid] = receipt
        write_json_file(journal, state)
    if not path.exists():
        write_text_file(path, payload)
    return path


def clean(stage, state, journal):
    removed = 0
    kept = []
    for sid, receipt in list(state["receipts"].items()):
        path = stage / f"{uuid.UUID(sid)}.jsonl"
        if path.is_symlink() or (path.exists() and checksum(path) != receipt["sha256"]):
            kept.append(str(path))
            continue
        if path.exists():
            path.unlink()
            removed += 1
        del state["receipts"][sid]
    if state["receipts"]:
        write_json_file(journal, state)
    else:
        journal.unlink(missing_ok=True)
    return {"complete": not kept, "removed": removed, "preserved": kept}


async def bridge(args, dest, native_root):
    if args.offset < 0 or (args.offset and not args.limit):
        raise ValueError("Use a nonnegative --offset with --limit")
    root = (args.bundle or (native_root if args.native else dest.bundle)).expanduser().resolve()
    key = stable("bridge", dest.name, dest.account.casefold(), str(dest.codex_home))
    work = Path.home() / ".local/share/chatgpt-extractor/bridge" / key
    stage = Path.home() / ".claude/projects" / f"continuity-bridge-{key}"
    journal = work / "bridge.json"
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (work / "bridge.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if stage.is_symlink():
            raise ValueError("Unexpected symlink at bridge destination")
        state: dict = (
            read_json(journal)
            if journal.exists()
            else {
                "token": uuid.uuid4().hex[:16],
                "created": datetime.now(UTC).isoformat(),
                "receipts": {},
            }
        )
        if args.clean:
            return clean(stage, state, journal)
        if args.verify_export:
            if not state["receipts"]:
                raise ValueError("No staged bridge receipts for this destination")
            report = compare_receipts(args.verify_export.expanduser(), state["receipts"], {})
            return {"scope": "destination_export", **report}
        project = work / "Continuity"
        project.mkdir(mode=0o700, exist_ok=True)
        paths = [
            stage_chat(detail, project, stage, state, journal)
            for detail in selection(args, root, state["token"])
        ]
        async with Desktop(home=dest.codex_home) as desktop:
            result = await desktop.call("externalAgentConfig/detect", {"includeHome": True})
        detected = {
            Path(session["path"])
            for item in result["items"]
            if item["itemType"] == "SESSIONS"
            for session in item["details"]["sessions"]
        }
        found = [path for path in paths if path in detected]
        imported = [
            path for path in paths if path not in detected and ledger_thread(path, dest.codex_home)
        ]
        return {
            "complete": len(found) + len(imported) == len(paths),
            "scope": "local_codex_discovery",
            "web_history": "unverified",
            "stage": str(stage),
            "staged": len(paths),
            "detected_by_cli": len(found),
            "already_imported_locally": len(imported),
            "undetected": [p.name for p in paths if p not in detected and p not in imported],
            "titles": [state["receipts"][path.stem]["title"] for path in paths],
            "next": (
                "For local Codex only, select the staged chats in Settings → Import → Claude Code."
                if found
                else "Check the local Codex profile. For web access use a shared project or continuity:project."
            ),
        }
