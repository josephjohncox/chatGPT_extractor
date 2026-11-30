"""Check imported transcript prefixes against an independently supplied destination export."""

from collections import defaultdict
from pathlib import Path

from chatgpt_exporter import load_archive
from continuity_archive import history, lineage, records
from continuity_desktop import migration_key, transcript_digest
from openwebui_import import read_json


def visible_transcript(detail, leaf):
    turns = []
    for node in lineage(detail["mapping"], leaf):
        msg = detail["mapping"][node].get("message") or {}
        role = (msg.get("author") or {}).get("role")
        if role not in {"user", "assistant"} or (msg.get("metadata") or {}).get(
            "is_visually_hidden_from_conversation"
        ):
            continue
        parts = (msg.get("content") or {}).get("parts")
        text = (
            "".join(parts)
            if isinstance(parts, list) and all(isinstance(p, str) for p in parts)
            else None
        )
        turns.append((role, text))
    return turns


def verify_destination(bundle, source, email, *, home=None):
    root = Path(bundle).resolve()
    journal = read_json(
        root / "desktop" / migration_key(root, email.casefold(), home) / "journal.json"
    )
    receipts = journal.get("receipts", {})
    if not receipts or receipts.keys() != journal["threads"].keys():
        raise ValueError("Missing import receipts. Rerun apply on the original profile first.")
    by_title = defaultdict(list)
    for sid, r in receipts.items():
        by_title[r["title"]].append((sid, r))
    found: dict[str, set[str]] = defaultdict(set)
    source = Path(source)
    details = (item for _, item in records(source)) if source.is_dir() else load_archive(source)
    for detail in details:
        candidates = by_title.get(detail.get("title"), [])
        if not candidates:
            continue
        cid = detail.get("conversation_id") or detail.get("id")
        if not isinstance(cid, str) or not cid:
            raise ValueError("Destination conversation lacks an ID")
        # A continuation can switch the selected branch. Search each terminal lineage.
        for leaf in history(detail):
            turns = visible_transcript(detail, leaf)
            for sid, r in candidates:
                n = r["turns"]
                if len(turns) >= n and transcript_digest(turns[:n]) == r["digest"]:
                    found[sid].add(cid)
    owners = defaultdict(set)
    for sid, identifiers in found.items():
        for cid in identifiers:
            owners[cid].add(sid)
    checks = []
    for sid, r in receipts.items():
        matches = sorted(found[sid])
        status = "missing"
        if matches:
            status = (
                "verified" if len(matches) == 1 and len(owners[matches[0]]) == 1 else "ambiguous"
            )
        checks.append(
            {
                "conversation_id": r["conversation_id"],
                "leaf": r["leaf"],
                "status": status,
                "destination_ids": matches,
            }
        )
    return {"complete": all(c["status"] == "verified" for c in checks), "checks": checks}
