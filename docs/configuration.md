# Configuration reference

Settings are read from environment variables. With mise, place them under the existing `[env]` in ignored `mise.local.toml`; see [authentication](authentication.md) for credential setup. Direct uv/Python use must supply environment variables itself: Python does not parse TOML.

All of these can go under `[env]` in `mise.local.toml`:

| Variable | Default | Purpose |
|---|---|---|
| `CHATGPT_ACCESS_TOKEN` | empty | Direct ChatGPT web bearer token |
| `CHATGPT_SESSION_TOKEN` | empty | Single session cookie |
| `CHATGPT_SESSION_TOKEN_0`, `_1` | empty | Split cookie parts (or single cookie in `_0`) |
| `CHATGPT_WORKSPACE_ID` | empty | Optional `ChatGPT-Account-ID` |
| `CHATGPT_USER_AGENT` | Desktop Chrome string; see example | HTTP User-Agent for session and backend requests; helper copies `navigator.userAgent` |
| `CHATGPT_PROJECTS` | `[]` | JSON array of `[project_id_or_url, folder_name]` overrides/additions |
| `CHATGPT_AUTO_PROJECTS` | `true` | Discover personal/shared projects via the sidebar endpoint |
| `CHATGPT_INCLUDE_ARCHIVED` | `false` | Also query the regular archived-conversation listing |
| `CHATGPT_OUTPUT_DIR` | `chatgpt_export` | Export/import destination and default offline-index directory; supports `~` |
| `CHATGPT_BUILD_INDEX` | `true` | Automatically build HTML after export/import; `--index` and `--no-index` override it |
| `CHATGPT_PROGRESS` | `true` | Rich terminal progress or timestamped redirected logs on stderr; `--no-progress` disables it |
| `CHATGPT_AUXILIARY` | `true` | Include available memories/instructions/settings in web exports; `--no-auxiliary` disables, `--auxiliary` forces inclusion |
| `CHATGPT_ATTACHMENTS` | `true` | Download referenced files/images and reconstruct selected-branch Canvas; `--no-attachments` disables |
| `CHATGPT_MAX_ATTACHMENT_BYTES` | `536870912` | Per-asset limit (512 MiB); configurable from 1 byte through 2 GiB |
| `CHATGPT_EXPORT_FORMAT` | `json` | `json` or `markdown` |
| `CHATGPT_PAGE_SIZE` | `100` | Regular listing page size, 1–100 |
| `CHATGPT_REQUEST_DELAY` | `1` | Minimum seconds between requests |
| `CHATGPT_TIMEOUT` | `30` | Connect/read timeout in seconds; not a whole-run deadline |
| `CHATGPT_MAX_RETRIES` | `2` | Per-request retries (at most 3 attempts by default); 0–10 |
| `CHATGPT_MAX_RETRY_WAIT` | `10` | Maximum single autonomous retry sleep; a longer server cooldown defers the run |
| `CHATGPT_MAX_TOTAL_RETRY_WAIT` | `30` | Shared retry-sleep allowance across the command, not reset by each conversation/file |

Example explicit projects:

```toml
[env]
CHATGPT_PROJECTS = '[["g-p-0123456789abcdef0123456789abcdef", "Research"]]'
```

Disabling automatic discovery exports only the regular listing and explicitly configured projects. It is an explicit scope reduction, not a fallback that silently claims all projects were exported.


## Command-line precedence

`--output`, `--format`, `--[no-]attachments`, and `--[no-]auxiliary` override their corresponding environment settings. `--index` enables and `--no-index` suppresses automatic HTML generation, and `--no-progress` suppresses progress only. `--refresh` bypasses conversation and attachment caches.

`index`, `zip`, and `unzip` operate offline and do not validate authentication settings. ZIP backups default to a sibling `<output-directory>.zip`; restore defaults to a new sibling `<output-directory>_restored`. See [backup and restore](backups.md).

## Interactive setup

Run `mise run configure` in a terminal and select a workflow. To go straight to desktop setup, use `mise run configure -- --workflow apply --dest personal`. Add `--optional` to set missing paths and preferences such as importing alternate branches or memories. The Open WebUI workflow configures authenticated uploads. Offline previews can use the existing snapshot directly.

The wizard edits the checkout’s private `mise.local.toml`. It uses settings already supplied by mise or the environment, preserves other destinations and comments, and hides credential input. It saves after the last prompt. Ctrl-C cancels the pending edits. Selecting a different destination leaves an existing default destination in place. Inspect the result with `mise run continuity:config -- --dest personal`. Run the chosen migration command separately. Unattended commands continue to use their configured values.

## Named migration destinations

The exporter, desktop importer, and Open WebUI importer share the private `[env]` section in `mise.local.toml`. Set `CHATGPT_OUTPUT_DIR` once for the live export output, offline import output, and default source of both destination adapters. For an official archive, set `CHATGPT_IMPORT_ARCHIVE` to run `mise run import` without arguments. Set `CONTINUITY_SOURCE` if desktop preparation should read a ZIP or JSON directly. Open WebUI continues to read the exporter’s JSON snapshot directory.

The commented destination block in `mise.local.toml.example` is a complete example. `CONTINUITY_DESTINATIONS` holds a multiline TOML string with one section per destination. `CONTINUITY_DEST` selects the default section. Pass `--dest NAME` to select another section for one command. Explicit CLI arguments take precedence over profile settings. Boolean apply options also support negative flags such as `--no-memories`.

```sh
mise run continuity:config
mise run export
mise run continuity:inventory
mise run continuity:prepare
mise run continuity:verify
mise run continuity:apply -- --limit 1
mise run continuity:verify-destination
mise run openwebui:import                    # local preview
mise run continuity:config -- --dest sandbox
```

| Profile key | Use |
|---|---|
| `source`, `bundle` | Override the input for continuity and where to create/read its bundle. Default bundle for a named profile is `.local/continuity/NAME/bundle`. Prepare needs a new bundle path. |
| `account`, `destination_export` | Expected signed-in destination email and the independent export for verification. |
| `routines` | Optional private automation JSON path. Configure with `mise run configure -- --workflow inventory --optional`. Inventory embeds the full records. `--routines PATH` overrides them for a run. |
| `native_snapshot` | Private native profile snapshot path. Defaults to a sibling of the continuity bundle with the suffix `-native`. Set `source_codex_home`, `codex_home` and `account` with the native wizard. |
| `inventory` | Where source inventory is written and which inventory to apply when configured. Capture it before applying. Pass `--no-setup` to skip plugins and connections for one run. |
| `source_codex_home`, `codex_home` | Optional source and destination Codex profile directories. Inventory uses the source. Apply, recovery, MCP registration, and destination receipts use the destination. Sign in to the intended profiles first. |
| `all_branches`, `memories`, `instructions`, `register_mcp`, `open_connections` | Defaults for an explicit desktop apply operation. All default to false. |
| `openwebui_source`, `openwebui_url`, `openwebui_state`, `openwebui_token_env` | Open WebUI input, endpoint, resume journal, and name of the environment variable holding that endpoint’s token. Set `openwebui_all = true` to select all supported resources by default, or pass `--no-all` for chats only. Named destinations use separate journals by default. Upload still requires `--upload`. |

`mise run continuity:search -- 'search terms'` and `mise run continuity:get -- CONVERSATION_ID` use the selected bundle. Existing commands with explicit paths still work. Without a named destination, Open WebUI retains its existing `OPENWEBUI_URL` and `OPENWEBUI_TOKEN` settings.
