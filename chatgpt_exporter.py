#!/usr/bin/env python3
"""Export/import ChatGPT conversations and build offline chat/project webpages."""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from archive_backup import pack_directory, unpack_directory
from attachments import AttachmentManager
from chatgpt_client import ChatGPTClient, ExportError, HTTPError, RetryStopped
from conversation_format import (
    conversation_to_markdown,
)
from conversation_format import (
    extract_messages as extract_messages,
)
from conversation_format import (
    parse_timestamp as parse_timestamp,
)
from conversation_format import (
    sanitize_filename as sanitize_filename,
)
from export_config import Config, ConfigError, boolean, normalize_project_id, output_directory
from export_io import decode_json, write_text_file
from export_io import write_json_file as write_json_file
from local_index import build_index
from progress_report import NO_PROGRESS, ProgressReporter, human_bytes


def export_auxiliary_data(
    client: ChatGPTClient, token: str, root: Path, *, progress: ProgressReporter | None = None
) -> bool:
    """Snapshot optional endpoints with per-endpoint progress and interruption-safe status."""
    report = progress if progress is not None else client.progress
    endpoints = {
        "memories/memories.json": ("memories", {"include_memory_entries": "true"}),
        "settings/custom_instructions.json": ("user_system_messages", None),
        "settings/settings.json": ("settings/user", None),
        "settings/beta_features.json": ("settings/beta_features", None),
        "settings/models.json": ("models", None),
        "settings/account.json": ("accounts/check/v4-2023-04-27", None),
        "settings/codex_usage.json": ("codex/usage", None),
        "settings/compliance.json": ("compliance", None),
    }
    statuses: dict[str, dict[str, Any]] = {
        filename: {"available": False, "attempted": False, "outcome": "not_attempted"}
        for filename in endpoints
    }
    status_path = safe_output_path(root, "auxiliary-status.json")
    write_json_file(status_path, statuses)

    def summary() -> str:
        counts = {
            name: sum(item["outcome"] == name for item in statuses.values())
            for name in (
                "saved",
                "unavailable",
                "failed",
                "interrupted",
                "in_progress",
                "not_attempted",
            )
        }
        return "; ".join(f"{name}={count}" for name, count in counts.items())

    try:
        with report.stage("Auxiliary snapshots", total=len(endpoints)) as work:
            for i, (filename, (endpoint, params)) in enumerate(endpoints.items(), 1):
                fatal: ExportError | None = None
                statuses[filename] = {
                    "available": False,
                    "attempted": True,
                    "outcome": "in_progress",
                }
                write_json_file(status_path, statuses)
                work.update(detail=f"{i}/{len(endpoints)}: {endpoint}; {summary()}", force=True)
                try:
                    if endpoint == "memories":
                        from account_export import MEMORY_KEYS, collection
                        payload, _ = collection(client, token, endpoint, MEMORY_KEYS, params)
                    else:
                        payload = client.json(endpoint, token, params=params, label=endpoint)
                    target = safe_output_path(root, filename)
                    write_json_file(target, payload)
                    statuses[filename] = {
                        "status": 200,
                        "available": True,
                        "attempted": True,
                        "outcome": "saved",
                    }
                    report.notice(
                        f"Auxiliary {endpoint}: saved {human_bytes(target.stat().st_size)}"
                    )
                except HTTPError as exc:
                    outcome = (
                        "unavailable"
                        if exc.status in {403, 404, 405} and not exc.browser_challenge
                        else "failed"
                    )
                    statuses[filename] = {
                        "status": exc.status,
                        "available": False,
                        "attempted": True,
                        "outcome": outcome,
                    }
                    report.warning(
                        f"Auxiliary {endpoint}: {outcome} (HTTP {exc.status}); earlier snapshot retained"
                    )
                    if isinstance(exc, RetryStopped) or exc.status == 401 or exc.browser_challenge:
                        fatal = exc
                except ExportError as exc:
                    statuses[filename] = {
                        "available": False,
                        "attempted": True,
                        "outcome": "failed",
                        "error": str(exc),
                    }
                    report.warning(
                        f"Auxiliary {endpoint}: failed; response/request details withheld; earlier snapshot retained"
                    )
                except KeyboardInterrupt:
                    statuses[filename] = {
                        "available": False,
                        "attempted": True,
                        "outcome": "interrupted",
                    }
                    work.update(detail=summary(), force=True)
                    raise
                except OSError:
                    statuses[filename] = {
                        "available": False,
                        "attempted": True,
                        "outcome": "failed",
                        "error": "Local snapshot write failed (details withheld)",
                    }
                    work.update(detail=summary(), force=True)
                    raise
                write_json_file(status_path, statuses)
                work.advance(detail=summary(), force=True)
                if fatal is not None:
                    work.finish(summary(), state="stopped")
                    raise fatal
            work.finish(
                summary(),
                state="warnings"
                if any(not item["available"] for item in statuses.values())
                else "done",
            )
    finally:
        # Entries never reached remain explicitly not_attempted instead of reusing stale status.
        for item in statuses.values():
            if item["outcome"] == "in_progress":
                item["outcome"] = "interrupted"
        write_json_file(status_path, statuses)
        report.notice("Auxiliary summary: " + summary())
    unavailable = sum(not item["available"] for item in statuses.values())
    report.result(
        f"Auxiliary snapshots: {len(statuses) - unavailable} available, {unavailable} unavailable (see auxiliary-status.json)"
    )

    return statuses["memories/memories.json"]["available"]


