"""Map ChatGPT's exported search IDs to Open WebUI source-backed rich citations."""

import json
import re
from copy import deepcopy
from urllib.parse import urlsplit

MARKER = re.compile(r"\*\(citation: ([A-Za-z0-9_.:, -]+)\)\*")
GENUI = re.compile(r"genui(\{[^]{1,8192}\})")
RAW_MARKER = re.compile(r"cite((?:turn\d+[A-Za-z_]+\d+)+)")
RAW_REF = re.compile(r"(turn\d+[A-Za-z_]+\d+)")
REF = re.compile(r"^turn(\d+)([A-Za-z_]+)(\d+)$")


def source_id(entry: dict) -> str | None:
    ref = entry.get("ref_id")
    if isinstance(ref, str) and REF.fullmatch(ref):
        return ref
    if not isinstance(ref, dict):
        return None
    turn, kind, index = ref.get("turn_index"), ref.get("ref_type"), ref.get("ref_index")
    if isinstance(turn, int) and isinstance(kind, str) and isinstance(index, int):
        return f"turn{turn}{kind}{index}"
    return None


def valid_url(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def source_index(metadata: dict) -> dict[str, dict]:
    groups = metadata.get("search_result_groups") if isinstance(metadata, dict) else None
    index: dict[str, dict] = {}
    groups = groups if isinstance(groups, list) else []
    for group in groups:
        entries = group.get("entries") if isinstance(group, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            ident = source_id(entry)
            url = entry.get("url")
            if ident and isinstance(url, str) and valid_url(url):
                index.setdefault(ident, entry)
    references = metadata.get("content_references") if isinstance(metadata, dict) else None
    if isinstance(references, list):
        for group in references:
            if not isinstance(group, dict):
                continue
            identifiers = re.findall(
                r"\bturn\d+[A-Za-z_]+\d+\b", text_value(group.get("matched_text"))
            )
            items = group.get("items")
            if not identifiers or not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                ident = source_id(item)
                url = text_value(item.get("url"))
                if not valid_url(url):
                    continue
                if ident:
                    index.setdefault(ident, item)
                elif len(items) == 1 or len(identifiers) == 1:
                    for key in identifiers:
                        index.setdefault(key, item)
    return index


def text_value(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def source_entry(ident: str, entry: dict) -> dict:
    url = str(entry["url"])
    name = text_value(entry.get("title")) or url
    document = text_value(entry.get("snippet")) or name
    return {
        "source": {"id": ident, "name": name, "url": url},
        "document": [document],
        "metadata": [{"source": url, "name": name, "external": True, "chatgpt_ref_id": ident}],
        "distances": [],
    }


def enrich_citations(content: str, metadata: dict, existing_sources=None) -> tuple[str, list]:
    """Replace only resolvable archival markers with numbered citation tokens."""
    available = source_index(metadata)

    def genui(match):
        try:
            payload = json.loads(match[1])
        except (ValueError, RecursionError):
            return match[0]
        citation = payload.get("citation") if isinstance(payload, dict) else None
        if not isinstance(citation, dict):
            return match[0]
        refs = citation.get("refs", [citation.get("ref")])
        if (
            not isinstance(refs, list)
            or not refs
            or not all(isinstance(ref, str) and REF.fullmatch(ref) for ref in refs)
        ):
            return match[0]
        resolved = [ref for ref in refs if ref in available]
        if not resolved:
            return "*(source unavailable)*"
        return "*(citation: " + ", ".join(resolved) + ")*"

    content = GENUI.sub(genui, content)
    content = RAW_MARKER.sub(
        lambda match: "*(citation: " + ", ".join(RAW_REF.findall(match.group(1))) + ")*", content
    )
    sources = deepcopy(existing_sources) if isinstance(existing_sources, list) else []
    known = {
        (item.get("source") or {}).get("id")
        for item in sources
        if isinstance(item, dict) and isinstance(item.get("source"), dict)
    }
    numbering = [item for item in sources if isinstance(item, dict)]

    def replace(match):
        refs = [value.strip() for value in match.group(1).split(",")]
        resolved = [ref for ref in refs if ref in available]
        if not resolved:
            return match.group(0)
        labels = []
        for ref in resolved:
            if ref not in known:
                sources.append(source_entry(ref, available[ref]))
                known.add(ref)
                numbering.append(sources[-1])
            labels.append(
                str(
                    next(
                        i
                        for i, item in enumerate(numbering, 1)
                        if (item.get("source") or {}).get("id") == ref
                    )
                )
            )
        unresolved = [ref for ref in refs if ref not in available]
        citation = "[" + ",".join(labels) + "]"
        if unresolved:
            citation += " *(citation: " + ", ".join(unresolved) + ")*"
        return citation

    return MARKER.sub(replace, content), sources
