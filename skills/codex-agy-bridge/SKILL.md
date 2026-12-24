---
name: codex-agy-bridge
description: >-
  Route coding, debugging, refactoring, and code-review tasks in a workspace to
  the user's local Codex CLI/Desktop session (ChatGPT subscription), sync
  context with active Codex Desktop threads and memories, mirror active Codex
  sessions into Antigravity's workspace UI, and share persistent cross-client
  memories between Antigravity (writing/planning) and Codex (coding).
  Use whenever the user asks Codex/GPT to handle code, wants to continue work
  started in Codex Desktop, or asks to share/sync session context and memories
  across Antigravity and Codex.
---

# Antigravity ↔ Codex Shared Session & Memory Workflow (v4.2.3)

Antigravity is the **primary interface** for conversation, planning, research,
and writing/drafting, while local **Codex (ChatGPT subscription)** handles
coding, debugging, refactoring, and code review in the same workspace.

> **Plugin Namespace Note**: When installed as the `codex-agy-bridge` Antigravity plugin, MCP tools are exposed under server `codex-agy-bridge_bridge` (e.g. `mcp_codex-agy-bridge_bridge_codex_run`, `mcp_codex-agy-bridge_bridge_codex_fork_run`), whereas standalone `mcp_config.json` setups expose `codex-agy-bridge`. Runtime state and full session transcripts live externally in `~/.gemini/antigravity/codex-agy-bridge/` (or `$CODEX_AGY_DATA_DIR`).

## 1. Sync Valid Active Codex Sessions into Antigravity UI & Memory

Sync **only valid, active Codex client sessions** (never archived, subagent,
headless `exec`/automation, or empty threads):

### A. Automatic Shared-Workspace Bidirectional Sync & Silent Mirroring
Whenever the **same workspace directory** exists on disk and is established in **both** Antigravity (`~/.gemini/config/projects/*.json` or `conversation_summaries`) and ChatGPT / Codex (`~/.codex/.codex-global-state.json` `local-projects` / workspace roots, `config.toml` `[projects.*]`, or active interactive `state_5.sqlite` threads), `codex-agy-bridge` automatically discovers and bidirectionally syncs it with **zero manual binding**:
- **Symmetric Initial Pairing (Order-Independent)**: Whether the folder is opened in Antigravity first and ChatGPT hours later, or ChatGPT first and Antigravity later, as soon as both clients share the workspace directory, all valid top-level non-archived sessions (`>= 1` completed Q&A turn) from **both** clients pair and sync 1:1 automatically.
- **Single-Client Isolation & Longest-Path Ownership**: Workspaces opened in only one client never auto-create clutter in the other client; nested projects (`parent` vs. `parent/child`) route strictly to the deepest matching Antigravity workspace.

Manual CLI trigger (optional, for non-shared or explicit one-off sync):
```bash
node "$HOME/.gemini/config/plugins/codex-agy-bridge/bin/launch.mjs" --sync-lifecycle "<workspace_cwd>"
```

