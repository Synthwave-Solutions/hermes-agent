# 11. Memory

The engine has two kinds of memory:

- **built-in memory**: two small Markdown files per profile, always available;
- an optional **external memory provider** plugin (at most one active at a time), which can add its own
  prompt block, tools, prefetch and end-of-session processing.

Session history itself is not "memory"; it lives in `state.db` and is searchable with `session_search`
([chapter 8](08-sessions-and-state-db.md)). Upstream long form:
`website/docs/developer-guide/memory-provider-plugin.md`.

## 11.1 Built-in memory

`tools/memory_tool.py`:

- one `memory` tool with `add`, `patch` and `remove` actions, or a batch `operations` list;
- two files in `<HERMES_HOME>/memories/` (`get_memory_dir`): `MEMORY.md` (agent notes) and `USER.md`
  (user profile); a trusted adapter can override the directory per person;
- character limits from config: `memory_char_limit` (default 2200) and `user_char_limit` (default 1375);
- the `memory` tool is an agent-level tool, intercepted before the registry
  (`agent/inline_tool_executors.py`).

Both files enter the system prompt as a **snapshot frozen at session start** (`_memory_parts` in
`agent/system_prompt.py`). Writes during the session go to disk but do not change the cached prompt; the new
content is visible from the next session or after compaction rebuilds the prompt.

## 11.2 External memory providers

`agent/memory_provider.py` defines the `MemoryProvider` abstract class (required: `name`, `is_available`,
`initialize`, `get_tool_schemas`; optional hooks include `system_prompt_block`, `prefetch`, `queue_prefetch`,
`sync_turn`, `handle_tool_call`, `on_turn_start`, `on_session_end`, `on_session_switch`, `on_pre_compress`,
`on_delegation`, `on_memory_write`, `shutdown`). `agent/memory_manager.py` orchestrates: built-in memory
always runs, plus at most one external provider selected with `memory.provider`.

Discovery (`memory-provider-plugin.md`): bundled `plugins/memory/<name>/` (only `byterover` and `retaindb` at
this commit), user `$HERMES_HOME/plugins/<name>/`, project plugins (opt-in), and the
`hermes_agent.memory_providers` entry point. Discovery never imports a provider; only the selected one is
loaded. More providers are listed in `plugin-catalog/`.

```mermaid
sequenceDiagram
    participant A as AIAgent
    participant MM as MemoryManager
    participant BI as built-in store (MEMORY.md, USER.md)
    participant EP as external provider

    A->>MM: session start
    MM->>BI: load snapshot for the prompt
    MM->>EP: initialize, system_prompt_block
    loop each turn
        A->>MM: on_turn_start, prefetch
        MM->>EP: prefetch relevant memories
        A->>MM: memory tool or provider tool calls
        MM->>BI: write files (prompt snapshot unchanged)
        MM->>EP: handle_tool_call, sync_turn
    end
    A->>MM: before compression
    MM->>EP: on_pre_compress (checkpoint)
    A->>MM: session end, eviction or shutdown
    MM->>EP: on_session_end, shutdown
```

## 11.3 When memory work happens

- **Before compression:** `MemoryManager.on_pre_compress` is called from `agent/conversation_compression.py`;
  with `compression.checkpoint_required: true` compaction fails closed unless the provider completes a
  checkpoint ([chapter 7](07-compression-and-recovery.md)).
- **On session rotation** (`/new`, compression into a new session): `AIAgent.commit_memory_session`
  (`run_agent.py`) calls `on_session_end`; the CLI hands this to an async boundary flush
  (`hermes_cli/cli_session_mixin.py`).
- **At session end, eviction or shutdown:** `shutdown_memory_provider` (`run_agent.py`) runs `on_session_end`
  and `shutdown_all`. The caller binds the owning profile's scope first (for example the gateway's
  `_run_release_in_profile_scope`); the agent derives its home from its session database path, never from
  `os.environ` (`agent/AGENTS.md`).
- **After a turn:** `agent/background_review.py` may start a separate review fork that writes memory and
  skills.
- Provider background work starts through `memory_provider.py::spawn_context_thread` so the profile scope is
  carried along.

## 11.4 Who gets memory

| Run | Built-in memory | External provider | Background review |
|---|---|---|---|
| Interactive chat (CLI, gateway, WebUI) | yes | yes when configured | yes |
| Subagent | leaf children have no `memory` tool (role rules, [chapter 6](06-subagents-and-delegation.md)) | no (`skip_memory=True`) | not traced |
| Cron job (this fork) | yes | yes (`skip_memory=False`) | no (`skip_background_review=True`) |

`skip_memory` only skips the external provider; the built-in store is still loaded when the `memory`
toolset is enabled (`agent/agent_init.py`). The area guides still describe cron as `skip_memory=True`; the
code at this commit (`cron/scheduler.py`) passes `False`.

## 11.5 Session search

`tools/session_search_tool.py` gives the model recall over past conversations with no LLM call: discovery
(FTS5 search deduplicated by lineage), scroll, read and browse modes over `messages_fts` and
`messages_fts_trigram` in `state.db`. The system prompt tells the model to use it before asking the user to
repeat context (`SESSION_SEARCH_GUIDANCE` in `agent/prompt_builder.py`).