def project_metadata(meta: dict) -> dict[str, str]:
    raw = (
        meta.get("_project_id")
        or meta.get("project_id")
        or meta.get("gizmo_id")
        or meta.get("conversation_template_id")
    )
    if not isinstance(raw, str) or not raw.startswith("g-p-"):
        return {}
    ident = normalize_project_id(raw)
    return {"project_id": ident, "project_name": str(meta.get("_folder_name") or ident)}


def project_folder(meta: dict) -> str:
    project = project_metadata(meta)
    if not project:
        return "_Uncategorized"
    suffix = hashlib.sha256(project["project_id"].encode()).hexdigest()[:12]
    return f"{sanitize_filename(project['project_name'])}--{suffix}"


def safe_output_path(root: Path, relative: str) -> Path:
    path = root / relative
    if not path.resolve().is_relative_to(root.resolve()):
        raise ExportError("Output path escapes the export directory (check names or symlinks)")
    return path


def export_conversations(
    metadata: list[dict],
    fetch_detail: Any,
    config: Config,
    *,
    refresh: bool = False,
    progress: ProgressReporter | None = None,
    assets: AttachmentManager | None = None,
) -> int:
    report = progress if progress is not None else NO_PROGRESS
    unique: dict[str, dict] = {}
    for meta in metadata:
        ident = meta.get("id") or meta.get("conversation_id")
        if not isinstance(ident, str) or not ident:
            raise ExportError("Conversation without an ID cannot be exported safely")
        unique.setdefault(ident, meta)
    if len(metadata) != len(unique):
        report.notice(f"Export inventory: {len(metadata) - len(unique)} duplicate entries removed")
    root = config.output_dir
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    index_path = safe_output_path(root, ".export-index.json")
    index = decode_json(index_path.read_text()) if index_path.exists() else {}
    if not isinstance(index, dict) or not all(isinstance(entry, dict) for entry in index.values()):
        raise ExportError("Invalid export index; move .export-index.json aside to rebuild")
    saved = skipped = failed = written = 0

    def summary() -> str:
        pending = len(unique) - saved - skipped - failed
        return f"saved={saved}; skipped={skipped}; failed={failed}; pending={pending}; written={human_bytes(written)}"

    with report.stage(
        "Export conversations",
        total=len(unique),
        detail=f"format={config.output_format}; refresh={refresh}",
    ) as work:
        try:
            for position, (ident, meta) in enumerate(unique.items(), 1):
                work.update(detail=f"checking {position}/{len(unique)}; {summary()}")
                suffix = hashlib.sha256(ident.encode()).hexdigest()[:32]
                extension = "json" if config.output_format == "json" else "md"
                relative = f"{project_folder(meta)}/{sanitize_filename(str(meta.get('title') or 'Untitled'))}--{suffix}.{extension}"
                path = safe_output_path(root, relative)
                key = f"{config.output_format}:{ident}"
                previous = index.get(key, {})
                updated = meta.get("update_time")
                if (
                    not refresh
                    and updated is not None
                    and previous.get("update_time") == updated
                    and previous.get("path") == relative
                    and path.is_file()
                    and previous.get("sha256") == hashlib.sha256(path.read_bytes()).hexdigest()
                ):
                    project = project_metadata(meta)
                    if project and any(previous.get(k) != v for k, v in project.items()):
                        previous.update(project)
                        write_json_file(index_path, index)
                    skipped += 1
                    work.advance(detail="unchanged; " + summary())
                    if assets is not None:
                        if config.output_format == "json":
                            assets.process(
                                decode_json(path.read_text(encoding="utf-8")),
                                {**meta, "_attachment_source": relative},
                            )
                        elif not assets.conversation_complete(ident, updated):
                            assets.process(
                                fetch_detail(ident), {**meta, "_attachment_source": relative}
                            )
                    continue
                try:
                    work.update(detail=f"fetching {position}/{len(unique)}; {summary()}")
                    detail = fetch_detail(ident)
                    fetched_at = datetime.now(UTC).isoformat()
                    if not isinstance(detail, dict) or not detail:
                        raise ExportError("Conversation detail is empty or not an object")
                    detail_id = detail.get("id") or detail.get("conversation_id")
                    if detail_id and detail_id != ident:
                        raise ExportError("Conversation detail ID does not match its listing")
                    if not detail_id:
                        detail = dict(detail, conversation_id=ident)
                    work.update(detail=f"rendering/writing {position}/{len(unique)}; {summary()}")
                    text = (
                        json.dumps(detail, indent=2, ensure_ascii=False) + "\n"
                        if config.output_format == "json"
                        else conversation_to_markdown({**detail, **meta}, extract_messages(detail))
                    )
                    write_text_file(path, text)
                except RetryStopped:
                    failed += 1
                    work.advance(detail="retry policy stopped the run; " + summary(), force=True)
                    raise
                except HTTPError as exc:
                    if exc.status in {401, 403}:
                        failed += 1
                        work.advance(detail="access stopped; " + summary(), force=True)
                        report.notice(
                            "Authentication/access stopped the export; already saved files and checkpoints are retained"
                        )
                        raise
                    report.error(f"Conversation export failed: {exc}")
                    failed += 1
                    work.advance(detail=summary(), force=True)
                    continue
                except ExportError as exc:
                    report.error(f"Conversation export failed: {exc}")
                    failed += 1
                    work.advance(detail=summary(), force=True)
                    continue
                except (OSError, ValueError, TypeError, KeyError):
                    failed += 1
                    work.advance(detail="render/write failed; " + summary(), force=True)
                    raise
                try:
                    content = path.read_bytes()
                    index[key] = {
                        **project_metadata(meta),
                        "path": relative,
                        "update_time": updated,
                        "detail_update_time": detail.get("update_time"),
                        "current_node": detail.get("current_node"),
                        "fetched_at": fetched_at,
                        "sha256": hashlib.sha256(content).hexdigest(),
                    }
                    write_json_file(index_path, index)
                except (OSError, ValueError, TypeError):
                    failed += 1
                    work.advance(detail="checkpoint failed; " + summary(), force=True)
                    raise
                saved += 1
                written += len(content)
                work.advance(detail=summary())
                if assets is not None:
                    assets.process(detail, {**meta, "_attachment_source": relative})
            work.finish(summary(), state="partial" if failed else "done")
        finally:
            report.notice("Conversation summary: " + summary())
    report.result(
        f"Saved: {saved}; unchanged: {skipped}; failed: {failed}; output: {root.resolve()}"
    )
    return 1 if failed else 0


