"""Check imported transcript prefixes against an independently supplied destination export."""

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from chatgpt_exporter import load_archive
from continuity_archive import Archive, history, lineage, records
from continuity_desktop import migration_key, transcript_digest
from openwebui_import import read_json, render_content


def visible_transcript(detail, leaf):
    turns = []
    for node in lineage(detail["mapping"], leaf):
        msg = detail["mapping"][node].get("message") or {}
        role = (msg.get("author") or {}).get("role")
        if role not in {"user", "assistant"} or (msg.get("metadata") or {}).get(
            "is_visually_hidden_from_conversation"
        ):
            continue
        content = msg.get("content") or {}
        parts = content.get("parts")
        # Preserve text-part boundaries as in the archive renderer; a file or
        # transformed non-text item cannot establish an exact transcript match.
        if isinstance(parts, list) and all(isinstance(p, str) for p in parts):
            text = render_content(content, "source")
        elif parts is None and isinstance(content.get("text"), str):
            text = content["text"]
        else:
            text = None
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
    native_ids = journal["threads"]
    if not all(isinstance(cid, str) and cid for cid in native_ids.values()) or len(
        set(native_ids.values())
    ) != len(receipts):
        raise ValueError("Import receipts must refer to distinct desktop threads")
    return compare_receipts(source, receipts, native_ids)


def verify_web_copy(bundle, source, conversation_id=None):
    """Compare active source transcripts independently of any local import journal."""
    archive = Archive(bundle)
    archive.verify()
    source_ids = [item["id"] for item in archive.plan["conversations"]]
    selected = source_ids if conversation_id is None else [conversation_id]
    receipts = {}
    for cid in selected:
        detail = archive.get(cid)
        leaf = detail.get("current_node") or next(iter(history(detail)), None)
        turns = visible_transcript(detail, leaf)
        comparable = all(text is not None for _, text in turns) and all(
            any(role == expected and text.strip() for role, text in turns)
            for expected in ("user", "assistant")
        )
        receipts[cid] = {
            "conversation_id": cid,
            "leaf": leaf,
            "turns": len(turns),
            "digest": transcript_digest(turns) if comparable else None,
        }
    if not receipts:
        raise ValueError("No conversations in the source bundle")
    result = compare_receipts(source, receipts, {}, original_ids=set(source_ids))
    result["summary"] = dict(Counter(check["status"] for check in result["checks"]))
    return result


def matching_prefixes(turns, lengths):
    """Incrementally hash the same JSON arrays as transcript_digest for each requested length."""
    digest = hashlib.sha256(b"[")
    for n, turn in enumerate(turns, 1):
        if turn[1] is None:
            break
        if n > 1:
            digest.update(b",")
        digest.update(json.dumps(turn, ensure_ascii=False, separators=(",", ":")).encode())
        if n in lengths:
            prefix = digest.copy()
            prefix.update(b"]")
            yield prefix.hexdigest()


def compare_receipts(source, receipts, native_ids, *, original_ids=None):
    """Compare an independent export, including GUI imports without local thread IDs."""
    owners = {cid: sid for sid, cid in native_ids.items()}
    seen = set()
    by_title = defaultdict(list)
    by_digest = defaultdict(list)
    lengths = set()
    for sid, r in receipts.items():
        if original_ids is None:
            by_title[r["title"]].append((sid, r))
        elif r["digest"] is not None:
            by_digest[r["digest"]].append(sid)
            lengths.add(r["turns"])
    found: dict[str, set[str]] = defaultdict(set)
    source = Path(source)
    details = (item for _, item in records(source)) if source.is_dir() else load_archive(source)
    for detail in details:
        cid = detail.get("conversation_id") or detail.get("id")
        if not isinstance(cid, str) or not cid:
            raise ValueError("Destination conversation lacks an ID")
        if cid in seen:
            raise ValueError("Duplicate destination conversation ID")
        seen.add(cid)
        if original_ids is not None:
            # Originals retained in a shared project cannot establish a distinct copy.
            if cid not in original_ids and lengths:
                for leaf in history(detail):
                    for digest in matching_prefixes(visible_transcript(detail, leaf), lengths):
                        for sid in by_digest.get(digest, []):
                            found[sid].add(cid)
            continue
        candidates = by_title.get(detail.get("title"), [])
        if cid in owners:
            candidates = [(sid, r) for sid, r in candidates if sid == owners[cid]]
        if not candidates:
            continue
        # A continuation can switch the selected branch. Search each terminal lineage.
        for leaf in history(detail):
            turns = visible_transcript(detail, leaf)
            for sid, r in candidates:
                n = r["turns"]
                if len(turns) >= n and transcript_digest(turns[:n]) == r["digest"]:
                    found[sid].add(cid)
    # When a journaled ID is present its own content must verify. A matching
    # copy under another ID cannot substitute for a changed or renamed thread.
    for sid, cid in native_ids.items():
        if cid in seen:
            found[sid].intersection_update({cid})
    claimants = defaultdict(set)
    for sid, identifiers in found.items():
        for cid in identifiers:
            claimants[cid].add(sid)
    checks = []
    for sid, r in receipts.items():
        matches = sorted(found[sid])
        native_seen = native_ids.get(sid) in seen
        status = "changed" if native_seen else "missing"
        if r["digest"] is None:
            status = "manual_review"
        elif matches:
            status = (
                "verified" if len(matches) == 1 and len(claimants[matches[0]]) == 1 else "ambiguous"
            )
        checks.append(
            {
                "conversation_id": r["conversation_id"],
                "leaf": r["leaf"],
                "status": status,
                "destination_ids": matches or ([native_ids[sid]] if native_seen else []),
                "matched_by": ("thread_id" if native_seen else "transcript")
                if status == "verified"
                else None,
            }
        )
    return {"complete": all(c["status"] == "verified" for c in checks), "checks": checks}
