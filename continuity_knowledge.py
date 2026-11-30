"""Provenance-bearing evidence for historical questions. No external model calls."""

import re

from openwebui_import import timestamp

LABELS = {
    "decision": re.compile(r"\b(?:we decided|we agreed|decision(?=:)|i decided|we chose)\b", re.I),
    "preference": re.compile(r"\b(?:i prefer|my preference|i would rather|i like)\b", re.I),
    "open_thread": re.compile(r"\b(?:open question|still unresolved|follow up|to do|todo)\b", re.I),
    "reading": re.compile(
        r"\b(?:reading list|i read|i['’]m reading|book by|books to read)\b", re.I
    ),
}


def evidence(db, cid, node, msg, project):
    if (msg.get("author") or {}).get("role") != "user" or (msg.get("metadata") or {}).get(
        "is_visually_hidden_from_conversation"
    ):
        return
    content = msg.get("content") or {}
    if content.get("content_type") not in (None, "text", "multimodal_text"):
        return
    # Only literal prose from the user can be evidence. The full raw message,
    # including attachment metadata, remains accessible through the archive.
    parts = content.get("parts")
    if isinstance(parts, list):
        text = "\n\n".join(part for part in parts if isinstance(part, str))
    elif isinstance(content.get("text"), str):
        text = content["text"]
    else:
        return
    fence = None
    for passage in text.splitlines():
        stripped = passage.lstrip()
        if fence is not None:
            if stripped.rstrip().startswith(fence) and set(stripped.rstrip()) == {fence[0]}:
                fence = None
            continue
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if marker:
            fence = marker[1]
            continue
        if stripped.startswith(">") or passage.startswith(("    ", "\t")):
            continue
        for kind, pattern in LABELS.items():
            if pattern.search(passage):
                db.execute(
                    "INSERT INTO evidence VALUES (?,?,?,?,?,?)",
                    (kind, cid, node, project, timestamp(msg.get("create_time")), passage),
                )


def lookup(archive, *, kind=None, topic=None, project=None, at=None):
    terms = []
    params = []
    if kind:
        terms.append("kind=?")
        params.append(kind)
    if project:
        terms.append("project=?")
        params.append(project)
    if topic:
        terms.append("instr(lower(passage),lower(?))>0")
        params.append(topic)
    if at is not None:
        terms.append("observed<=?")
        params.append(timestamp(at))
    where = " WHERE " + " AND ".join(terms) if terms else ""
    rows = archive.query(
        "SELECT kind,cid,node,project,observed,passage FROM evidence"
        + where
        + " ORDER BY observed DESC,rowid DESC LIMIT 100",
        tuple(params),
    )
    return [
        dict(kind=k, conversation_id=c, node_id=n, project=p, observed_at=o, passage=t)
        for k, c, n, p, o, t in rows
    ]