def load_archive(path: Path) -> list[dict]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            members = [
                entry
                for entry in archive.infolist()
                if re.fullmatch(r"conversations(?:[-_]\d+)?\.json", Path(entry.filename).name)
            ]
            names = [Path(entry.filename) for entry in members]
            if (
                not names
                or len({p.parent for p in names}) != 1
                or len(set(names)) != len(names)
                or (len(names) > 1 and any(p.name == "conversations.json" for p in names))
            ):
                raise ExportError(
                    "ZIP must contain one unambiguous conversation file or numbered set"
                )
            conversations = []
            for entry in sorted(members, key=lambda item: item.filename):
                if entry.file_size > 512 * 1024 * 1024 or entry.flag_bits & 1:
                    raise ExportError("Conversation file exceeds 512 MiB or is encrypted")
                conversations.extend(archive_records(decode_json(archive.read(entry))))
            return conversations
    return archive_records(decode_json(path.read_text(encoding="utf-8")))


def archive_records(data) -> list[dict]:
    if isinstance(data, dict):
        data = data.get("conversations", [data] if "mapping" in data else None)
    if not isinstance(data, list) or not all(
        isinstance(item, dict) and isinstance(item.get("mapping"), dict) for item in data
    ):
        raise ExportError(
            "Expected conversations.json containing conversations with message mappings"
        )
    return data


