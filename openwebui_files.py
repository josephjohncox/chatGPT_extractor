"""Resolve exported message references against local files without following remote URLs."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from attachment_refs import FILE_ID, AttachmentRef, discover_references, sandbox_path
from export_config import attachment_limit
from openwebui_artifacts import (
    DOWNLOAD,
    ArtifactPlan,
    AssetFile,
    answer_parts,
    file_locator,
    repair_downloads,
)

LIBRARY = re.compile(r"https://chatgpt\.com/library\?[^\s)<>\"']+")


def references(detail):
    seen = set()
    for node_id, node in detail["mapping"].items():
        message = node.get("message") or {}
        mid = message.get("id") or node_id
        ident = detail.get("id") or detail["conversation_id"]
        refs = discover_references({"id": ident, "mapping": {node_id: node}})
        metadata = message.get("metadata") or {}
        for item in metadata.get("attachments") or []:
            if isinstance(item, dict):
                fid = item.get("file_id") or item.get("id")
                if isinstance(fid, str) and fid.startswith(("libfile_", "libfile-")):
                    refs.append(AttachmentRef("file", ident, fid, mid, str(item.get("name") or "")))
        content = json.dumps(message.get("content") or {}, ensure_ascii=False)
        for url in re.findall(r"(?:sediment|file-service)://[^\s)<>\"']+", content):
            parsed = urlsplit(url)
            for candidate in (parsed.netloc, parsed.fragment.split("#")[0]):
                if FILE_ID.fullmatch(candidate):
                    refs.append(AttachmentRef("file", ident, candidate, mid))
                    break
        for url in LIBRARY.findall(content):
            file_id = parse_qs(urlsplit(url).query).get("file_id", [""])[0]
            if file_id:
                refs.append(AttachmentRef("file", ident, file_id, mid))
        body = message.get("content") or {}
        for part in body.get("parts") or [body.get("text")]:
            if isinstance(part, dict):
                part = part.get("text")
            if not isinstance(part, str):
                continue
            components = re.findall(r"""<Link\b[^>]*?\b(?:url|href)=["']([^"']+)["']""", part)
            for url in DOWNLOAD.findall(part) + [
                value for value in components if DOWNLOAD.fullmatch("](" + value + ")")
            ]:
                locator = file_locator(url)
                if not locator:
                    continue
                if locator.startswith("/mnt/data/"):
                    path = sandbox_path(locator)
                    if path:
                        refs = [
                            r
                            for r in refs
                            if not (
                                r.kind == "sandbox"
                                and (
                                    path.startswith(r.locator + " ")
                                    or path.startswith(r.locator + ")")
                                )
                            )
                        ]
                        refs.append(AttachmentRef("sandbox", ident, path, mid, Path(path).name))
                else:
                    refs.append(AttachmentRef("file", ident, locator, mid))
        for ref in refs:
            if (node_id, ref.key) not in seen:
                seen.add((node_id, ref.key))
                yield node_id, ref


def local_files(resources, plan, args, source):
    scratch = Path(resources.enter_context(tempfile.TemporaryDirectory()))
    resolver = LocalFiles(plan, scratch, attachment_limit(os.environ))
    for directory in ("files", "assets", "attachments"):
        candidate = source / directory
        if candidate.is_dir() and not candidate.is_symlink():
            resolver.directory(candidate)
    if source.is_dir():
        resolver.export_files(source)
    for directory in args.attachment_dir:
        resolver.directory(directory.expanduser())
    for archive in args.attachment_zip:
        try:
            resolver.archive(resources.enter_context(ZipFile(archive.expanduser())))
        except BadZipFile as exc:
            raise ValueError("Invalid attachment ZIP") from exc
    return resolver


class LocalFiles:
    def __init__(self, plan: ArtifactPlan, scratch: Path, limit: int):
        self.plan = plan
        self.scratch = scratch
        self.limit = limit
        self.by_name: dict[str, set] = defaultdict(set)
        self.by_id: dict[str, set] = defaultdict(set)
        self.entries: dict = {}
        self.resolved: dict = {}
        self.paths: dict[str, Path] = {}
        self.report: list[dict] = []
        for key, entry in plan.assets.items():
            ref = entry["reference"]
            if ref["kind"] == "file":
                self.by_id[ref["locator"]].add(key)
            if ref["kind"] != "canvas" and entry.get("name"):
                self.by_name[entry["name"]].add(key)

    def index(self, source, name, aliases):
        if not isinstance(aliases, list) or not all(isinstance(v, str) and v for v in aliases):
            raise ValueError("Invalid attachment IDs")
        aliases = list(aliases)
        match = re.match(r"^(file[-_][a-zA-Z0-9]+)(?:[-_.](.*))?$", name)
        if match:
            aliases.append(match[1])
            if match[2] and "." in match[2]:
                self.by_name[match[2]].add(source)
        self.entries[source] = (name, aliases)
        for alias in aliases:
            self.by_id[alias].add(source)
        self.by_name[name].add(source)

    def export_files(self, root):
        """Find loose ChatGPT downloads in an extracted export, including nested media."""
        root = root.resolve()
        for base, directories, files in os.walk(root):
            directories[:] = [
                name
                for name in directories
                if not name.startswith(".")
                and name not in {"memories", "settings", "__MACOSX"}
                and not (Path(base) == root and name in {"files", "assets", "attachments"})
            ]
            for name in files:
                path = Path(base) / name
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                if name.startswith(("file-", "file_", "libfile_", "libfile-")):
                    self.index(path, name, [path.stem])
                    continue
                # Nested attachment folders may contain any file type. Elsewhere avoid
                # treating exported chats, account sidecars and journals as attachments.
                nested = set(path.relative_to(root).parts[:-1]) & {"files", "assets", "attachments"}
                if not nested and (
                    path.suffix.lower()
                    in {
                        ".json",
                        ".jsonl",
                        ".sqlite",
                        ".sqlite3",
                        ".db",
                        ".toml",
                        ".env",
                        ".pem",
                        ".key",
                    }
                    or name in {"chat.html", "index.html", "conversations.html"}
                    or (
                        path.suffix.lower() in {".html", ".md"}
                        and path.with_suffix(".json").exists()
                    )
                ):
                    continue
                self.index(path, name, [])

    def directory(self, root):
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Expected a local attachment directory")
        root = root.resolve()
        manifest = root / "attachment-ids.json"
        ids = (
            json.loads(manifest.read_text())
            if manifest.is_file() and not manifest.is_symlink()
            else {}
        )
        if not isinstance(ids, dict):
            raise ValueError("Invalid attachment ID map")
        for path in root.rglob("*"):
            if path.is_symlink() or not path.is_file() or path == manifest:
                continue
            if any(p.startswith(".") for p in path.relative_to(root).parts):
                continue
            if path.resolve().is_relative_to(root):
                self.index(path, path.name, ids.get(path.name, []))

    def archive(self, archive: ZipFile):
        ids = {}
        if "attachment-ids.json" in archive.namelist():
            if archive.getinfo("attachment-ids.json").file_size > 8 * 1024**2:
                raise ValueError("Oversized attachment ID map")
            ids = json.loads(archive.read("attachment-ids.json"))
            if not isinstance(ids, dict):
                raise ValueError("Invalid attachment ID map")
        for info in archive.infolist():
            path = Path(info.filename)
            if info.is_dir() or info.flag_bits & 1 or path.name == "attachment-ids.json":
                continue
            if (
                path.is_absolute()
                or "\\" in info.filename
                or any(p.startswith(".") for p in path.parts)
            ):
                continue
            self.index((archive, info), path.name, ids.get(path.name, []))

    def materialize(self, source):
        if isinstance(source, str):
            return source
        if source in self.resolved:
            return self.resolved[source]
        name, aliases = self.entries[source]
        if isinstance(source, Path):
            target = source
            if target.is_symlink() or target.stat().st_size > self.limit:
                raise ValueError("Unsafe or oversized local attachment")
        else:
            archive, info = source
            if info.file_size > self.limit:
                raise ValueError("Oversized ZIP attachment")
            target = self.scratch / str(len(self.resolved))
            with archive.open(info) as src, target.open("xb") as dest:
                shutil.copyfileobj(src, dest)
        with target.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        key = hashlib.sha256(json.dumps(["recovered", name, digest, aliases]).encode()).hexdigest()
        if key not in self.plan.assets:
            ref = dict(kind="recovered", name=name, file_ids=aliases)
            self.plan.assets[key] = dict(name=name, reference=ref, outcome="saved", sha256=digest)
            self.plan.files.append(
                AssetFile(
                    key + ":file",
                    target,
                    name,
                    target.stat().st_size,
                    digest,
                    dict(
                        chatgpt_asset_id=key,
                        chatgpt_reference=ref,
                        outcome="saved",
                        artifact_part="file",
                    ),
                )
            )
        self.paths[key] = target
        self.resolved[source] = key
        return key

    def audit_links(self, ident, chat):
        # Check the visible projection with the same rewriting logic used for server URLs.
        messages = {node: dict(message) for node, message in chat["history"]["messages"].items()}
        grouped = defaultdict(list)
        for node, message in messages.items():
            for source in message.get("chatgpt_source_node_ids", []):
                grouped[source].append(node)
        links = []
        for key in self.plan.conversations.get(ident, []):
            entry = self.plan.assets[key]
            links.append(
                dict(
                    reference=entry["reference"],
                    name=entry.get("name"),
                    bindings=self.plan.bindings.get((ident, key), []),
                    url=f"https://preview.invalid/{key}",
                )
            )
        repair_downloads(messages, links, grouped)
        for node, message in messages.items():
            _, answer = answer_parts(message)
            for url in DOWNLOAD.findall(answer):
                self.report.append(
                    dict(
                        conversation=ident,
                        message=node,
                        name=file_locator(url),
                        status="unresolved_link",
                        asset=None,
                    )
                )

    def resolve(self, ident, detail, *, skip=()):
        linked = self.plan.conversations.setdefault(ident, [])
        known = set(linked)
        refs = list(references(detail))
        names = defaultdict(set)
        for _, ref in refs:
            if ref.kind == "file" and ref.name:
                names[ref.locator].add(ref.name)
        # Bind a later sandbox link to a file identified by metadata elsewhere in this
        # conversation, even when the exported binary has an opaque ID as its name.
        named_ids = defaultdict(set)
        for locator, labels in names.items():
            for label in labels:
                named_ids[unquote(label)].update(self.by_id.get(locator, set()))
        for node, ref in refs:
            if ref.key in skip:
                continue
            if ref.kind not in {"file", "sandbox"}:
                if ref.reason != "unrecognized_attachment_id":
                    self.report.append(
                        dict(
                            conversation=ident,
                            message=ref.message_id,
                            name=ref.reason,
                            status="unsupported",
                            asset=None,
                        )
                    )
                continue
            matches = self.by_id.get(ref.locator, set()) if ref.kind == "file" else set()
            name = ref.name
            if not name and len(names[ref.locator]) == 1:
                name = next(iter(names[ref.locator]))
            if not name and Path(ref.locator).suffix:
                name = Path(ref.locator).name
            if not matches and name and ref.kind == "sandbox":
                matches = named_ids.get(unquote(name), set())
            if not matches and name:
                matches = {
                    m
                    for m in self.by_name.get(unquote(name), set())
                    if not isinstance(m, str) or m in known
                }
            if ref.key in known:
                matches = {ref.key}
            elif known.intersection(matches):
                matches = known.intersection(matches)
            key = self.materialize(next(iter(matches))) if len(matches) == 1 else None
            if key:
                self.plan.bindings.setdefault((ident, key), []).append(
                    dict(node=node, locator=ref.locator)
                )
            if key and key not in linked:
                linked.append(key)
            self.report.append(
                dict(
                    conversation=ident,
                    message=ref.message_id,
                    name=ref.name or ref.locator,
                    status="matched" if key else "ambiguous" if matches else "missing",
                    asset=key,
                )
            )
