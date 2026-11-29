# 3. Prompt construction

The engine separates two kinds of prompt content:

- the **cached system prompt**, built once per conversation, persisted in `sessions.system_prompt` and
  reused byte for byte on every later turn;
- **per-turn and per-call additions**, which ride the user message or are injected at API-call time and
  never change the cached prefix.

This split exists for prompt caching: providers reuse the longest identical prefix of a request, so a
changing system prompt multiplies cost. Upstream long form:
`website/docs/developer-guide/prompt-assembly.md` (note: its prose is partly older than the code; where
they disagree, this chapter follows `agent/system_prompt.py`).

## 3.1 The three tiers

`agent/system_prompt.py::build_system_prompt_parts` returns three strings that
`build_system_prompt` joins in this order: `stable`, `context`, `volatile`. The order puts the parts
that change least first, so a longest-prefix cache keeps as much as possible.

```mermaid
flowchart TB
    subgraph stable["stable tier"]
        s1["identity: SOUL.md or DEFAULT_AGENT_IDENTITY"]
        s2["help guidance (skill_view pointer variant)"]
        s3["tool and model guidance (_guidance_parts)"]
        s4["pinned auto-load skills (_auto_load_parts)"]
        s5["coding operating brief prefix (_coding_parts)"]
    end
    subgraph context["context tier"]
        c1["caller system_message"]
        c2["project context files (.hermes.md, AGENTS.md, CLAUDE.md, .cursorrules)"]
        c3["git workspace snapshot and workspace guidance"]
    end
    subgraph volatile["volatile tier"]
        v1["skills index (available_skills)"]
        v2["MEMORY.md and USER.md snapshots"]
        v3["external memory provider block"]
        v4["plugin sections anchored after memory"]
        v5["active profile line"]
        v6["date line (day granularity)"]
        v7["runtime environment block (host, home, cwd)"]
    end
    stable --> context --> volatile
```

Notes taken from the code:

- The skills index leads the volatile tier because skills are runtime-mutable. An unchanged index stays
  inside the reused prefix; a changed one re-prefills from there (comment in
  `build_system_prompt_parts`).
- The profile line names the home path, so it is volatile; the stable prefix stays identical across
  every profile on the host.
- The date line is date-only (`_timestamp_line`) so the prompt is stable for a day.
- The runtime environment block is always last and is delimited by `RUNTIME_ENVIRONMENT_HEADING` and
  `RUNTIME_ENVIRONMENT_END` from `agent/prompt_builder.py`. `_stored_prompt_matches_runtime` in
  `agent/conversation_loop.py` reads this block to decide whether a stored prompt is still valid for the
  current host and working directory.
- Sessions without a workspace snapshot keep the trailing coding guidance in the stable tier.
- Platform hints (`PLATFORM_HINTS` in `agent/prompt_builder.py`, overridable per platform through the
  top-level `platform_hints` key in `config.yaml`) are resolved at build time and are byte-stable for a
  fixed config. Cron agents additionally get the delivery channel's hint (`_cron_delivery_hint`).
- Model-family guidance is gated on the model name, for example `TOOL_USE_ENFORCEMENT_MODELS` and
  `EXECUTION_GUIDANCE_MODELS` in `agent/prompt_builder.py`.

## 3.2 Project context files

`agent/prompt_builder.py::build_context_files_prompt` loads **one** project context type, first match
wins:

1. `.hermes.md` or `HERMES.md` (walking up to the git root),
2. the `AGENTS.md` chain (git root down to the cwd),
3. `CLAUDE.md` (cwd),
4. `.cursorrules` plus `.cursor/rules/*.mdc` (cwd).

`SOUL.md` from the active `HERMES_HOME` is independent and always included unless it already filled the
identity slot. Each file is security-scanned (`_scan_context_content`, warn and load, never block) and
capped (`_truncate_content`, cap scaled from the model context window, `context_file_max_chars` override).
Discovery is skipped when the working directory fell back to the Hermes install tree, so the engine never
loads its own `AGENTS.md` as project context. A safe-worker policy returns no context files at all
(`agent/safe_worker_policy.py`).