def generate_local_index(directory: Path, *, progress: ProgressReporter | None = None) -> int:
    report = progress if progress is not None else NO_PROGRESS
    result = build_index(directory, progress=report)
    report.result(
        f"Local index: {result.chats} chats; {result.projects} folders; {len(result.warnings)} warnings; {result.ignored} non-chat JSON files ignored"
    )
    report.result(f"Open: {result.path}")
    return int(bool(result.warnings))


def run_command(args: argparse.Namespace, report: ProgressReporter) -> int:
    from dataclasses import replace

    if args.command in {"zip", "unzip"}:
        default = output_directory(os.environ.get("CHATGPT_OUTPUT_DIR", "chatgpt_export"))
        if args.command == "zip":
            source = (args.archive or default).expanduser().absolute()
            target = args.output or source.with_name(source.name + ".zip")
            count = pack_directory(source, target, overwrite=args.overwrite, progress=report)
            report.result(
                f"ZIP backup: {count} entries; {target.expanduser().absolute()}; source directory retained"
            )
        else:
            source = (
                (args.archive or default.with_name(default.name + ".zip")).expanduser().absolute()
            )
            target = args.output or source.with_name(source.stem + "_restored")
            count = unpack_directory(
                source, target, max_bytes=args.max_unpacked_gib * 1024**3, progress=report
            )
            report.result(
                f"ZIP restored: {count} entries; {target.expanduser().absolute()}; input ZIP retained"
            )
        return 0
    if args.command == "index":
        report.notice("Index mode: existing local files only; no authentication or API calls")
        directory = (
            args.archive
            or args.output
            or output_directory(os.environ.get("CHATGPT_OUTPUT_DIR", "chatgpt_export"))
        )
        return generate_local_index(directory, progress=report)
    environment = dict(os.environ)
    if args.command == "import":
        # Offline import must not depend on valid or expired live credentials.
        auth_keys = {
            "CHATGPT_ACCESS_TOKEN",
            "CHATGPT_SESSION_TOKEN",
            "CHATGPT_SESSION_TOKEN_0",
            "CHATGPT_SESSION_TOKEN_1",
            "CHATGPT_WORKSPACE_ID",
            "CHATGPT_USER_AGENT",
        }
        environment = {key: value for key, value in os.environ.items() if key not in auth_keys}
    config = Config.from_env(environment)
    config = replace(
        config,
        output_format=args.format or config.output_format,
        build_index=config.build_index if args.index is None else args.index,
        output_dir=output_directory(str(args.output or config.output_dir)),
        auxiliary=config.auxiliary if args.auxiliary is None else args.auxiliary,
        attachments=config.attachments if args.attachments is None else args.attachments,
    )
    if args.command != "probe":
        target = (
            (args.archive or config.output_dir)
            if args.command == "attachments"
            else config.output_dir
        )
        report.notice(
            f"Output: {target.expanduser().resolve()}; format={config.output_format}; HTML={'enabled' if config.build_index else 'disabled'}; attachments={'enabled' if config.attachments or args.command == 'attachments' else 'disabled'}; asset_limit={human_bytes(config.max_attachment_bytes)}"
        )
    if args.command == "attachments":
        directory = (args.archive or config.output_dir).expanduser().resolve()
        if not directory.is_dir():
            raise ExportError("Attachment backfill requires an existing export directory")
        client = ChatGPTClient(config, progress=report)
        with AttachmentManager(
            directory,
            client=client,
            max_bytes=config.max_attachment_bytes,
            refresh=args.refresh,
            progress=report,
        ) as assets:
            result = assets.backfill()
        if config.build_index:
            result = max(result, generate_local_index(directory, progress=report))
        return result
    if args.command == "import":
        assert args.archive is not None
        with report.stage("Read offline archive", total=1) as work:
            conversations = load_archive(args.archive)
            work.advance(detail=f"{len(conversations)} conversation records loaded")
        by_id = {}
        for item in conversations:
            ident = item.get("id") or item.get("conversation_id")
            if not isinstance(ident, str) or not ident or ident in by_id:
                raise ExportError("Archive has a missing or duplicate conversation ID")
            by_id[ident] = item
        with (
            AttachmentManager(
                config.output_dir,
                offline_source=args.archive,
                max_bytes=config.max_attachment_bytes,
                refresh=args.refresh,
                progress=report,
            )
            if config.attachments
            else nullcontext()
        ) as assets:
            result = export_conversations(
                conversations,
                by_id.__getitem__,
                config,
                refresh=args.refresh,
                progress=report,
                assets=assets,
            )
            if assets is not None:
                result = max(result, assets.finish())
    else:
        client = ChatGPTClient(config, progress=report)
        if args.command == "probe":
            report.notice("Probe mode: read-only metadata requests; JSON result stays on stdout")
            result_report = client.probe()
            report.result(json.dumps(result_report, indent=2))
            return int(any("error" in endpoint for endpoint in result_report["endpoints"].values()))
        report.notice(
            f"Export scope: auto_projects={config.auto_projects}; archived={config.include_archived}; auxiliary={config.auxiliary}; attachments={config.attachments}; asset_limit={human_bytes(config.max_attachment_bytes)}; request_delay={config.request_delay:.1f}s; timeout={config.timeout:.1f}s"
        )
        token = client.access_token()
        conversations = client.all_conversations(token)
        report.notice(
            f"Discovered {len(conversations)} conversations (including configured/discovered projects)"
        )
        with (
            AttachmentManager(
                config.output_dir,
                client=client,
                access_token=token,
                max_bytes=config.max_attachment_bytes,
                refresh=args.refresh,
                progress=report,
            )
            if config.attachments
            else nullcontext()
        ) as assets:
            result = export_conversations(
                conversations,
                lambda ident: client.detail(ident, token),
                config,
                refresh=args.refresh,
                progress=report,
                assets=assets,
            )
            if assets is not None:
                assets.projects(client.project_files)
                result = max(result, assets.finish())
            else:
                report.notice("Attachment downloads explicitly disabled")
        if config.auxiliary:
            from account_export import capture_setup
            from destination_config import Destination

            dest = Destination.load(args.dest)
            desktop_enabled = args.desktop_inventory
            if desktop_enabled is None:
                desktop_enabled = boolean(os.environ, "CHATGPT_DESKTOP_INVENTORY", dest.source_codex_home is not None)
            saved = export_auxiliary_data(client, token, config.output_dir, progress=report)
            setup = capture_setup(client, token, config.output_dir, dest, desktop_enabled, report, saved)
            write_json_file(safe_output_path(config.output_dir, "settings/continuity-setup.json"), setup)
        else:
            report.notice(
                "Auxiliary snapshots explicitly disabled; pass --auxiliary or set CHATGPT_AUXILIARY=true to include memories/settings checks"
            )
    if config.build_index:
        result = max(result, generate_local_index(config.output_dir, progress=report))
    else:
        report.notice(
            "HTML generation disabled; run mise run index later to build it from local files"
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        choices=["export", "probe", "import", "index", "attachments", "zip", "unzip"],
        default="export",
    )
    parser.add_argument(
        "archive",
        nargs="?",
        type=Path,
        help="Source ZIP/JSON or directory; zip/unzip default to CHATGPT_OUTPUT_DIR and its sibling ZIP",
    )
    parser.add_argument("--dest", help="Source profile and routine fallback for export")
    parser.add_argument("--desktop-inventory", action=argparse.BooleanOptionalAction, help="Include source desktop plugins and apps in web export")
    parser.add_argument("--format", choices=["json", "markdown"])
    parser.add_argument(
        "--attachments",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Download referenced files/images and materialize Canvas by default; --no-attachments opts out",
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="Disable live progress/status messages (results and errors remain)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output directory (or ZIP filename for zip); unzip requires a new destination",
    )
    parser.add_argument(
        "--index",
        action=argparse.BooleanOptionalAction,
        help="Build offline HTML alongside the source files (overrides CHATGPT_BUILD_INDEX)",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="Refetch even if metadata is unchanged"
    )
    parser.add_argument(
        "--auxiliary",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Snapshot memories/settings with web exports (enabled by default; --no-auxiliary disables it; overrides CHATGPT_AUXILIARY)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="zip only: atomically replace an existing backup; source directory is kept",
    )
    parser.add_argument(
        "--max-unpacked-gib",
        type=int,
        default=64,
        help="unzip size limit in GiB (default: 64; max 100,000 entries)",
    )
    args = parser.parse_args(argv)
    if args.overwrite and args.command != "zip":
        parser.error("--overwrite is supported only by zip; restore never merges or overwrites")
    if args.max_unpacked_gib <= 0:
        parser.error("--max-unpacked-gib must be positive")
    if args.command == "import" and args.archive is None and os.getenv("CHATGPT_IMPORT_ARCHIVE"):
        args.archive = Path(os.environ["CHATGPT_IMPORT_ARCHIVE"]).expanduser()
    if args.command == "import" and args.archive is None:
        parser.error("import requires an archive path")
    if (
        args.command not in {"import", "index", "attachments", "zip", "unzip"}
        and args.archive is not None
    ):
        parser.error("a source path is valid only for import, index, attachments, zip, or unzip")
    if (
        args.command in {"index", "attachments"}
        and args.archive is not None
        and args.output is not None
    ):
        parser.error(f"{args.command} accepts a directory argument or --output, not both")
    if args.command == "attachments" and args.attachments is False:
        parser.error("The attachments command cannot be combined with --no-attachments")
    report = None
    started = time.monotonic()
    try:
        enabled = not args.no_progress and boolean(os.environ, "CHATGPT_PROGRESS", True)
        with ProgressReporter(enabled=enabled) as report:
            report.notice(
                f"Starting {args.command}; progress on stderr; titles, IDs, credentials and response bodies are not logged"
            )
            with report.stage(f"Run {args.command}", total=1) as work:
                result = run_command(args, report)
                work.advance(detail=f"exit status {result}")
                work.finish(
                    state="partial" if result else "warnings" if report.warnings else "done"
                )
            report.notice(
                f"Run finished: exit status {result}; warnings={report.warnings}; elapsed {time.monotonic() - started:.1f}s"
            )
            return result
    except KeyboardInterrupt:
        if report is not None:
            report.notice(
                f"Interrupted after {time.monotonic() - started:.1f}s; existing saved files/checkpoints retained"
            )
        print(
            "Interrupted: saved files and checkpoints are retained; rerun to continue.",
            file=sys.stderr,
        )
        return 130
    except RetryStopped as exc:
        if report is not None:
            report.notice(
                f"Run deferred after {time.monotonic() - started:.1f}s; completed files/checkpoints retained; exit status 75"
            )
        print(f"Deferred: {exc}", file=sys.stderr)
        return 75
    except (ConfigError, ExportError) as exc:
        if report is not None:
            report.notice(f"Run stopped after {time.monotonic() - started:.1f}s")
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, zipfile.BadZipFile, TypeError, KeyError):
        if report is not None:
            report.notice(f"Run failed after {time.monotonic() - started:.1f}s")
        print(
            "Error: unable to read/write an archive or received an invalid data shape (details withheld)",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