- **Silent Context-First Sync**: New Codex→Antigravity mirrors default to `--seed-mode silent` (empty idle conversations created instantaneously via `ConversationService/CreateConversation` without wasting an LLM turn). Full history & Codex delta turns are injected silently into model context (`systemMessage`) via `SessionStart` / `PreInvocation` hooks and transcripts archived at `~/.gemini/antigravity/codex-agy-bridge/transcripts/<thread_id>.md` (pass `--sync-to-agy "<cwd>" --seed-mode handoff` only if an explicit visible summary turn is desired).
- **Bidirectional Session Lifecycle, Branching, Cross-Workspace Move & Pure Undo Sync (`sync_session_lifecycle` / `⇄ 同步会话`, v4.1.1)**:
  - **Create**: New active Codex session → creates 1:1 silent Antigravity conversation; new non-mirror Antigravity conversation → creates 1:1 persistent Codex session via `codex app-server --stdio` (`thread/start`).
  - **Antigravity `Side question` → `Continue in a new conversation` (`v4.1.0`)**: Inline side-question popups (`trajectory_type == 22` / `side_question_cascade_ids`) are strictly excluded from hooks and mirroring; once promoted to a top-level conversation, inherited `metadata.tags` are disambiguated, pre-fork `.db` steps + side-question turns are unified, and a persistent 1:1 Codex fork (`thread/fork` `ephemeral=False, threadSource="user"`) is created at the exact fork turn with post-fork turns appended.
  - **ChatGPT Desktop `"分支到新聊天"` (`Branch in new chat`, `v4.1.0`)**: Cross-thread `forked_from_id` + multi-hop `history_base` ancestor segments are sliced at `end_ordinal_exclusive` / `end_byte_offset` without false revert flags and materialized disk-first into a 1:1 Antigravity session.
  - **Cross-Workspace Session Move & `"Remove from project"` (`v4.1.1`)**: Resolves idle two-phase (`pending.cwd` / `thread-project-assignments` / `projectless-thread-ids`) workspace moves from `.codex-global-state.json` (`local-projects[*].rootPaths[0]`). When moving between two shared workspaces (`WS_A → WS_B`), unprojected Antigravity turns are flushed first, a fresh 1:1 mirror is materialized in `WS_B`, and—once verified—the obsolete `WS_A` mirror is atomically deleted (true move, never leaving duplicates). When moving to projectless `Chats` or an unshared workspace, the source Antigravity session is detached non-destructively under Antigravity-Primary safety.
  - **Rename**: Renaming a conversation on either Antigravity or Codex Desktop propagates to the other client (`UpdateConversation` / `thread/name/set`).
  - **Archive / Delete (`v4.2.0` Bidirectional Edge-Triggered Archive)**: Archiving or unarchiving on **either** Antigravity or ChatGPT/Codex Desktop propagates symmetrically (100% non-destructive) and keeps the router panel clean; deleting in Antigravity propagates to Codex, whereas deleting in secondary ChatGPT detaches cleanly without deleting the primary Antigravity session.
  - **`GPT-6.3 Astra` / `Persistent` & `<=95s` Non-Destructive Fork Heartbeat (`v4.2.0`)**: Normalizes model display names (`GPT-6.3 Astra` -> `gpt-6.3-astra`) and reasoning tiers (`persistent`, `ultra`, `max`, `xhigh`, `high`, `medium`, `low`, `minimal`, `none`), propagates preset effort across all fork paths (`ephemeral_fork`, `ephemeral_seeded`, `ephemeral_fresh`), and enforces `<=95s` single-call heartbeat windows with `__AWAIT__` continuation instead of aborting long-running `persistent` tasks.
  - **Pure `"Undo to this point"` / `thread/revert` Sync, Zero-Tombstone SummaryStore & Chunk Rewind Isolation (`v4.1.4` – `v4.1.6`)**: Clicking `"Undo to this point"` in Antigravity or reverting turns in ChatGPT (even without sending a replacement message yet) immediately truncates/reverts the 1:1 partner session, `.db`, `transcript.jsonl`, `thread_history_1.sqlite`, and turn ledger in-place with zero UUID rotation and **zero same-UUID `DeleteCascadeTrajectory` calls** (preventing in-memory `s.deletedIDs` sidebar tombstoning), while schema-aware UPSERTing `conversation_summaries`, `conversations_fts` (header + chunked body index), `agyhub_summaries_proto.pb`, `JetboxWriteSummary`, and `UpdateConversationAnnotations` (plus automatic self-heal when `written_turns == 0`). On Antigravity 2.38+ chunked transcripts (`logs/chunks/transcript/*.jsonl` + tail `logs/transcript.jsonl`) and forked/native-rich `.db` sessions, historical chunk and pre-fork `REWIND` markers are strictly isolated from active rollback signatures and `.db`-materialized tail mirror turns are preserved across unloaded/loaded LS RAM and aborted Codex turns (`turn_aborted`).
