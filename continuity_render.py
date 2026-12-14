"""Portable Desktop presentation of archived ChatGPT assistant messages."""

import hashlib
import re
from textwrap import dedent
from urllib.parse import quote, urlsplit

from export_io import write_text_file
from openwebui_citations import MARKER, RAW_MARKER, RAW_REF, text_value
from openwebui_layouts import markdown, render_layouts, safe_svg


def render_message(text, sources, project):
    def citation(ident):
        entry = sources.get(ident)
        if not entry:
            return f"*(source unavailable: {ident})*"
        url = entry["url"]
        label = text_value(entry.get("title")) or urlsplit(url).hostname or "Source"
        label = re.sub(r"([\\`*_{\[\]<>}])", r"\\\1", " ".join(label.split()))
        return f"[{label}](<{quote(url, safe=':/?&=#%+@,;~')}>)"

    def prose(value):
        return RAW_MARKER.sub(
            lambda match: " ".join(citation(key) for key in RAW_REF.findall(match[1])), value
        )

    def render(node):
        if node.tag == "svg":
            svg = safe_svg(node).replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
            path = project / "figures" / (hashlib.sha256(svg.encode()).hexdigest() + ".svg")
            write_text_file(path, svg)
            target = quote(str(path.resolve()), safe="/:")
            return f"![Diagram](<{target}>)\n\n[Open diagram](<{target}>)"
        if node.tag in {"card", "row"}:
            parts = [dedent(c).strip() if isinstance(c, str) else render(c) for c in node.children]
            return (" · " if node.tag == "row" else "\n\n").join(filter(None, parts))
        return MARKER.sub(
            lambda m: " ".join(citation(key.strip()) for key in m[1].split(",")), markdown(node)
        )

    return render_layouts(text, render_node=render, render_text=prose)
