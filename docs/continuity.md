# Desktop continuity and account setup

Run these commands from the checkout after `mise install --locked` and `mise run setup`. Desktop tasks and integration tests use the Codex CLI version pinned in mise. Use `mise tasks` to see the available targets.

## Capture the source

Set source paths, desktop accounts, and Open WebUI endpoints once in [named migration destinations](configuration.md#named-migration-destinations).

Use the existing JSON exporter with attachments, project discovery, and archived conversations enabled. The default exporter already writes raw conversation JSON. The live exporter requires the credentials described in the repository setup guide.

```sh
CHATGPT_AUTO_PROJECTS=true CHATGPT_INCLUDE_ARCHIVED=true mise run export -- --format json --attachments --auxiliary --output /private/source-export
```

While signed in to the **source** desktop profile, add `--desktop-inventory` to the export command above to embed installed plugins and connectors for `continuity:setup`. Alternatively, capture a separate inventory for use with `--setup`.

```sh
mise run continuity:inventory -- /private/source-setup.json
```

## Prepare and inspect

For a routine export, pass `--routines /private/continuity-routines.json` to inventory. The private inventory will include the routines so the original download can stay on the source machine. The input accepts a JSON array or an object with an `automations` array. Each entry needs string fields `id`, `title`, `prompt`, `schedule` and a boolean `is_enabled`. Keep the original timezone, timing mode, environment and thread metadata when available.

Run one prepare command. Choose a new or empty private bundle directory outside the input. With one positional argument, prepare uses that source and the configured bundle path. Check both paths with `mise run continuity:config`. A second positional argument overrides the bundle for this run. Pass that same path to verify, apply and setup or save it as `bundle` in the active destination. If you already prepared the intended snapshot, skip preparation and verify the existing bundle. Keep the bundle at a stable path after importing. Prepare copies the source, builds a SQLite FTS5 index, validates available attachment checksums, and publishes the directory when complete. Directory backups use temporary ZIP space in addition to the final bundle. It requires no account or network. Stop writes to the source during preparation.

```sh
mise run continuity:prepare -- /private/source-export /private/continuity
# Alternatively
mise run continuity:prepare -- /private/official-export.zip /private/continuity
mise run continuity:prepare -- /private/conversations.json /private/continuity

mise run continuity:plan -- /private/continuity
mise run continuity:verify -- /private/continuity
mise run continuity:search -- /private/continuity '"capacity reservation"'
mise run continuity:get -- /private/continuity ORIGINAL_CONVERSATION_ID
```

An official ZIP can have one conversation JSON or numbered shards. A raw JSON may be a single conversation, a list, or a conversations wrapper. For loose JSON, keep its files, assets, attachments, memories, and settings sidecar directories alongside it. For sharded JSON supply the directory or ZIP. A default exporter snapshot should include its hidden index and assets directories. Archive validation follows the existing backup limits. The plan lists missing/partial assets. Unreferenced files from official ZIPs remain available separately. A JSON reference without its bytes remains a gap.

## Initialize the destination

Sign in to the intended destination in a dedicated desktop/Codex profile on the computer that will own the local threads. The CLI checks the email reported by that profile before it applies changes. For multiple workspaces on the same email, select the intended workspace first. Use an archive containing only material intended for this destination. Local history and the MCP registration belong to the profile. Verified on a POSIX host using codex-cli 0.177.4. The protocol is version-sensitive.

```sh
mise run continuity:apply -- /private/continuity --account you@example.com --limit 1

mise run continuity:apply -- /private/continuity --account you@example.com \
  --all-branches --memories --instructions --setup /private/source-setup.json \
  --open-connections --register-mcp
```

The first command imports the selected branch of the first conversation. The second covers the complete bundle, with a separate titled thread for each alternate leaf. Rerunning the same command verifies previously imported history and permits appended destination messages. A journal maps source sessions to destination threads. The native import ledger recovers an acknowledged session if interrupted before the journal write. Source changes or a different destination title require inspection. Rebuilding under another path is a distinct migration and can create duplicates.

| Resource | Result |
|---|---|
| Conversation graph | Exact exported JSON, including role, metadata, hidden nodes, exported thoughts/recaps, tool calls, tool results, and branch edges. Each desktop thread follows one lineage. If a branch starts with an assistant message, a labeled import record opens the desktop thread so the importer retains that message. A branch with no visible dialogue receives a pointer to its archived nodes. Visible assistant activity and tool results appear as historical text. Hidden instructions are referenced by node ID. Every original node is retrievable through MCP. |
| Dates | Source timestamps remain in raw JSON, the plan, session input and dated transcript text where available. The backend may assign new native record or sidebar dates. |
| Artifacts | Verified bytes and Canvas history live in the bundle. Desktop threads carry stable attachment metadata and local file paths. The MCP API can return original bytes in chunks. These references do not upload files to a destination cloud Library. |
| Projects | Chats with recognized project IDs use separate working directories. Source names and IDs remain in the plan. |
| Memories | The explicit flag enables the experimental external memory importer for that app-server process. A source memory file is staged, imported, and acknowledged. This establishes local desktop memory resources; cloud saved-memory state requires independent verification. |
| Instructions | Active, recognized custom instructions are written to AGENTS.md in the newly created project directories. |
| Plugins and connections | Remote plugins install through the desktop protocol. The report identifies outstanding connections and account-provided setup URLs. The optional flag opens eligible ChatGPT setup pages for user authorization. Local marketplace plugins require their original marketplace. Access tokens and OAuth sessions are excluded from the inventory. |
| Cloud history | Desktop readback verifies local history. Web/mobile visibility, original ChatGPT IDs, subscriptions, GPTs, and cloud workspace membership are outside the verified restore. |

Staged session JSONL and memory input remain in a bundle-specific folder under the user's Claude projects directory so retries can reconcile the native import ledger. The bundle, staged inputs and runtime history contain private data. Keep them outside Git.

## Continuity API

Use the archive directly from Python through `continuity_archive.Archive`, or run `mise run continuity:serve-mcp -- BUNDLE` as a local stdio MCP server. The optional registration flag adds that command to the current desktop profile. Restart its client if needed. Keep the trusted checkout, mise executable, and bundle at their registered paths. Mise recreates the locked Python environment if needed.

The tools include search_conversations, get_conversation, get_node, list_projects, get_project_context, list_artifacts, get_artifact, get_context, recall, get_preferences, get_decisions, get_open_threads, get_reading_history, and knowledge_as_of. Search uses SQLite FTS5. Artifact reads accept an artifact ID and byte offset and return base64 chunks, a checksum, and the next offset.

Historical evidence uses explicit user language, with conversation ID, node ID and observed timestamp. The as-of query excludes undated evidence. Newly prepared indexes exclude hidden context, quoted Markdown blocks and code blocks from these evidence views. The decision, reading and open-question views return candidate passages; they do not establish that an old preference is still held, or that an old task is still open. Exported memories are read separately. No remote model processes the archive.

## Verification

Run the repository test suite with `mise run ci`. If a compatible codex binary is on PATH, the tests also exercise real session and memory import, title and content readback, file attachment metadata, and repeat import in a temporary profile. Live plugin installation and OAuth require eligible authenticated accounts. For a cloud migration acceptance test, search for an imported test thread on web or mobile, append a reply, and check desktop before relying on cloud availability.

### Check destination account history

Desktop allows 100 attachment identities per thread. The original thread retains the transcript and up to 100 file references. Additional references go into numbered threads such as `[attachments 2]` in the same project. Each lists its local paths and the original desktop thread ID. All bytes stay in the bundle.

If a previous import stopped at `thread attachment identity count exceeds 100`, rerun `mise run continuity:apply` with the same bundle, path and desktop profile. The importer recovers the existing thread from the desktop ledger and verifies its file references before adding the remaining parts.

For a targeted test, add `--conversation ORIGINAL_CONVERSATION_ID` to `apply`. Repeat the option to select several conversations. On newly prepared bundles, files follow the nodes that reference them. A final Canvas and its edit history belong to the selected source lineage. Unscoped files remain in the archive. Previously prepared bundles keep their original attachment behavior on retry.

After importing, request a fresh export from the **destination** account. Compare it with the desktop import receipts from the same bundle:

```sh
mise run continuity:verify-destination -- /private/continuity /private/destination-export.zip --account you@example.com
```

The verifier accepts a ZIP, JSON file, or extracted export directory. It checks the imported title and fingerprint of the ordered user/assistant text against the destination's branches, allowing subsequent replies. When the export contains the journaled thread ID, the title and transcript must match that thread. The report marks a mismatch as `changed`. If the export uses different IDs, a unique matching transcript can verify the receipt. The report identifies the matching method and exits nonzero for changed, missing, or ambiguous threads. A verified result establishes inclusion in the supplied export. Check interactive web or mobile continuation separately. A missing result can also reflect an incomplete export, changed title, or transformed message text. Older journals acquire receipts when you rerun the original apply command.


## Set up an account independently of conversation import

Use the existing prepared bundle and configured destination. On the source profile, capture installed plugins and connector runtime state. On the destination profile, check the account email and apply setup. Set `source_codex_home` and `codex_home` in the destination section if both profiles are on one machine.

```sh
# Source
mise run continuity:inventory -- --routines ~/Downloads/continuity-routines.json

# Destination
mise run continuity:setup -- --memories --open-connections
```

The setup task skips conversation and project import. It uses the configured inventory or an existing sibling `<bundle-name>-setup.json`. Pass `--setup PATH` to select a different inventory. A missing default inventory yields `inventoryLoaded: false`. The ordinary apply command uses an explicit or configured inventory. Use `--routines PATH` to supply a separate export with either task.

- Check `memorySummary` for the snapshot, parsed entry count, and local desktop acknowledgement. A missing or unrecognized snapshot requires a source export with memories and a newly prepared bundle. Importing desktop memory and enabling cloud personalization are separate operations.
- Review `connections`, `disabledPlugins`, and `connectionUrls`. Complete the outstanding sign-ins and rerun setup to refresh the report. Callable means the runtime exposes a tool. Check the account and scopes in each app. The source inventory covers installed apps visible to the desktop profile.
- The pinned app-server has no routine creation method. `routineHandoffs` points to private text files under the bundle's desktop directory. Review each active record, rebind source chat or environment references, and paste it into a destination chat that supports scheduled tasks. Check the next run before pausing the source schedule. Keep paused records inactive. Repeated setup replaces files by stable ID and creates no live schedules.

## Native profile migration

Use this workflow for Codex sessions stored on the computer. The ChatGPT JSON exporter and the source plugin inventory cover other account data. Each native snapshot is independent of the ordinary continuity bundle.

Run the wizard from the checkout. Set the source profile, a separate destination profile, a new private snapshot directory and the destination email. Use a dedicated profile per account. Local discovery reads the profile's entire history, including any sessions from prior sign-ins.

```sh
mise run configure -- --workflow native --optional
mise run continuity:config
mise run continuity:discover
mise run continuity:snapshot
```

Close source sessions before snapshotting. Discovery and snapshot run offline, even after signing out, as long as the local files remain. The snapshot includes raw active and archived rollout JSONL, the session index, memory Markdown and scope files. It skips symlinks, credentials, application databases and caches. Conversation text and memory can contain sensitive data.

Sign in to the configured destination profile. For the wizard default, use the following command on macOS if that profile needs a login.

```sh
CODEX_HOME="$HOME/.codex-destination" mise exec codex@0.177.4 -- codex login
```

Then compare, import and verify.

```sh
mise run continuity:diff
mise run continuity:restore -- --memories
mise run continuity:verify -- --native --memories
```

- Diff compares local session identities, checksums, import receipts and memory scopes. Review conflicts before restore. Restore checks the signed-in email and stops on a conflict. Use the same snapshot path and profile when resuming. Each snapshot has its own receipt journal, so running a second snapshot against the same account may create duplicates.
- The importer creates local threads from recorded user and assistant text. Source dates appear in the transcript. Archived titles gain an archived label. Raw tool records and non-text data stay in the snapshot. Sessions without dialogue appear under `archive_only`. Binary assets referenced by local paths require their original files.
- With memories enabled, each distinct `MEMORY.md` and working-directory scope gets a local resource. Matching source directories share a new project directory under the snapshot. Unscoped memory receives a dedicated local scope. Other Markdown remains available in the snapshot. Keep the snapshot at its original path.
- Verification checks the raw snapshot, projected transcript prefixes and imported memory files against local destination data. It permits subsequent replies. Cloud history and account-wide saved memory require separate checks. The existing `continuity:inventory` and `continuity:setup` tasks handle plugins, connector sign-ins and routine handoffs. For eligible cloud Work routines, use task sharing to schedule a copy in the destination account.