- **Sub-Second Bidirectional Stop Sync (`Antigravity Stop -> ChatGPT Stop`, `v4.1.5`)**: Interrupting an active `/chatgpt` pass-through (`codex_run` / `codex_queue`) or `codex_fork_run` turn in Antigravity propagates cancellation in `<1s` via MCP `notifications/cancelled`, `--agy-hook stop`, live LS `GetConversation` `runState` polling, and a between-window `120s` orphan watchdog across `codex exec` child trees, open ChatGPT Desktop sessions (`codex-ipc` `thread-follower-clear-queued-messages` + `thread-follower-interrupt-turn`), and ephemeral `app-server` forks.
- **One-Click Switch & Sync Panel + Zero-Write Chronological Timeline Viewer & Non-Destructive DB Protection (`v4.2.1` – `v4.2.2`)**: Open the `ChatGPT 开关` MCP App (`chatgpt_router_panel`) to toggle between ChatGPT (Codex + original preset model) and Gemini, click `⇄ 同步会话` for workspace lifecycle sync, or click `🔄 同步展示 Codex 问答` (`app_read_codex_turns`, app-only pure-RO fast lane with `content: []`) to view turns chronologically **embedded or appended by Q&A timestamp** (`view="timeline"` default / `view="native"` toggle) with **zero writes** to Codex, Antigravity, or bridge databases. All sync/lifecycle paths enforce strict non-destructive protection for original Antigravity and ChatGPT underlying DB/rollout files (never overwrite, truncate, or delete existing native sessions or rows; at most insert missing turns ordered by Q&A timestamp). The drawer also provides `📥 无损写入会话库` (`app_set_route_mode` `action="sync_session_turns"`) for explicit single-session non-destructive timestamp insertion.
- **Bidirectional Rollback Sync & Non-Destructive Branch/Session Fallbacks (`v4.2.3`)**: Supports full Antigravity ↔ Codex rollback synchronization (`allow_cross_client_rollback=True` default; `False` preserves strict read-only refusal). Antigravity→Codex prefers a non-destructive `history_base` branch tip segment (never mutating `.jsonl.zst`) and falls back to creating a new forked Codex thread and rebinding when writer-locked, active, or protected. Codex→Antigravity prunes only undone `codex_mirror_*` steps and transcript mirror lines when post-native, and falls back to creating a new branched Antigravity session (leaving the original untouched) whenever rollback crosses native Antigravity turns or the target DB is read-only/protected. Also preserves inherited ancestor `agy_mirror_<parent8>` turns in `view="timeline"` and advances `sync_watermarks` idempotently when `ram_verified=True`.

### B. Full-History Retrieval & Memory-Only Sync (`codex_sync_workspace`, `codex_read_thread`)
When inspecting history on demand or updating shared memory without spawning UI threads:
- Call MCP `codex_sync_workspace(cwd=..., agy_conversation_id=...)` with its
  default strict filters (`include_archived=False`, `include_exec=False`,
  `include_subagents=False`, `skip_empty=True`, `prune_stale=True`,
  `bind_latest=True`), which also refreshes `transcripts/<thread_id>.md`.
- For a quick read-only overview, call `workspace_brief(cwd=...)`.
- To inspect any part of a Codex session across ALL segments (`.jsonl` + `.jsonl.zst`),
  call `codex_read_thread(thread_id=..., turn_start=..., turn_end=..., query=..., last_n_turns=0)`
  or read `~/.gemini/antigravity/codex-agy-bridge/transcripts/<thread_id>.md`
  directly via `read_file`. Also use `codex_list_threads(cwd=...)` and `codex_read_memories(cwd=...)`.

## 2. Delegate Coding Tasks to the Same Codex Thread & Preset Model

When the user asks for code implementation, bug fixes, test runs, refactoring,
or specifically asks to use ChatGPT/Codex for code:

1. **Two Execution Modes (Streaming vs. Standard MCP Tool)**:
   - **Live UI Streaming Mode (`--stream-run` via `run_command`)**:
     Recommended whenever the user wants to watch Codex's live streaming
     thoughts, progress updates, commands, and file edits scroll in real time
     inside the Antigravity UI terminal box:
     ```bash
     node "$HOME/.gemini/config/plugins/codex-agy-bridge/bin/launch.mjs" --stream-run --cwd "<workspace>" --prompt "..."
     ```
     (`$ANTIGRAVITY_CONVERSATION_ID` is read automatically from the shell environment.)
   - **Standard MCP Tool Mode (`codex_run`)**: Returns `final_reply` together
     with `prior_codex_direct_turns`, `prior_codex_direct_markdown`,
     `reasoning_steps`, `commands_run`, `file_changes`, `stream_timeline`,
     `formatted_stream_markdown`, `live_stream_log`, and `usage`.
     If the target thread is currently open in Codex Desktop (`active writer`),
     `codex_run` automatically falls back to `codex queue` + live rollout
     tailing (`used_queue_fallback: true`) and still returns `final_reply`.
     - **CRITICAL**: Whenever `prior_codex_direct_markdown` is non-empty, ALWAYS
       present those prior direct Codex Desktop turns verbatim above your
       current `final_reply` so the user sees what they directly asked/received
       in Codex Desktop inside this Antigravity window. Also present key
       execution steps alongside `final_reply`.
   - **Always pass `agy_conversation_id`** (the current Antigravity conversation
     ID, or explicit `thread_id` if known) when calling `codex_run` so the call
     routes to that conversation's exact 1:1 bound Codex thread.