Context files load from the cwd **at session start only**. Subdirectory `AGENTS.md` hints discovered
later are appended to tool results (`agent/subdirectory_hints.py`, capped at 32 000 characters), never to
the system prompt.

## 3.3 Skills index

`agent/system_prompt.py::_skills_prompt` returns an empty string unless one of `skills_list`,
`skill_view` or `skill_manage` is available. Otherwise it calls
`agent/prompt_builder.py::build_skills_system_prompt`, which renders an `<available_skills>` block
grouped by category. Two mechanisms keep it compact:

- the coding posture (`agent/coding_context.py::coding_compact_skill_categories`) demotes non-coding
  categories to names only;
- the fork's usage-aware demotion (`agent/skill_index_focus.py::compact_categories`, active when
  `skills.index_mode` is `"usage"`) demotes large categories that are rarely opened.

Names are never hidden. When the skill set changes mid-session, the stored prompt is not rebuilt; instead
`agent/skills_index_delta.py` (called from `build_turn_context`) sends a one-shot note on the per-turn
user-message channel. The index converges at the next rebuild (compaction). See
[chapter 10](10-skills.md).

## 3.4 Memory blocks

`_memory_parts` adds the built-in `MEMORY.md` and `USER.md` snapshots (when enabled) and the external
memory provider block from `agent/memory_manager.py::build_system_prompt`. The provider block is only
added when the provider's tools are exposed to this agent (`memory_provider_tools_exposed`), so the prompt
never advertises tools the toolset configuration removed. Memory snapshots are frozen for the session:
writes during the session update the files, not the cached prompt. See [chapter 11](11-memory.md).

## 3.5 Per-turn and per-call layers

These never touch the cached prompt:

| Layer | Mechanism | Source |
|---|---|---|
| Gateway turn notes | appended to the user message | `agent/turn_context.py::consume_gateway_turn_context_notes` |
| Surface switch note (desktop and TUI) | one-shot note on the user message | `agent/surface_switch.py`, `consume_surface_switch_note` |
| Skills index delta | one-shot note on the user message | `agent/skills_index_delta.py`, `consume_skills_index_note` |
| Skill slash command content | injected as a user message | `agent/skill_commands.py` |
| Steer | standalone user row after a tool result | `agent/prompt_builder.py::steer_user_row` |
| Budget and context-pressure warnings | injected during iteration prep | `agent/turn_iteration_prep.py` |
| Ephemeral system prompt (for example a subagent's task prompt) | API-call time only | `ephemeral_system_prompt` parameter of `AIAgent` |
| Anthropic cache markers | applied to the request | `agent/prompt_caching.py` |

## 3.6 When the prompt is rebuilt

The cached prompt (`agent._cached_system_prompt`) is rebuilt only:

- on the first turn of a session (and then persisted);
- when the stored prompt no longer matches the runtime (`_stored_prompt_matches_runtime` fails), for
  example after a cwd or host change;
- when a Bot Chat capability epoch changed (`_bot_chat_prompt_stale`), recorded as a deliberate cache break
  (`record_cache_break(agent, "toolset_change")`);
- after compression, which is the sanctioned cache break;
- on a mid-turn failover to a cache-capable provider, where `reconstruct_static_prefix` rebuilds only the
  stable tier to regain the static and volatile layout.

```mermaid
flowchart TD
    t["Turn starts"] --> h{"history exists and stored prompt present?"}
    h -->|no| build["build_system_prompt and persist to sessions.system_prompt"]
    h -->|yes| match{"_stored_prompt_matches_runtime?"}
    match -->|no| build
    match -->|yes| bot{"Bot Chat capability epoch changed?"}
    bot -->|yes| rebuild["rebuild, record cache break, persist"]
    bot -->|no| reuse["reuse stored bytes verbatim"]
    build --> use["use as system message"]
    rebuild --> use
    reuse --> use
```

## 3.7 Tool schemas

Tool schemas are sent with every call and are part of the cached prefix too. They come from
`model_tools.py` (`get_tool_definitions`), filtered by enabled toolsets and by the governance schema
projection ([chapter 15](15-governance.md), `docs/governance-schema-projection.md`). Changing the toolset
mid-conversation breaks the cache, which is why slash commands that change tool state defer to the next
session (root `AGENTS.md`).
