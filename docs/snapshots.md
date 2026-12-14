# Default web snapshot

Run:

```sh
mise run export
```

The default web export saves conversations, downloads supported referenced files/images/artifacts, attempts all eight auxiliary snapshots below, and builds the local chat/project HTML index. See [attachment support and limits](attachments.md). Conversation format follows `CHATGPT_EXPORT_FORMAT`; auxiliary snapshots always use JSON.

| Snapshot | Local file |
|---|---|
| Saved memories payload (`include_memory_entries=true`) | `memories/memories.json` |
| Custom instructions | `settings/custom_instructions.json` |
| User settings | `settings/settings.json` |
| Beta-feature settings | `settings/beta_features.json` |
| Model catalogue | `settings/models.json` |
| Account metadata | `settings/account.json` |
| Codex usage, if accessible | `settings/codex_usage.json` |
| Compliance response, if accessible | `settings/compliance.json` |

Existing valid snapshots are retained if the corresponding new request is unavailable or fails. `auxiliary-status.json` describes the current attempt, so file presence alone is not proof that the current snapshot succeeded. Progress reports every endpoint and checkpoints saved/unavailable/failed/interrupted/not-attempted outcomes.

## Opt out or override configuration

```sh
# Skip memories/settings but retain conversation attachments and HTML:
mise run export -- --no-auxiliary

# Conversations and local HTML only:
mise run export -- --no-auxiliary --no-attachments

# Explicitly include auxiliary snapshots, even if config disables them:
mise run export -- --auxiliary
```

The default config is `CHATGPT_AUXILIARY = "true"`. To change it, replace that key under the existing `[env]` in private `mise.local.toml`. CLI flags override the config value. Existing scripts using `--auxiliary` still work; no extra flag is needed for new runs.

The example TOML and browser helper's downloaded TOML both show this default and the opt-out. Offline `import`, `index`, and `probe` do not perform auxiliary downloads.

## Availability and failure handling

- HTTP 200: save the raw JSON snapshot.
- Plain HTTP 403/404/405 on an auxiliary endpoint: record it as unavailable with the current account/permissions, retain any previous valid file, and continue with the other endpoints.
- HTTP 401 or an explicit `cf-mitigated: challenge` response: stop the run and preserve the status/checkpoints already written. Remaining endpoints are marked not attempted.
- Other optional request/response failures: record failure and warn. Optional failures/unavailability can coexist with exit status 0, so inspect `auxiliary-status.json` even when the command finishes.

Required conversation-list/detail requests keep their stricter authentication/access-error handling. Treating a forbidden optional endpoint as unavailable does not assert that the credentials are valid for every service.

## Scope limits

These are snapshots of configured, undocumented endpoints, not a verified complete account backup. The exporter follows explicit cursors and reports usable saved memories. The service can omit records or return unsupported formats. Supported attachment/image/audio file IDs, generated sandbox links, project uploads exposed by discovery, and selected-branch Canvas are handled by the attachment pipeline. Unsupported, expired, or incomplete references are recorded explicitly; project instructions and an account-wide unreferenced file-library inventory are not part of this feature. Conversation JSON retains its original references.

Conversation discovery still follows the configured project and archived-chat scope. The HTML index currently browses chats, not the memories/settings payloads. Auxiliary JSON can contain sensitive account data and remains subject to the same private-output handling as the conversations.


## Account setup in the same export

`mise run export` also tries the web connector directory and scheduled task list. These undocumented responses vary. Check `settings/continuity-setup.json` under the output directory for the capture status, connection identifiers, plugins, routine definitions and usable memory count. The connector filter requires explicit installation or connection flags. Reauthorize apps at the destination. Raw web memories stay in `memories/memories.json`. The exporter combines cursor pages and skips deleted entries when counting usable memories.

For desktop coverage, set `source_codex_home` in your selected profile or run `mise run export -- --desktop-inventory` while the source Codex profile is signed in. Confirm that this profile and the web credentials belong to the same source. Use `--no-desktop-inventory` for web only. A configured `routines` JSON file supplies a fallback when the task list yields no routines. Use `--no-auxiliary` to skip account capture.

Prepare a new bundle from the export directory. On the destination, `mise run continuity:setup -- --memories --open-connections` uses the embedded setup file if no separate inventory was selected or found. Routine handoffs require review. Desktop memories are local resources. Web memory capture covers entries exposed by the service, which can differ from inferred personalization.