2. **Automatic Preset Model & Effort Inheritance**:
   - `codex_run` automatically reads the target Codex thread's preset `model`
     and `reasoning_effort` from `~/.codex/state_5.sqlite` and runs with that
     exact model and reasoning effort unless you explicitly override them.
   - Default sandbox is `workspace-write`.
   - Pass `create_new=true` only when the user explicitly wants a brand-new
     Codex thread, or `thread_id="..."` to target another Codex thread.
3. **Live/Busy Codex Desktop Thread (`codex_queue`)**:
   - If the target Codex Desktop session is currently busy or you want to
     inject a follow-up directly into the Codex Desktop queue without running a
     blocking `codex exec resume`, call `codex_queue(cwd=..., prompt=..., agy_conversation_id=...)`.
4. **Code Review (`codex_review`)**:
   - For Git diff reviews, use `codex_review`.
5. Forward the user's question directly as-is (`prompt=<raw user question>`, `auto_inject_agy_context=false` by default — do not prepend verbose history wrappers or sync banners). Shared context is already synchronized quietly via hooks and persistent memories (`shared_memory_save`).

### 2.B. Same-Turn Bilateral Collaboration via Ephemeral ChatGPT Subagent (`同轮双边协作 · 零持久化分叉/新建子会话`)

When the user works inside an Antigravity conversation and asks, in **one turn**, for ChatGPT/Codex to take part of the work or produce a parallel version for comparison — e.g.
"调用ChatGPT完成…", "ChatGPT也出一版介绍", "和ChatGPT对比…", "让ChatGPT负责X，你负责Y", coding / debugging / tests / verification,
or explanation / writing / analysis / translation / polishing sub-tasks:

