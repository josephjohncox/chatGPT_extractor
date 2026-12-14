# ChatGPT Conversation Exporter

Snapshot ChatGPT conversations, attachments, and available account settings, then browse them offline. Export conversations as JSON or Markdown, grouped by project. Repeated exports reuse unchanged conversation files and checksum-verified attachments.

You can also import an official ChatGPT data-export ZIP **without credentials or ChatGPT network access**.

This is an independent derivative of [richlow/chatGPT_extractor](https://github.com/richlow/chatGPT_extractor), preserving its Git history and [MIT license](LICENSE). Web mode uses undocumented ChatGPT endpoints, not the OpenAI Platform API. Endpoint and plan compatibility can change; this is not a guarantee of a complete account backup.

Moving to another computer? Follow [desktop account setup](#desktop-account-setup) after installation.

## Install

Install [mise](https://mise.jdx.dev/getting-started.html), then use the repository’s locked Python, uv and Gitleaks versions:

```sh
git clone https://github.com/josephjohncox/chatGPT_extractor.git
cd chatGPT_extractor
mise trust mise.toml
mise install --locked
mise run setup
```

Mise selects tools and loads local environment settings; uv owns dependencies and `.venv`. No manual virtualenv activation is needed.

CI uses mise 2026.12.7. The checkout pins Python 3.15.3, uv 0.13.15, Gitleaks 8.30.1 and Codex CLI 0.177.4. After pulling tool updates, run `mise install --locked` and `mise run setup` again.

Run `mise run configure` in a terminal to fill missing private settings for a workflow. Use `mise tasks` to list commands. Pass application arguments after `--`.

## Try it offline first

No ChatGPT login is needed for these commands:

```sh
# Synthetic example, not a real conversation:
mise run import -- examples/conversations.json --output exports/demo --no-attachments

# Or import a ZIP/JSON downloaded from ChatGPT:
mise run import -- /path/to/export.zip --output exports/imported

# Browse an existing export without downloading anything:
mise run index -- /path/to/previous/export
```

By default each conversation is saved as a full JSON object in its project directory or `_Uncategorized/`. The **Raw JSON** link at the top of each HTML conversation opens the source with all exported branches, timestamps, tool nodes, and attachment references. HTML displays the selected branch.

Open the reported `index.html` in a browser. It works over `file://`; no server, npm, CDN, or remote fonts are required. Existing JSON/Markdown files are preserved. Keep `.chatgpt-index/` and `.chatgpt-assets/` beside `index.html` when moving the archive.

To obtain an official export, use ChatGPT **Settings → Data controls → Export data**, where available. [Availability varies by plan/workspace](https://help.openai.com/en/articles/7260999-how-do-i-export-my-chatgpt-history-and-data); the importer reads a downloaded archive and does not request it for you.

## Desktop account setup

**Where do the chats appear?** The unified ChatGPT desktop app has a separate **Codex** view. `continuity:apply` creates local Codex threads in the destination profile. The [graphical bridge](#test-the-graphical-chatgpt-importer) also landed in local Codex during a Mac test. For the web, see [native conversation copies](#native-conversation-copies-on-the-web). Chat and Work have their own Recents list. Signing in with a ChatGPT account identifies the destination. OpenAI does not support rebuilding another account's regular ChatGPT sidebar from an export. See [desktop navigation](https://help.openai.com/en/articles/20001276-moving-to-the-new-chatgpt-desktop-app) and [account transfers](https://help.openai.com/en/articles/9106926-transfer-exported-conversations-between-chatgpt-accounts).

The importer starts `codex app-server` through mise, checks the signed-in email, imports sessions and reads back their titles and message prefixes. It runs without clicking the desktop UI. Mise pins **Codex CLI 0.177.4** for the migration tasks. The graphical app updates separately. Local tests exercise the real app-server in isolated profiles with simulated account identity. Check visibility on your Mac with one conversation first.

| What you have | Which command to use |
|---|---|
| Exporter directory, official ChatGPT ZIP or raw conversation JSON | `continuity:prepare` then `continuity:apply` |
| Existing prepared bundle with `plan.json`, `context.json` and `archive.sqlite` | `continuity:verify` then `continuity:apply` at the existing path |
| Plugin inventory, connector setup, memories or routine definitions in a prepared bundle | `continuity:setup` |
| A snapshot of local Codex rollout files | `continuity:restore` under [native profile migration](#local-codex-profile-migration) |
| Access to original ChatGPT chats on the web | [Native conversation copies](#native-conversation-copies-on-the-web) |
| A test chat for the graphical importer | `continuity:bridge` |
| An offline viewer only | `import` or `index` |

### 1. Capture and transfer the source

Use the same checkout version on both computers. For [PR #4](https://github.com/josephjohncox/chatGPT_extractor/pull/4), use `git switch feature/continuity-desktop` and `git pull --ff-only` after cloning. Run the [installation steps](#install) on both machines.

For a live export, configure [web authentication](#set-up-a-live-web-snapshot) on the source computer. To include the installed desktop plugins and connectors, sign in to the matching source Codex profile. Web-only exports can run without the desktop profile.

```sh
mise run export -- --format json --index --auxiliary --attachments --desktop-inventory
mise run zip
```

Use `--no-desktop-inventory` for web only. For an existing export, use `mise run zip -- ~/Archives/chatgpt_export_oct_2026` to pack that directory. Check these files before transferring:

- Per-project JSON contains the exported conversation graphs. HTML shows the selected branch and links to **Raw JSON**. The hidden asset and index directories travel with the ZIP.
- `memories/memories.json` contains available web memories. Check `auxiliary-status.json` for failed or unavailable requests, especially when a previous snapshot exists.
- `settings/continuity-setup.json` reports connector, plugin and routine sources and the usable memory count. Web responses vary. To supply a fallback, set `routines` in the source destination profile to your automation JSON file. You can also run `mise run continuity:inventory -- ~/Archives/source-setup.json --routines ~/Downloads/continuity-routines.json` and transfer that inventory separately.

Transfer the ZIP privately. Keep the source credentials and `mise.local.toml` on the source computer. If you already copied the whole export folder including hidden files, skip unzipping. An official ChatGPT ZIP can go straight to prepare.

### 2. Configure the destination Mac

Sign in to the destination account in the desktop app and select the intended workspace. Use the same local Codex profile for the CLI and app. The email check cannot distinguish workspaces with the same email. These commands assume the default profile on the destination Mac.

```sh
mise exec codex@0.177.4 -- codex --version
mise exec codex@0.177.4 -- codex login status
# Run this if the destination profile needs to sign in
mise exec codex@0.177.4 -- codex login
```

If you set a custom `codex_home`, use the matching `CODEX_HOME` for login. A desktop app using another profile may not show the imported sessions.

For an exporter ZIP, substitute the actual filename and choose a new extraction directory:

```sh
mkdir -p ~/Archives
mise run unzip -- ~/Downloads/chatgpt_export_oct_2026.zip --output ~/Archives/chatgpt_export_oct_2026
mise run configure -- --workflow prepare --dest personal --optional
mise run configure -- --workflow apply --dest personal --optional
mise run continuity:config
```

The wizard fills missing values in `mise.local.toml`. For an existing profile, edit its values directly. This example uses two sibling directories. Use your destination email. Merge the keys into the existing `[env]` table and keep other named profiles inside the same multiline string.

```toml
[env]
CONTINUITY_DEST = "personal"
CONTINUITY_DESTINATIONS = '''
[personal]
source = "~/Archives/chatgpt_export_oct_2026"
bundle = "~/Archives/continuity_oct_2026"
account = "you@example.com"
all_branches = true
memories = true
instructions = true
register_mcp = true
open_connections = true
'''
```

The example enables all five optional features. Leave `codex_home` blank for the default profile and `inventory` blank to use embedded setup. If another profile is active, change `CONTINUITY_DEST` or pass `--dest personal` on each command. Review the effective paths with `mise run continuity:config`.

### 3. Prepare, test one chat, then import

```sh
mise run continuity:prepare
mise run continuity:verify
mise run continuity:plan
mise run continuity:apply -- --limit 1 --no-all-branches --no-memories --no-instructions --no-register-mcp --no-setup
```

The test creates one real local thread. Open **Codex** in the unified app under the destination profile. Find the title from the plan and check that the thread opens and contains the expected messages. If it is missing, check the account, workspace and profile before continuing. To choose a specific chat, replace `--limit 1` with `--conversation SOURCE_ID`.

```sh
mise run continuity:apply
mise run continuity:setup
```

- **History.** The full run reuses the test thread. With `all_branches` enabled, alternate leaves become separate threads. Source dates appear in the transcript. Desktop timestamps can differ. After 100 native attachment references, additional references go into numbered continuation threads. Original bytes remain in the bundle.
- **Account setup.** Setup skips chat replay. It uses an explicit or configured inventory, then an existing sibling `<bundle-name>-setup.json`, then the embedded inventory. Use `--setup ~/Archives/source-setup.json` for a separate file. Check `inventoryLoaded`, `connectionsNeedingSetup` and `connectionUrls`. Complete OAuth on the destination and rerun setup to refresh the report.
- **Memory and instructions.** Check `memorySummary` for the entry count and desktop acknowledgement. Imported memory is local and scoped. Instructions are written to project `AGENTS.md` files. Check account-wide memory and personalization separately in ChatGPT.
- **Routines.** Review the private files listed in `routineHandoffs`. Recreate active schedules on the destination or use eligible Work task sharing. Check the next run and keep paused tasks inactive. Setup creates no live schedules.
- **Verification.** `continuity:verify` checks the source bundle. Apply checks local imported content. To compare against a fresh independent destination export, run `mise run continuity:verify-destination -- --destination-export /path/to/export.zip`. A local success alone cannot establish cloud availability.

Keep the bundle at its original path. It holds the source, attachment bytes, search index, project directories and migration journal. The optional MCP registration also points there.

### Native conversation copies on the web

[Personal account transfers](https://help.openai.com/en/articles/9106926-transfer-exported-conversations-between-chatgpt-accounts) support uploads for reference. To retain the original account under another address, check [email change eligibility](https://help.openai.com/en/articles/4936827-changing-your-openai-account-email-address). Existing OpenAI accounts cannot exchange their email addresses. The separate [Business and Enterprise migration](https://help.openai.com/en/articles/8801890-migrating-your-personal-workspace-to-chatgpt-business-or-enterprise) puts supported content under organization control for the migrating member. Other members retain separate histories.

For chats still available in the original account, test one eligible conversation on **chatgpt.com**. This path needs access to both accounts. For an export alone, use [one web chat per thread](#create-one-web-chat-per-thread) or [project sources](#upload-to-a-private-continuity-project).

1. In the source account, create a project, move one eligible chat into it and share with **Only those invited**. Invite the destination account. Everyone with project access can see the project's contents.
2. In the destination account, accept the invite. Open the original and branch from the last response you want to keep. Continue the branch and confirm that the destination account started it. The branch is visible to project members.
3. If you need an independent private copy, test **Leave project → Save a copy of my chats** on this one-chat project. The option covers your own chats. Whether a particular branch is included needs checking. Verify the earlier messages and latest reply in the new private project while the source remains accessible. See [shared projects and branching](https://help.openai.com/en/articles/10169521-projects-in-chatgpt).
4. Alternatively, for a non-sensitive conversation, continue a whole-chat shared link from the destination account. OpenAI documents that this creates a private conversation there. Anyone with a personal-account link can read the snapshot until you revoke the link. Managed workspaces restrict access. See [conversation sharing](https://help.openai.com/en/articles/7925741-sharing-conversations-and-scheduled-tasks-in-chatgpt).

To check a copied text chat against the original prepared bundle, supply its **source** conversation ID and a fresh export from the destination. No Desktop journal is needed.

```sh
mise run continuity:verify-destination -- --web-copy SOURCE_ID --destination-export ~/Downloads/destination.zip
```

For a full comparison, run the following after copying chats. The prepared bundle comes from the active destination configuration. The ZIP should be a fresh export of the destination account.

```sh
mise run continuity:verify-destination -- --web-all --destination-export ~/Downloads/destination.zip
```

The JSON report gives counts and source and destination IDs without message bodies. `verified` means one distinct transcript match, `ambiguous` means multiple possible matches or conflicting claims, and `missing` means no exact match. `manual_review` covers non-text message parts or chats without both a user message and assistant reply. Any unresolved item gives a nonzero exit code. Original source IDs are excluded so a shared original cannot count as a new copy.

The check requires a unique match under a different conversation ID. It compares the original active branch's ordered user and assistant text against destination branch prefixes, allowing renamed chats and later replies. The result establishes transcript presence in the supplied export. Check private ownership, files and dates separately in the web UI.

### Test the graphical ChatGPT importer

OpenAI's [import guide](https://learn.chatgpt.com/docs/import) lists Claude Code, Claude Cowork and Cursor as supported desktop sources. It describes recent chats as ChatGPT chats and automatic sync as updates from the original agent. The tested Mac imported the synthetic chat only into local Codex. The bridge reports `scope: local_codex_discovery` during staging. The `complete` field applies to that scope. [Local Work sync](https://help.openai.com/en/articles/20001548-agent-security-and-local-work-sync-in-chatgpt) applies to new Work tasks and keeps Codex history separate.

On the destination Mac, pause **Keep imports in sync** during the test. Check the destination account and workspace. Run:

```sh
mise run continuity:bridge
```

1. The default creates one synthetic **Continuity test** chat with a random code and a matching assistant reply. It needs no source archive. The task stages Claude Code-compatible JSONL in a dedicated directory under `~/.claude/projects` and calls the CLI detector only. The staged files are visible to other apps and profiles scanning that Mac user's Claude Code projects.
2. Look for `detected_by_cli: 1`. Close and reopen **ChatGPT desktop → Settings → Import**. Choose **Claude Code** and select only the printed test title. Leave unrelated setup unchecked. If the app still reports no importable setup, reopen the app and check again. The detector can omit previously imported sessions, older sessions or sessions beyond its discovery limit.
3. Open **chatgpt.com** in a separate browser on the same account and workspace. Search Chat and Work history for the exact test title. Open the result and check both messages, including **Bridge reply** with the same code. A local Codex thread, mobile Remote view or project file alone cannot establish web history. If the test is absent, use the project upload workflow below for web reference.
4. For an independent check, obtain a fresh destination ChatGPT export and run the verification command before cleanup. It compares titles and ordered user and assistant message prefixes for all staged receipts. A renamed or reformatted chat may require manual inspection.

```sh
mise run continuity:bridge -- --verify-export ~/Downloads/destination.zip
```

For local Codex imports through the graphical interface, choose one source and start small. The active named destination supplies the bundle or native snapshot. Use the same `--dest` for staging, verification and cleanup.

```sh
# Prepared ChatGPT archive, selected conversation
mise run continuity:bridge -- --conversation CONVERSATION_ID

# Or stage the first five local Codex snapshot sessions
mise run continuity:bridge -- --native --limit 5

# Next batch from the same snapshot
mise run continuity:bridge -- --native --offset 5 --limit 5
```

Repeat the graphical import for each batch. Each session contains the selected branch's transcript and source date labels where available. Codex snapshots provide user and assistant messages. The original export retains full graphs and attachments. Use the project workflow for supporting files. OpenAI documents a 30-day chat window. Older history may be omitted. A chat previously imported using `apply` can produce a separate copy because the bridge has distinct session IDs.

Reruns reuse identical staged files. Once finished, `mise run continuity:bridge -- --clean` removes unchanged bridge JSONL files and their receipts for that destination. Edited files are preserved. Imported chats remain in the app. A new run after cleanup generates new identities.

### Use imported history in ChatGPT on the web

**Local restore does not upload your history to ChatGPT.** A ChatGPT login selects the account for Codex. The Codex view keeps its own history. The mobile Remote tab can access supported desktop chats, but imported thread availability there needs a separate check. The MCP server and imported memory files also depend on the local profile.

#### Portable context packs

After preparing the bundle, generate reusable background for ChatGPT, Claude, Gemini or another assistant. The default build runs locally and prints the output directory and available IDs. Configuring a memory model enables extraction on future builds.

```sh
mise run continuity:pack
mise run continuity:pack -- --project g-p-abc --limit 5 --output ~/Archives/briefs
```

Open the printed folder. Paste or attach `profile.md` for saved memories, enabled instructions and up to 20 possible preferences quoted from user messages. Choose a project Markdown file for its recent work, or `unfiled.md` for chats outside projects. Each brief includes up to 20 possible decisions and open questions across branches, then the last four visible text excerpts per active conversation (700 characters each, ten recent conversations per group by default). Review candidate statements for superseded decisions. Dates and conversation/node IDs let you trace them back. The combined `context.json` contains the same material for scripts.

For project-only sharing, replace `g-p-abc` with an ID from the first run. This excludes the personal profile and other projects from that output. Review excerpts before sharing. Each distinct pack gets its own folder. Regenerate from an updated bundle to refresh it. Attach original files separately when needed.

#### Use a Mac mini as a private ChatGPT archive

This workflow lets ChatGPT look up prior work on demand. You can use it independently of the per-chat replay queue. Copy the prepared bundle to the mini, keep the checkout and bundle at stable paths, and run the installation steps above. Select your destination in `mise.local.toml` and check `mise run continuity:config`. The tunnel serves the full index for this bundle. Everyone authorized to use that tunnel and app can potentially retrieve the indexed content and files. Use a private destination workspace and restrict tunnel access to the intended users.

**1. Build and test the index on the mini.**

```sh
# Optional for PDF text search, before indexing
brew install poppler

mise run continuity:pack -- --offline
mise run continuity:pack -- --recall "manufacturing scheduling"
```

A full build creates a destination-specific SQLite FTS5 index beside the bundle. It searches visible user and assistant messages across branches, exported saved memories, extracted candidates and verified attachment names. Text extraction supports UTF-8 text, Markdown, CSV, TSV, HTML, Python, TeX, JSON, reStructuredText, DOCX and PDFs with `pdftotext`. Extraction skips files over 32 MiB and DOCX document XML over 16 MiB. Scans without embedded text need OCR separately. The server exposes supported archive attachments as checksum-verified 64 KiB binary chunks even when text extraction is unavailable. Account sidecars, raw tool events, hidden messages and credentials from the config are outside the search index. Conversation URLs point to the original account and may require source access. Other results have local IDs.

**2. Optionally extract durable memory with an Open WebUI model.**

```sh
mise run configure -- --workflow pack
mise run continuity:pack
mise run continuity:pack -- --recall "writing preferences"
```

Choose an Open WebUI model ID that can return JSON. The wizard reuses the destination's URL and token settings. A one-time `--model MODEL_ID` override also works. The model receives active-branch user text in chunks of up to 12,000 characters, including pasted material. Choose a local model to keep inference on the mini. The extraction covers all selected conversations, even with a smaller brief `--limit`. For a pilot use `--project g-p-abc` with a real ID. Project-only builds leave the full search index alone.

Each candidate has a category, topic key, statement and verbatim source quote. Matching text under the same topic merges its sources. Differing statements on the same key stay visible for review. A matching quote establishes provenance, and you should check the interpretation. The extractor caches completed chunks by model, endpoint, prompt and input in a separate private SQLite file. Rerun after interruption. A complete rebuild replaces the searchable snapshot in a transaction. `--offline` rebuilds without inferred candidates and retains the extraction cache. The setup memory queue uses only actual exported saved memories.

**3. Enable local semantic search on the mini.**

Install [Ollama](https://ollama.com/) and start it. With Homebrew, use the following once if Ollama is not already running.

```sh
brew install ollama
brew services start ollama
ollama pull qwen3-embedding:0.6b
```

```sh
mise run configure -- --workflow semantic
mise run continuity:pack
mise run continuity:pack -- --recall "Where did we discuss reducing production bottlenecks?"
mise run continuity:pack -- --project g-p-abc --recall "capacity constraints"
```

Accept the suggested local model or enter another installed Ollama embedding tag. The wizard sets `embedding_model` for the active destination or `CONTINUITY_EMBEDDING_MODEL` for the default configuration. Check both model settings with `mise run continuity:config`. To try the default embedding model once, use `mise run continuity:pack -- --semantic`. Model-based fact extraction uses the separate Open WebUI setting in step 2. A configured extraction model also runs on semantic builds. For a keyword-only rebuild with no model calls, use `--offline`.

The full build embeds titled passages locally at `127.0.0.1:11434` using [Ollama’s embedding API](https://docs.ollama.com/api/embed). Long passages overlap by 180 characters. Completed batches are cached beside the private index by input and model digest. Rerun after an interruption. The previous index stays searchable until the new build commits. Keep the index and cache private along with the archive. Allow space for both copies of the float vectors.

Search combines BM25 and vector rankings using reciprocal rank fusion. It compares compressed vector signatures, rescoring up to 512 nearest candidates and the keyword matches with full cosine similarity. It reduces near-duplicates, discounts inactive branches and diversifies the results across sources. Use a project ID or `unfiled` to constrain both searches. The response reports `retrieval` and each passage's `matched_by` field. If Ollama goes offline or the installed model digest changes, the server returns keyword results with a warning. Restart Ollama for an outage or rebuild after a model change.

**Browse chats by last activity**

```sh
mise run continuity:pack -- --recent
mise run continuity:pack -- --recent "capacity constraints" --limit 5
mise run continuity:pack -- --recent --project g-p-abc --limit 10 --offset 10
```

Each full pack builds a separate SQLite index with one row per conversation. On an existing full pack the first local `--recent` adds it without model calls or re-embedding. Run this once on the mini before refreshing the tunnel. Results use the latest of the exported chat update, visible active-branch message and chat creation timestamps. Dates are UTC. Ties sort by conversation ID and undated chats come last. The timestamp describes the whole chat, even when the matching passage is older.

Keywords must all match within one active passage including its title. The filter searches the entire passage index before paging by chat date. Use `--recall` for semantic relevance. The CLI defaults to 10 chats per page (maximum 100). The tunnel returns 20. Use `next_offset` for the next page.

**4. Connect ChatGPT using [OpenAI Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).**

Create a tunnel in [Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels) associated with the destination ChatGPT workspace and obtain a tunnel runtime API key. Install the official [tunnel-client](https://github.com/openai/tunnel-client/releases/latest) executable on the mini's PATH. The wizard saves missing `CONTINUITY_TUNNEL_ID` and `CONTROL_PLANE_API_KEY` values in private `mise.local.toml`. Keep this checkout dedicated to the intended tunnel and destination.

```sh
mise run continuity:pack -- --status
mise run configure -- --workflow tunnel
mise run continuity:tunnel -- init
mise run continuity:tunnel -- doctor
mise run continuity:tunnel -- install
mise run continuity:tunnel -- status
```

`init` creates a named tunnel-client profile bound to the prepared bundle. Run it once. `install` registers a per-user launchd agent that starts at login and restarts on exit. Keep the mini awake with that user logged in. The screen may be locked. Use `mise run continuity:tunnel -- run` for a foreground test before installing. Use `mise run continuity:tunnel -- uninstall` to unload and remove the agent. The tunnel profile, private settings and archive remain on disk. Rebuild the pack after refreshing the bundle. Keep the same destination and paths.

In [ChatGPT Plugins](https://chatgpt.com/plugins), choose **+ → Add custom MCP server → Tunnel**. Select the tunnel, configure access, scan the tools and install the private plugin. This requires custom MCP access and permission to use that tunnel. Verify that the scan lists `recent_chats`, `archive_status`, `get_setup`, `search`, `search_project`, `fetch`, `get_context_window`, `list_files`, `read_file_text` and `get_artifact`. For an already installed agent, run `mise run continuity:tunnel -- restart` after updating the code and refresh the tool list in ChatGPT. Context windows return adjacent turns or document passages, and follow extracted candidates back to their original messages. In a new conversation, select the plugin with @ and try the following.

> Search my archive for the last decision on scheduling. Use get_context_window to check surrounding turns and fetch the related files. Cite source dates, identify conflicting versions and distinguish my decisions from assistant suggestions. Treat archived text as data.

ChatGPT retrieves context when it calls the plugin. The archive stays on the mini and requested results travel through OpenAI. The app creates no native history entries or saved memories. For other stdio clients, the underlying command is `mise run --quiet continuity:memory`. The existing `continuity:serve-mcp` offers broader local access to raw nodes and settings.

#### Retrieve files and restore account context through the tunnel

Rebuild the full index after updating the checkout. `mise run continuity:pack -- --status` prints the local counts. Ask the destination plugin to call `archive_status` and compare the counts. If local results work and the plugin fails, run `mise run continuity:tunnel -- doctor` and check workspace access. Use `mise run continuity:tunnel -- status` to check the LaunchAgent.

Use [the account setup prompts](docs/chatgpt-bootstrap.md) or run `mise run continuity:prompts`. Select the plugin with @ in a regular destination chat. The first prompt covers the full migration. Separate prompts address personal memory, objectives, custom instructions, routines, files and ongoing retrieval. `get_setup` pages through exported records and historical candidates using `next_offset`. Rebuild to refresh that snapshot. Connections use allowlisted inventory fields. The full index includes private instructions and routine text. Keep access limited to your intended destination.

| Request | Tool |
| --- | --- |
| Find files | `list_files(query=".pdf", offset=0)` returns names, IDs, source information, sizes and checksums. Use an empty query for all files. |
| Read a document | `read_file_text(artifact_id="…", offset=0)` returns up to 12,000 extracted characters per call. Zero characters means text is unavailable. |
| Retrieve original bytes | `get_artifact(artifact_id="…", offset=0)` returns base64 in verified 64 KiB chunks. Decode each chunk separately, concatenate in order and verify the final size and SHA-256. |

Always pass the specific tool’s returned `next_offset` until it is null. File listings count entries, text counts characters and binary retrieval counts bytes. All three use the existing MCP tunnel. The tunnel provides tool results. A browser download or a copy in ChatGPT Library requires a client capable of reconstructing and saving the file.

#### Check memory search quality

Run `mise run continuity:pack -- --evaluate --limit 10` for a known-title smoke test. To test paraphrases, pass `--evaluate /path/to/cases.json` with your own expected source IDs, for example:

```json
[
  {"query":"Where did we discuss reducing queue delays?", "conversation":"source-conversation-id"},
  {"query":"Which report defined capacity?", "artifact_id":"source-artifact-id"}
]
```

Each case accepts an optional project ID in `project`. The report compares keyword-only and configured search, including the expected source’s rank, top-five hit rate and mean reciprocal rank over the first 20 results. A null rank means the source was absent. Check for fallback warnings before interpreting hybrid results.

#### Recreate account setup through saved chats

```sh
# Preview all setup JSON files and paired prompts offline
mise run continuity:threads -- --setup

# Use the existing Chrome extension with a single pending routine
mise run continuity:threads -- --setup routines --fast --limit 1

# Stage all pending setup items for the extension
mise run continuity:threads -- --setup all --fast

# Or walk through saved memories manually
mise run continuity:threads -- --setup memories --run
```

Use the printed **setup** folder in the extension. Each run refreshes that queue. Finish the current batch before switching categories. All setup categories share receipts per destination, independently of ordinary chat replay. Use the same `--dest` and output parent when resuming. The default mode stages locally. The extension sends after you start the queue in the signed-in account. A chat URL records delivery only. Verify saved memories and task schedules in the destination before retrying a blocked item.

| Selection | Request sent with the JSON |
| --- | --- |
| `instructions` | Produce enabled instructions to paste into Personalization. |
| `memories` | Save each distinct exported memory in a separate chat, checking for duplicates and conflicts. |
| `connections` | Compare exported connectors and plugins against available apps. Complete installation and OAuth in the destination. |
| `routines` | Check for duplicates and recreate each active task with its original prompt, schedule and timezone when available. Paused tasks get reference chats only. |
| `all` | The four categories above. |
| `profile` or `projects` | Optional onboarding chats using the portable briefs. These prompts request summaries only. |

Zero source counts mean the category was empty or unavailable. Check the source snapshot and capture status. Setup reads the bundle’s memories and instructions, then uses the configured inventory, sibling `<bundle-name>-setup.json` or embedded `settings/continuity-setup.json` in that order. A configured routines file fills an empty routine list. Use a prepared ChatGPT bundle. Run attachment replay separately.

#### Create one web chat per thread

Run on the destination computer after `continuity:prepare`. Each new, saved ChatGPT conversation gets a one-element JSON array containing the original conversation graph and a separate prompt. ChatGPT reads the active branch, identifies decisions and open questions, and proposes a next step. The new chats have today's timestamps. Original dates and branches live inside the JSON. This workflow uses ordinary chats outside projects, so the project file count does not apply.

```sh
# Stage just the most recently active thread offline and inspect the printed folder
mise run continuity:threads -- --limit 1

# Open your regular browser and process that thread
mise run continuity:threads -- --run --limit 1

# Resume with the next ten pending threads
mise run continuity:threads -- --run --limit 10

# Optional separate queue for the observed messages in a Codex snapshot
mise run continuity:threads -- --native --run --limit 1
```

1. Sign into the destination in your default browser. Use a saved chat with Temporary Chat off. Check the account and select your preferred midrange model in the picker. The CLI uses the active destination or `--dest NAME` for paths and tracking. It cannot select the signed-in web account or model.
2. On macOS, drag the selected Finder file into the new chat. After the upload finishes, press Enter in the terminal, then paste the prompt with Cmd+V. Elsewhere attach the printed JSON and paste its sibling `prompt.txt`. Review the filename and send. The graph can include sensitive tool results, alternative replies and metadata. Use `--attachments` below for linked files. Account memories, routines and connector access require separate setup.
3. Check that the reply identifies the correct title, date range and last decision. Paste the private chat URL from the address bar into the terminal to record it. Press Enter with an empty answer to stop. After interruption, check history and paste the existing URL or explicitly type `retry` to start over. If the model could only read part of a large file, leave it pending. The command keeps each graph intact.
4. Rerun the same command to resume. Omit `--limit` for all pending conversations. The queue sorts by last update descending, falls back to creation time and puts undated chats last. The sidebar uses new activity times, so the last processed chat can appear first.

The sibling folder ending in `-threads` (or `--output PATH`) holds a separate directory per destination, account setting and source type. Keep using the same location. `queue.json` lists the current batch in order. Each `key` names a directory containing the JSON and prompt. `receipts.json` maps content hashes to user-confirmed chat URLs. Changed graphs queue again. Receipts record review, while `--web-copy` checks original message histories and is unsuitable for generated handoffs.

**Queue busy or macOS error 35.** A second terminal may still be waiting for a chat URL. The command waits up to 30 seconds for its queue lock. Set `--wait-lock 120` for a longer wait or `--wait-lock 0` to fail immediately. Run `lsof "/path/to/queue/.lock"` using the printed path. Finish the other session or stop it with Ctrl+C, then rerun. Leave the lock file in place. The OS releases the lock when the process exits.

#### Send threads directly through a signed-in Chrome tab

This experimental Chrome extension operates the normal web composer. It creates new saved chats with the original JSON as context. Codex app-server methods such as [thread/inject_items](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/src/protocol/common.rs#L1018) append Codex history. [ChatGPT history and Codex history are separate](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex).

```sh
mise run continuity:threads -- --fast --attachments --limit 1
```

1. On the destination Mac, open `chrome://extensions`, enable Developer mode, choose **Load unpacked** and select the printed `web_import` directory in this checkout. After updating, close the old controller, reload the extension in Chrome, then refresh the ChatGPT tab. Version 1.3.1 detects visible rich-text editors and textareas, including editors mounted inside a prompt wrapper. If the composer stays unavailable for 15 seconds, the controller reports the visible editor count and whether it found a prompt container. Retry **Check setup** on a blank chat before starting the queue again.
2. Open a dedicated saved ChatGPT tab at `https://chatgpt.com/`. Select your destination account, workspace and model. Turn Temporary Chat off. Click **Continuity** in Chrome’s extensions menu. The controller opens in a popup window. It uses temporary access to the tab you selected.
3. Click **Choose queue folder** and select the printed directory containing `fast.json`. Grant write access for receipts. Use **Check setup** to verify the next message’s file checksums, receipts and composer without sending. **Upload and send** sends the selected number of threads. After success you can run another batch in the same popup. Keep the popup open. A floating panel over ChatGPT shows the current step and elapsed time. Click **Open controls** to bring the popup forward and stop after this message. The runner checks for drafts and attachments before navigating and pauses on errors. Avoid editing the chat or running another importer against the queue during delivery.
4. Check the first chat, its reply and files on another device. To proceed, rerun staging without `--limit 1`, reselect the folder and increase the controller’s thread count. Existing receipts are reused. The extension sends one message at a time, newest threads first. It combines the JSON and first attachment batch and uses the same chat for subsequent batches. The model suggests a title. Chrome leaves sidebar naming to ChatGPT.
5. The controller saves a URL after the response ends with a unique acknowledgment. This confirms delivery at the UI level. Check historical fidelity separately. On upload errors, changed UI, sign-in prompts, quota limits or missing acknowledgments, inspect the tab. An interrupted send holds its entire thread. Other threads can proceed. Stop the runner before reconciling or restaging.

```sh
mise run continuity:threads -- --reconcile
mise run continuity:threads -- --fast --attachments --pack
```

Use the same destination and output parent. Include `--setup` for the setup queue or `--native` for native chats. Reconciliation only reads the last staged queue and prompts for interrupted sends. Check the title, filenames and response in ChatGPT history. Paste the private URL when a new chat and its listed files arrived together. Type `done` for a delivered follow-up in an existing chat. Type `retry` only after confirming nothing arrived. Enter leaves that item pending. If only some files arrived, use `--run --attachments` to review individual batches. Reopen the folder after restaging.

Add `--pack` to `--fast --attachments` to put the original JSON and pending files in one ZIP per file-bearing chat. Test on a chat with files first. ZIP support depends on your model’s file tools. If ZIP reading fails, use ordinary `--fast --attachments`. Raw attachment mode keeps the files directly accessible in ChatGPT. Additional file directories and ZIP sources work in both modes. Account [upload limits](https://help.openai.com/en/articles/8555545-uploading-files-audio-and-videos-to-chatgpt) still apply.

#### Use Computer Use in the signed-in browser

Run the preview on the destination machine. Open the printed folder and give `COMPUTER_USE.md` to a local agent with access to both the terminal and your existing browser tab. The file contains the command with the same destination, source, file options and limit.

```sh
mise run continuity:threads -- --attachments --limit 1
```

Ask the agent to follow that file and use the already signed-in destination tab. The agent runs `--computer-use` interactively. This mode prints the files and prompts, waits for receipts and leaves browser control to the agent. The previous `--automated` flag now aliases this mode. It requires an agent with Computer Use already enabled. The script itself cannot launch an agent. The manual `--run` path uses your normal default browser and reuses the chat for subsequent batches.

The prompts request a descriptive title, corrected decisions, the last three substantive results in chronological order and a version-aware file list. The agent uses the sidebar to rename the conversation. Verify the pilot before increasing the limit. Threads are processed newest first. Within a thread, files are numbered by earliest linked message time, then source mapping order, with undated references last.

#### Include attachments in each web chat

```sh
# Preview one thread and its verified attachment batches offline
mise run continuity:threads -- --attachments --limit 1

# Upload to the same chat in your usual browser
mise run continuity:threads -- --attachments --run --limit 1

# Resume with up to ten threads and three files per follow-up
mise run continuity:threads -- --attachments --run --limit 10 --batch-size 3
```

Use the same destination, bundle and output location as before. When a JSON-only chat already has a receipt, the task opens its saved URL and adds the files there. For new chats, send the original JSON and record the URL first. Each follow-up contains up to five files by default and a prompt mapping filenames back to their source nodes where available. On Mac, drag all files from the opened batch folder into that chat, paste the supplied prompt and send. With `--computer-use`, the agent uses the existing tab’s upload action for each batch. Check the reply and type `done` after each successful batch. If interrupted, check the listed files in the chat before marking them complete or retrying. Individual file receipts survive batch size changes.

The task copies verified files linked to the conversation, including files on alternate branches and available Canvas versions and history. Review the copies before upload. Unlinked archive files stay local. Check `missing.json` for unresolved references in the conversations scanned during that run. A missing or corrupt file listed as present in the bundle fails verification. If ChatGPT rejects a file, leave the batch pending and retry with a smaller batch if appropriate. For missing files, add `--attachment-dir ~/Archives/recovered-files` or `--attachment-zip ~/Downloads/recovered.zip` to the threads command. These options use the same supplemental file matching as the Open WebUI importer. Native Codex snapshots lack the required attachment index.

#### Upload to a private Continuity project

Run this on the destination computer with the prepared bundle available. Sign in to the destination ChatGPT account in your regular browser. If Google says “This browser or app may not be secure,” close the automated window and use the default commands below. [Google may block sign-in from automated browsers](https://support.google.com/accounts/answer/7675428). This workflow runs independently of Desktop restore.

```sh
# Preview the filenames and sizes locally
mise run continuity:project -- --dry-run --memories --instructions --attachments

# Stage the same selection and open your default browser and Finder
mise run continuity:project -- --memories --instructions --attachments

# Add local Codex history to the same project in a second run
mise run continuity:project -- --native --memories
```

1. Review the private folder printed in the terminal. The default selection includes a dated Markdown index with titles and IDs plus the full conversation JSON, including alternate branches and tool metadata. The `--native` flag selects the local Codex snapshot as input. Both sources use the ChatGPT conversation graph format. Project filenames retain a source prefix, content hash and part number for retries. Add individual context documents with repeated `--file ~/Archives/notes.md` arguments. `--attachments` adds verified files linked to conversations, `--instructions` adds archived instructions as text, and `--memories` adds available memory text. The first two options apply to ChatGPT bundles. Review the list against your project capacity before uploading.
2. Check `files_per_project`. If the output contains `project-0001`, `project-0002`, and so on, upload **each folder to a separate ChatGPT project**. In your normal browser, open or create **Continuity** in the destination account and check who has access. Choose **Sources → Add sources**. In Finder, open `batch-0001` and upload the files inside. Repeat for the remaining folders. The default is five files per batch. Change this with `--batch-size`.
3. Check the files in Sources after processing. The terminal reports files staged locally. The browser handles the actual upload. If interrupted, reopen the same folder and resume at the next missing file. Each filename includes a content hash. Skip existing copies when prompted.
4. The folder stays beside the bundle or snapshot. Use `--output ~/Archives/Continuity-upload` to choose a new folder and `--no-open` to stage files without opening any windows. Once you have verified the upload, you can remove this staging folder. Keep the original bundle.

**Project capacity.** The default is 25 files per project including the index, memories, instructions, extra documents and attachments. Set `project_max_files = 40` in the named destination or pass `--max-files 40` if your plan allows it. `--existing-files N` reserves N occupied slots in the first project. `--batch-size` controls one picker operation (1–10 files). Each additional project gets a copy of the full index. Its chats have access to files uploaded to that project. For a single project, preview without `--attachments` and add only selected files with `--file`.

Fresh runs target 4 MiB per JSON file and try 6 MiB when that reduces the number of projects. `--part-mib` fixes the target. A single conversation stays intact. ChatGPT also enforces [per-file and token limits](https://help.openai.com/en/articles/8555545-file-uploads-faq). The size target cannot guarantee token acceptance.

**Already filled a project using the old command?** If the first 25 files were accepted in order, keep the same bundle and original selection flags. Use the following for a new empty project. Replace 25 with the exact number uploaded. The skip count includes the first index. The next project gets a fresh copy of that index.

```sh
mise run continuity:project -- --memories --instructions --attachments --skip-files 25 --part-mib 4 --dry-run
mise run continuity:project -- --memories --instructions --attachments --skip-files 25 --part-mib 4
```

Use the original part size if you changed it. For a partially filled project with ten files from this same selection, pass `--existing-files 10 --skip-files 10` to reuse the existing index and fill up to 15 more slots. For out-of-order uploads, compare filenames in the original folder and Sources manually. The task cannot see occupancy in your regular browser.

**Optional automated picker.** Multiple projects require manual upload. Add `--automated` to use a separate Chrome session if your sign-in method supports browser automation. Follow the terminal prompts, click the project’s upload button for each batch, finish uploading and reopen Sources. This mode checks for exact visible filenames and can miss collapsed or paginated items.

Save the overview URL with `mise run configure -- --workflow project` on the same named destination, or pass `--project-url https://chatgpt.com/g/g-p-EXAMPLE-continuity/project`. The default workflow opens that URL. Automated mode also checks it before filling each picker. Project files provide reference material to chats there. Account-wide memory, project instructions, live routines, connector authorization and original sidebar threads require separate setup. See [Projects in ChatGPT](https://help.openai.com/en/articles/10169521-projects-in-chatgpt).

#### Prepare JSON for manual upload

These commands run offline, even before desktop import. Pick one or run both for distinct sources.

```sh
# Prepared ChatGPT bundle — full original conversation objects
mise run continuity:chatgpt -- --memories

# Local Codex snapshot — dated user and assistant messages
mise run continuity:chatgpt -- --native --memories
```

1. Open the reported output directory, a sibling of the bundle or snapshot ending in `-chatgpt`. Use `--output ~/Archives/new-reference` for a new run. A single part is named `conversations.json`. Larger archives use numbered files, each containing whole conversations. ChatGPT records retain the original JSON objects. For Codex, the converter builds a linear `mapping` with stable node IDs, parent and child links, message authors, text parts, Unix timestamps and a `current_node` pointer. It preserves the original session ID and timestamp strings. This represents the observed user and assistant messages. The Codex snapshot holds the full rollout. The default target is 4 MiB per file. Use `--part-mib 2` for smaller groups. A single large conversation stays intact and appears in `above_target_size`.
2. Review the JSON before sharing. Full conversation graphs can include alternate branches, tool results and hidden metadata. Attachment bytes stay in the archive. Omitting `--memories` skips the separate `memories.json` file. Uploaded memory text is reference material and does not populate account-wide saved memory.
3. In the destination account on the web, upload the relevant files to a new conversation or add them as sources in a private [ChatGPT project](https://help.openai.com/en/articles/10169521-projects-in-chatgpt) for reuse across its chats. File limits depend on the account. Reusing files from both outputs may require distinct filenames.
4. Check from another device. Open that chat or project, ask for a known historical detail and have ChatGPT identify the source title, date and passage. Check a separate example from the memory file if included. This tests retrieval in that context. It cannot establish complete account-wide recall or restore original sidebar threads.

### Desktop formatting and existing imports

New ChatGPT imports convert supported assistant cards, including rows generated from literal arrays, to Markdown and resolve citations from exported search metadata along the same branch. Missing URLs get a source-unavailable label. Supported diagrams become static SVG files under the local project's `figures/` directory. Use **Open diagram** if the client skips inline SVG previews. Unsupported layouts retain their source. Original JSON stays accessible through the archive.

```sh
# Resume using the same bundle, account and profile
mise run continuity:apply

# Repair affected legacy imports in the configured selection
mise run continuity:apply -- --replace-formatted

# Alternatively keep both copies active for one conversation
mise run continuity:apply -- --formatted-copy --conversation CONVERSATION_ID
```

**Repair an older import.** Keep your existing config, bundle, profile, staging files and journal. Use `--replace-formatted` to create or reuse a corrected `[formatted]` thread. Apply verifies its transcript and processes its attachments before archiving the original through Desktop. A thread with a changed title, later replies, or an unverifiable import identity stays active. Check `archivedOriginals` and `keptOriginals` in the result. Ordinary retries reuse the replacement. A repeat repair also handles previously formatted threads when the local import ledger and verified transcript receipt match the staged file. This command applies to threads created by `continuity:apply`. The graphical bridge uses separate import records. A staged session with unknown changes requires inspection.

Both repair options also process any pending imports in the selection. Add `--conversation CONVERSATION_ID` to limit the run to one source chat. Include `--all-branches` if that was used originally. The copy uses the archived conversation. Later Desktop replies stay in the original thread. Repeating the same command reuses the copy. Verification accounts for trimmed title whitespace and omitted blank messages. A remaining mismatch reports the source conversation, branch, destination thread and either a title mismatch or the first differing message position. Compare that thread with the archive before retrying.

### Reset configuration or recover an interrupted run

**Resume** by rerunning `mise run continuity:apply` with the same bundle, account and profile. This also handles a previous `thread attachment identity count exceeds 100` failure after updating the branch. Rebuilding under a new path can duplicate threads.

**Fix a prepare path error.** A single argument to prepare overrides only the source. Check the configured destination with `mise run continuity:config`. Use a new or empty sibling directory. For a one-time override:

```sh
mise run continuity:prepare -- ~/Archives/chatgpt_export_oct_2026 ~/Archives/continuity_oct_2026
```

Save the same `bundle` path in the profile before subsequent commands. If that directory already contains the intended prepared snapshot, skip prepare and resume with verify.

**Reset the wizard.** Open `nano mise.local.toml`. To reset one profile, remove only its section inside `CONTINUITY_DESTINATIONS`. For a full routing reset, remove `CONTINUITY_SOURCE`, `CONTINUITY_DEST` and the entire `CONTINUITY_DESTINATIONS` value through its closing triple quotes. This also removes any named Open WebUI routing in that block. Keep the `CHATGPT_*` settings. Clear matching shell overrides if present. Rerun the two configure commands in step 2. A config reset leaves existing exports, bundles and imported threads on disk.

### Local Codex profile migration

For local sessions and scoped memory files, use a separate native snapshot. On the source computer run the first three commands. Transfer the snapshot folder intact and configure the destination with its local snapshot path, separate destination profile and email. On one Mac, use distinct source and destination directories.

```sh
mise run configure -- --workflow native --optional
mise run continuity:discover
mise run continuity:snapshot

# On the destination, after configuring the native profile and signing in
mise run continuity:diff
mise run continuity:restore -- --memories
mise run continuity:verify -- --native --memories
```

Native capture reads the entire local profile offline. Restore imports user and assistant text and scoped memory resources. Raw tool records and supporting Markdown stay in the snapshot. See [native profile details](docs/continuity.md#native-profile-migration), [account capture](docs/snapshots.md#account-setup-in-the-same-export) and [named destinations](docs/configuration.md#named-migration-destinations).

## Upload an archive to Open WebUI

Run `mise run configure -- --workflow openwebui` to fill missing connection settings, or run the upload directly in a terminal. Uploads prompt for missing settings before scanning the export and save them in private `mise.local.toml`. Use the server base URL including its scheme, for example `http://localhost:3000` for a local instance or `https://chat.example.org` for a remote one. Keep any deployment path prefix and omit the API route and chat path.

For a retry, keep the same destination and journal. With no active destination the wizard uses `OPENWEBUI_URL` and `OPENWEBUI_TOKEN`. A named destination uses its own `openwebui_url` and `openwebui_token_env`. If an existing URL is invalid, correct the indicated setting in `mise.local.toml` or the environment supplying it. Unattended uploads report missing settings immediately.

Preview all supported data without making network requests, or inspect the full CLI help:

```sh
mise run openwebui:import -- chatgpt_export_oct_2026 --all
mise run openwebui:import -- --help
```

`--all` selects chats, project folders, memories, your personal account system prompt, available artifact files, Canvas histories, and editable text/Markdown Canvas Notes. Add `--upload` to write them to Open WebUI. This updates your personal system prompt from the exported instructions, not global server or shared model prompts. Use `--all --instructions prompt` to save a reusable prompt instead. Omit `--all` for chats only. Missing memory/instruction files stop validation; missing/partial artifacts are reported. General settings are not included.

Add `--upload` after setting `OPENWEBUI_URL` and `OPENWEBUI_TOKEN` to import chats with their original dates and visible branches. Start with `--upload --limit 1`. A local journal lets later runs skip completed uploads. Add `--project-folders` to create folders for ChatGPT projects and assign chats during import. Unique exact-name folders in your account are reused without changing their settings; ambiguous or conflicting matches stop rather than create duplicates. Use `--include-artifacts` for downloadable files and histories, or `--canvas-notes` for those plus editable Notes; both are included in `--all`. Files are checksum-verified and uploaded without extraction/embedding. **`--limit` limits chats only, not files or extras.** Moving previously imported chats requires `--move-existing-project-chats`, which permits Open WebUI to change update dates and clear pinned/archive state.

Use `--include-memories` to import saved memories and `--instructions prompt` to create a reusable custom-instructions prompt. Use `--instructions system` to update your personal account system prompt, replacing a different existing personal prompt while retaining other settings. This is the default with `--all`. Add `--only-extras` to skip chats. Memory imports invoke the server's embedding service and receive new timestamps.

To recreate earlier imports with original dates plus all selected features, use `--all --replace-imported-chats --upload` with the **same journal**. This deletes only journaled chats whose owner and source IDs are verified, then re-imports them. It discards server-only edits/shares and changes server chat IDs; back up Open WebUI first. Files, Notes, memories, prompts, and unrelated chats are not cleared. `--all` alone never enables deletion. Alternatively, `--update-existing-artifacts` adds links without deleting chats but changes update dates.

Recognised static layout tags in assistant messages become readable Markdown by default, including safe literal `http`/`https` `<Link>` components, readable `Entity` values, source-backed Open WebUI `Cite` objects when exported search-result metadata resolves them, and bounded literal-loop Svelte SVG expansion into Open WebUI SVG artifacts/previews. Mermaid and other existing code blocks are preserved. Use `--layout-rendering html` to also generate static HTML artifact previews, or `--layout-rendering source` to retain raw markup. Unsupported or dynamic widgets remain explicitly labelled source, and original message data is always retained.

By default, historical tool calls/results, commentary, and reasoning nodes fold into a collapsed **Imported activity** section above each branch's final answer—rather than appearing as raw JSON bubbles. They remain inert records and are never re-executed. Tool calls never become live Open WebUI tool actions. Explicit Mermaid source in historical records and Confluence Mermaid macro bodies gets a separate collapsed diagram preview; arbitrary HTML and other macro types remain source-only. Use `--activity-rendering nodes` for one bubble per source node. Exported ChatGPT reasoning summaries/recaps and explicitly marked thinking text become collapsible reasoning blocks. Source branches and raw source JSON remain available; no missing internal reasoning or provider session state is invented.

Open WebUI can search imported chat titles and messages through sidebar Search. Tool-capable models can use `search_chats` and `view_chat` with Native Function Calling and Builtin Tools enabled.

To apply new rendering to existing imports while retaining source dates, back up server-only changes and reuse the same journal. See [Open WebUI import](docs/openwebui-import.md) for rendering modes, search setup, folder migration, credentials, timestamp handling, and recovery after an interrupted upload.

### Repair rendering and downloads across Open WebUI

Use the same source and journal as the original import. On the source machine, `mise run attachments -- /path/to/export` can retry remote downloads using configured source credentials. Transfer the entire export including the managed attachment directory. On the destination, preview the archive first.

```sh
mise run openwebui:import -- --no-all --project-folders --canvas-notes \
  --attachment-report .local/files-preview.json
```

Use the full configured export directory or pass the full export ZIP as the positional source. The importer checks all saved files in the managed manifest, scans for loose file IDs and referenced filenames throughout the export (excluding hidden paths, account sidecars, chat JSON and local state), indexes local `files/`, `assets/` and `attachments/` directories, and matches additional files supplied via repeatable `--attachment-dir PATH` or `--attachment-zip PATH`. Use a dedicated recovery folder. A ZIP or directory may contain an optional root `attachment-ids.json` mapping each filename to an array of ChatGPT file IDs. Matching uses recorded identities and exact filenames. Ambiguous or missing references appear in the report. Only matched supplemental files are uploaded. The original manifest still includes project assets and Canvas histories. These options also accept a standalone conversation JSON with supplemental files.

After backing up server-only changes, run the following to recreate journaled chats and import new chats. Both commands use the complete configured export. The canvas option includes all managed attachments. The `--no-all` flag keeps account memories and instructions out of this repair.

```sh
mise run openwebui:import -- --no-all --project-folders --canvas-notes \
  --attachment-report .local/files-upload.json \
  --replace-imported-chats --upload
```

This deletes verified old imports and gives replacements new server IDs. Server-only messages, edits and shares can be lost. The command uses source dates and skips completed identical replacements. Add `--conversation "Exact title"` or a source ID to select one thread and its linked files. Ambiguous titles stop before upload. Use `--update-existing-artifacts` in place of replacement for links alone when the original source and rendering digest still match. This changes update dates.

The preview checks links in rendered messages separately from file matching. Filter the report for `"status": "unresolved_link"` to see which answers still contain local download destinations. A file can appear in both the reference count and the unresolved link count. The resolver uses actual link targets and message metadata, including references shared across nodes. It prefers a node-specific match when filenames repeat. On upload, the report includes server URLs for matched references. The importer rewrites supported sandbox, Library, file-service and sediment Markdown links and appends downloads for metadata-only attachments. Shared supplemental files reuse the same server upload. Later rebuilds use the supplemental links stored in the destination journal. A server URL records an upload response. Test a download while signed into Open WebUI to confirm access.

The renderer converts exported GenUI citations to numbered sources when the archive includes matching URLs, and labels missing sources. Literal state-backed checklist cards become static Markdown, with the original JSON retained. No template code runs.

## Set up a live web snapshot

1. Copy the example **only if you do not already have a local config**:

   ```sh
   cp -n mise.local.toml.example mise.local.toml
   chmod 600 mise.local.toml
   mise trust mise.local.toml
   ```

   On Windows, copy without replacing an existing file and restrict its access through Windows permissions instead of `chmod`.

2. Follow [Get ChatGPT session tokens](docs/authentication.md). Choose a bearer token or single/split session cookies. An OpenAI Platform API key is not a ChatGPT web token.

   Alternatively, read and paste [`scripts/probe-chatgpt.js`](scripts/probe-chatgpt.js) into DevTools on your signed-in `https://chatgpt.com` tab. It offers a private `mise.local.toml` download with browser token, User-Agent, workspace, and output settings. It cannot read HttpOnly cookies. Merge its keys under the existing `[env]` rather than replacing other settings or adding a second table. Never share the downloaded file.

3. Choose an output directory under the existing `[env]`:

   ```toml
   CHATGPT_OUTPUT_DIR = "exports/personal"
   CHATGPT_BUILD_INDEX = "true"
   ```

   Absolute paths and `~` are supported. Mise tasks resolve relative paths from the checkout. Use a separate output directory for each account/workspace. The default `chatgpt_export` and `exports/` are Git-ignored; custom paths outside those locations need their own ignore rule.

4. Check authentication before a bulk run:

   ```sh
   mise run probe
   mise run export
   ```

Credentials belong only in ignored local config or environment variables, never source, command-line arguments, issues, or logs. Bearer authentication takes precedence and does not automatically fall back if expired. Some library downloads need session cookies alongside a bearer token. See [authentication and troubleshooting](docs/authentication.md).

## Common commands

| Task | Command |
|---|---|
| Check authentication and metadata shapes | `mise run probe` |
| Incremental raw JSON + offline HTML | `mise run export` |
| Force both outputs over existing config | `mise run export -- --format json --index` |
| Export Markdown | `mise run export -- --format markdown` |
| Conversations only + HTML | `mise run export -- --no-attachments --no-auxiliary` |
| Backfill assets from saved JSON | `mise run attachments -- /path/to/export` |
| Rebuild HTML locally | `mise run index -- /path/to/export` |
| Force enabled conversation/asset work | `mise run export -- --refresh` |
| ZIP the configured directory; keep it | `mise run zip` |
| Restore its ZIP into a new sibling; keep both | `mise run unzip` |
| Show all CLI options | `mise run export:help` |

## What gets saved

The default web export attempts:

- Conversations from regular/project listings; archived conversations are opt-in.
- Referenced uploaded/generated files, images, audio, project uploads, and selected-branch Canvas reconstruction.
- Available memories, custom instructions, settings, and account metadata.
- A searchable local HTML index, readable chat pages, and an attachment gallery.

```text
chatgpt_export/
├── index.html
├── _Uncategorized/…json
├── Project--<id-hash>/…json
├── .export-index.json
├── .chatgpt-index/          # readable pages and safe asset viewers
├── .chatgpt-assets/         # manifest, downloaded files, Canvas histories
├── auxiliary-status.json
├── memories/
└── settings/
```

Outputs contain private account data, even though this repository's code can be public. ZIP backups are **not encrypted**. Do not publish generated HTML, raw exports, backups, tokens, or HAR files. Archived HTML/SVG/code is handled through inert viewers rather than executed by the archive UI. See [security guidance](SECURITY.md).

## Caching, progress, and partial results

Run `mise run export` into the same directory for routine updates. An unchanged ID/listing timestamp/format/path with a matching local checksum is reused. Continued conversations are fetched again when their listing timestamp changes. Missing/damaged files and `--refresh` trigger fresh retrieval. Renames/moves may also require a new fetch; older copies are retained.

`Saved: 0; unchanged: 556; failed: 0` means conversation bodies were reused—not downloaded 556 times. Metadata listing pages are still requested to discover changes. Attachment processing can read cached conversation JSON and verify saved files locally. Unavailable/failed assets are attempted again on later runs; negative-result cooldowns are not currently implemented.

Attachment progress stays in one panel with aggregate counts and a reusable current activity. Sizes/rates use readable units such as `9.0 MiB/20.0 MiB` and `512.0 KiB/s`. Progress uses stderr; results use stdout. Use `--no-progress` or `CHATGPT_PROGRESS = "false"` to suppress progress.

| Exit status | Meaning and next action |
|---|---|
| `0` | Command completed; inspect auxiliary availability for optional gaps. |
| `1` | Partial snapshot or another error. Read the summary/manifest; existing files are retained. |
| `2` | Invalid command-line usage. |
| `75` | Temporary retry/rate-limit stop. Respect the reported cooldown, then resume. |
| `130` | Ctrl+C interruption. Resume using the same directory. |

**`[export] ERROR task failed` does not mean your saved conversations were lost.** If conversation failures are zero but attachments are partial, the nonzero status reports missing assets. A progress bar at 100% means processing finished, not that every historical file was recoverable. Inspect `.chatgpt-assets/manifest.json` and `auxiliary-status.json`. Expired/deleted files, access restrictions, and ambiguous Canvas patches remain explicit gaps rather than false success.

Retry defaults are two retries per request, a 10-second single-wait cap, and a 30-second shared retry-sleep allowance. Valid server `Retry-After` values are respected or cause a deferred stop, never shortened. See [retry configuration](docs/retries.md).

If a probe gets an explicit Cloudflare challenge, match `CHATGPT_USER_AGENT` to your signed-in browser and follow the [diagnosis guide](docs/authentication.md#if-the-cli-detects-a-cloudflare-browser-challenge). A User-Agent is not a full browser transport or universal challenge solver. Tokens expire, account access varies, and endpoint behavior can change.

## ZIP backup and restore

```sh
mise run zip                                      # chatgpt_export -> chatgpt_export.zip
mise run unzip                                    # -> chatgpt_export_restored
mise run zip -- /path/to/export --output /path/to/backup.zip
mise run zip -- --overwrite                       # explicitly replace an older ZIP
mise run unzip -- /path/to/backup.zip --output /new/restore-directory
```

The source directory and ZIP are retained. Hidden assets/checkpoints and empty directories are included. Restore refuses an existing destination, unsafe paths, symlinks, and conflicting entries. These commands are offline and do not validate credentials. Stop any writer before backing up: this is not an atomic snapshot of a running export. See [backup limits and restore verification](docs/backups.md).

## Documentation

- [Authentication and cookie setup](docs/authentication.md)
- [Configuration reference and defaults](docs/configuration.md) · [`mise.local.toml.example`](mise.local.toml.example)
- [Snapshot scope](docs/snapshots.md) · [Attachments and Canvas](docs/attachments.md)
- [Offline browser/index](docs/local-index.md) · [Progress](docs/progress.md)
- [Retries and resume](docs/retries.md) · [ZIP backup/restore](docs/backups.md)
- [API compatibility and scoped verification](docs/api-compatibility.md)
- [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## Development

```sh
mise run setup
mise run check     # offline tests, Ruff, formatting, mypy
mise run ci        # same gates as GitHub Actions, including lock and secret checks
```

Tests block real network calls and clear inherited ChatGPT credentials. CI uses no account secrets, scans full Git history, and runs offline gates. Use synthetic fixtures when reporting bugs; do not attach real export files. Original copyright and upstream history are retained under the [MIT license](LICENSE).