1. **Launch a Collaborator Subagent (`invoke_subagent`)**:
   - Call `invoke_subagent(TypeName="self", Role="ChatGPT Fork Collaborator", Prompt=...)`.
   - The Prompt must contain: the user's full original request, the exact sub-task assigned to ChatGPT, what the mainline (you) is doing (to avoid overlap), and the call arguments `cwd`, `agy_conversation_id` (the **parent/main** conversation ID — never the subagent's own), and `thread_id` (if a 1:1 main thread already exists).
   - **Model reminder to ChatGPT (v4.1.2, Reading A)**: Include ONE sentence in the Prompt telling ChatGPT which model and reasoning effort the Antigravity main session is using (e.g. `协同提示：当前调用你的 Antigravity 主会话正在使用模型 `Gemini 4 Carbon`，推理强度 `high`。`), and have the subagent pass `agy_model` / `agy_reasoning_effort` to `codex_fork_run` (or omit them: the bridge auto-fills them from `agy_conversation_id` via the hook-recorded `modelName` and injects that same sentence (`agy_peer_notice`) into the child's `developerInstructions`).
   - After launching `invoke_subagent` (and completing any independent mainline work), **end your turn immediately** and wait for the real subagent wakeup — never role-play or fabricate `<SYSTEM_MESSAGE>` blocks.
2. **Subagent calls `codex_fork_run` only**:
   - **Bound Session (`ephemeral_fork` / `ephemeral_seeded`)**: When `agy_conversation_id` already has its own 1:1 Codex main thread, `codex_fork_run` forks that thread (`thread/fork {ephemeral: true}`), injects any unprojected Antigravity delta turns, and inherits its preset model / reasoning effort.
   - **Turn-1 Brand-New Unbound Session (`ephemeral_fresh`)**: On Turn 1 of a brand-new Antigravity session before `Stop` Hook creates its 1:1 ChatGPT thread, `codex_fork_run` never hijacks workspace-default (`agy_conversation_id=''`) bindings from older sessions; instead it launches a zero-persistence `ephemeral_fresh` subagent (`thread/start {ephemeral: true, threadSource: "subagent"}`) inheriting default Codex config settings.
   - While `in_progress == true`, immediately call again with the returned `fork_id` and `prompt="__AWAIT__"` until `status` is `completed` / `aborted` / `failed` (`"__ABORT__"` interrupts). Then verify `file_changes`, `commands_run`, `final_reply` and return a structured report.
   - **Model reminder back to the main session (v4.1.2, Reading B)**: The report's FIRST line must be ONE sentence stating the ChatGPT ephemeral sub-session's `resolved_model` and `resolved_effort` — simply quote the returned `model_effort_notice` (`本次协作模型信息：Antigravity 主会话使用 `…`（推理强度：`…`），ChatGPT 临时子会话使用 `…`（推理强度：`…`）。`).
3. **Merge into ONE unified answer**:
   - The mainline works on its own part in parallel, then merges the subagent's report into a single final reply (optionally labelled "ChatGPT 子会话贡献").
   - The final merged reply must contain **one simple sentence** reminding the user of both the Antigravity main session's model/effort and the ChatGPT ephemeral sub-session's model/effort (use `model_effort_notice` verbatim; never more than one sentence).
   - The Antigravity `Stop` hook creates (on Turn 1) or updates the 1:1 ChatGPT main thread with **strictly** that single unified Q&A turn (`.jsonl` + `thread_history_1.sqlite` + `state_5.sqlite` + non-destructive IPC refresh).

Guarantees:
- `ephemeral_fork`, `ephemeral_seeded` (fallback when upstream `thread/fork` is unavailable, reporting `history_truncated: true` whenever the main ledger exceeds the seed cap), and Turn-1 `ephemeral_fresh` sessions are **100% zero-persistence** (`persisted: false`, `main_thread_touched: false`, 0 `state_5` rows, 0 `.jsonl` rollouts, 0 `codex.db` sidebar entries, never mirrored by lifecycle Phase B).
- **Hard Server-Side Guard (`routed_via_ephemeral_fork`)**: Even if a model ignores `PreInvocation` and calls `codex_run` (with or without `ephemeral=true`) or `codex_queue` inside an active `"gemini"`-mode Antigravity conversation (not `/chatgpt on` and not `/chatgpt <prompt>`), the MCP server automatically intercepts it within a `<=95s` single-call monotonic heartbeat window—returning the partial result or `in_progress: true` + `fork_id` for seamless `codex_fork_run(..., prompt="__AWAIT__")` continuation without ever aborting long tasks—and marks `fork_routed_agy_turn` so `Stop` Hook never drops the parent's unified comparison/merged answer as an echo.
- Antigravity subagent conversations are ignored by every bridge hook (no `active_agy_conv` overwrite, no ingest, no mirrors).
- **Never** call `codex_run` / `codex_queue` on the bound main thread for same-turn collaboration. Plain `codex_run` (§2) is reserved for `/chatgpt on`, `/chatgpt <prompt>`, or explicit standalone pass-through delegation.

## 3. Share Persistent Memories Across Both Clients (`shared_memory_save`)

Whenever either client establishes something both sides need—such as:

- Architectural decisions, API contracts, file/module responsibilities
- Paper/article terminology, claims, experimental metrics, or dataset splits
- Cross-session project syntheses, user preferences, or known pitfalls

Call `shared_memory_save` with `workspace=<cwd>`, `source_client="antigravity"`,
concise `title`, `content`, `category`, and an optional `dedup_key` (for
idempotent updates without creating duplicate rows). Both Antigravity and Codex
read and write this same memory store.

## 4. Full-Automatic Silent Context & Bilateral DB Sync

Shared conversation context, memories, and session lifecycle stay synchronized automatically without cluttering chat UIs:

- **Automatic `~/.codex` First-Launch Pairing**:
  On first MCP `initialize` or `SessionStart`, the plugin non-destructively pairs `~/.codex/config.toml` and `~/.codex/hooks.json` so Codex Desktop/CLI automatically shares memories and bidirectional context deltas.
- **Automatic Database, Lifecycle & Hash-Tracked Turn Sync**:
  Antigravity hooks (`SessionStart`, `PreInvocation`, `Stop`), Codex hooks
  (`UserPromptSubmit`, `Stop`), and `workspace_brief` keep `conversation_turn_ledger`,
  `shared_memories`, `transcripts/<id>.md`, and session lifecycle (create/rename/archive/delete)
  automatically synchronized across both clients, including detecting in-progress
  Codex turns whose `content_hash` updates when finished.
- **Silent Context Injection into Model Prompt (`systemMessage`)**:
  Whenever Codex or Antigravity adds turns or shared memories, `SessionStart` /
  `PreInvocation` / `UserPromptSubmit` hooks inject them silently into model context
  without appending visible sync banners on every turn (only explicit `/chatgpt on|off|status`
  mode switches display a UI confirmation card).

## 5. Codex-Style Next-Step Suggestions (`codex_next_step_suggestions`)

- `workspace_brief(cwd=...)`, `build_full_codex_handoff`, and Antigravity
  `SessionStart`/`PreInvocation` hooks automatically read Codex Desktop's live
  next-step suggestions from `~/.codex/ambient-suggestions/*/ambient-suggestions.json`.
- When presenting follow-up suggestions at the end of a completed turn, surface concise, directly actionable `[1]` and `[2]` options aligned with the synchronized workspace state.
