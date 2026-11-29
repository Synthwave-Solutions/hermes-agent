# 5. Tools, toolsets, approvals and dangerous commands

Area rules: `tools/AGENTS.md`. Upstream long form: `website/docs/developer-guide/tools-runtime.md`,
`website/docs/developer-guide/adding-tools.md`.

## 5.1 Registry and discovery

- `tools/registry.py` has no dependencies and is imported by every tool module. Each `tools/*.py` file
  calls `registry.register(name=..., toolset=..., schema=..., handler=..., check_fn=..., requires_env=...)` at
  import time.
- `model_tools.py::discover_builtin_tools()` imports every tool module that has a top-level
  `registry.register()`. A package tool (for example `tools/connectors/`) registers from `tools/<pkg>/tool.py`.
- Handlers return a JSON string, or the multimodal envelope
  `{"_multimodal": True, "content": [...], "text_summary": str}` for tools that hand the model pixels.
- `check_fn` answers reachability or opt-in for the profile it runs under. Results are TTL-cached
  process-wide, keyed by `hermes_home_key()`. Secrets are read through `agent.secret_scope.get_secret`,
  never bare `os.getenv`, because one process serves many profiles.
- Plugins add tools without touching core: `ctx.register_tool(...)` in a plugin under
  `$HERMES_HOME/plugins/<name>/` (`plugins/AGENTS.md`).

## 5.2 Toolsets

`toolsets.py` holds the `TOOLSETS` dict and `_HERMES_CORE_TOOLS` (the default bundle every platform
inherits). A registered tool is only exposed when a toolset names it. Per-platform enablement is set with
`hermes tools` or `tools.<platform>.enabled` / `disabled` in `config.yaml`. GUI-only and surface-specific
tools live in named toolsets (`desktop_ui`, `project`) that the gateway folds in based on the **session's**
platform, never on a process environment variable (section "Surface capability is a property of the
SESSION" in `tools/AGENTS.md`).

MCP tools get toolset `mcp-<server>` ([chapter 12](12-mcp.md)). Governance can narrow the visible set
further ([chapter 15](15-governance.md)).

```mermaid
flowchart LR
    reg["tools/registry.py: every registered tool"] --> ts["toolsets.py: TOOLSETS and _HERMES_CORE_TOOLS"]
    ts --> plat["enabled and disabled toolsets for the platform and session"]
    plat --> chk["check_fn: reachable for this profile?"]
    chk --> gov["governance schema projection"]
    gov --> schema["tool schemas sent to the model"]
```

## 5.3 Dispatch path recap

See [chapter 2](02-agent-turn-loop.md#what-happens-to-one-call). Agent-level tools (`todo`, `memory`, ...)
are intercepted by `agent/tool_executor.py` through `INLINE_TOOL_EXECUTORS`
(`agent/inline_tool_executors.py`). Everything else goes through `model_tools.py::handle_function_call`,
which applies governance, middleware, pre-dispatch guards, the `pre_tool_call` hook and the registry
handler, then emits `post_tool_call`.

Two more guards around execution:

- **Tool guardrails** (`agent/tool_guardrails.py`): loop caps and halt decisions. A halt sets
  `agent._tool_guardrail_halt_decision` and ends the turn with a controlled explanation
  (`turn_exit_reason="guardrail_halt"`).
- **Untrusted output wrapping** (`agent/tool_dispatch_helpers.py::_maybe_wrap_untrusted`,
  `_tool_output_risk_metadata`, `tools/threat_patterns.py`): results from untrusted tools are wrapped and
  scanned so injected instructions are marked as data.

## 5.4 Dangerous command approval

`tools/approval.py` is the facade. Its docstring lists the leaves: `approval_detection` (hardline and
dangerous patterns), `approval_context` (contextvars, config readers), `approval_floors` (pre-gate blocks,
allowlist match), `approval_prompt` (CLI prompt, plugin transports, MCP elicitation),
`approval_gateway_wait` (blocking gateway round trip), `approval_smart` (guardian LLM), `approval_human_wait`.

### Modes

`approvals.mode` in `config.yaml`, normalized by `tools/approval_context.py::_normalize_approval_mode`:

| Mode | Behaviour |
|---|---|
| `manual` (default) | Dangerous commands need a human decision. |
| `smart` | A guardian LLM (`approval_smart._smart_verdict`) decides first, escalating to a human when unsure. |
| `off` | No approval prompts (floors and scope guard still apply). |

YAML 1.1 parses a bare `off` as `False`; the normalizer treats that as `"off"`. Unknown values fall back to
`manual` with a warning. A hosted room's execution policy overrides the config mode.

`HERMES_YOLO_MODE` is **frozen at import** (`_YOLO_MODE_FROZEN`), so a skill running in the process cannot
switch approvals off by setting the variable later. Session-level YOLO (`/yolo`, launch policy) is tracked
per session key.

### The gate for a terminal command

`check_all_command_guards(command, env_type, approval_callback=None, has_host_access=False, cwd=None)`
returns one decision:

```mermaid
flowchart TD
    cmd["terminal command"] --> scope{"profile scope guard (SynthPulse): scoped profile outside its folders?"}
    scope -->|yes| deny1["blocked"]
    scope --> cont{"container backend without host access?"}
    cont -->|yes| udeny{"user deny rule matches?"}
    udeny -->|yes| deny2["blocked"]
    udeny -->|no| ok1["approved"]
    cont --> floor{"floor block: hardline pattern, sudo stdin, user deny rule?"}
    floor -->|yes| deny3["blocked"]
    floor --> prep{"prepared batch decision exists?"}
    prep -->|yes| use["use prepared decision"]
    prep --> yolo{"YOLO active or mode off?"}
    yolo -->|yes| ok2["approved"]
    yolo --> perm{"permanent allowlist match?"}
    perm -->|yes| ok3["approved"]
    perm --> pres{"CLI, gateway or ask flow present?"}
    pres -->|no: unattended| un["cron and other unattended contexts apply their deny or approve mode"]
    pres -->|yes| dang{"detect_dangerous_command"}
    dang -->|not dangerous or already approved for session| ok4["approved"]
    dang -->|dangerous| human["_human_decision: smart verdict, CLI prompt or gateway queue"]
```

Key facts:

- The **profile scope guard** (`_check_profile_scope_guard`) runs first, before the container skip, the
  prepared batch decision and YOLO, so a scoped profile can neither sandbox nor YOLO its way out of scope.
  The rules live in an out-of-tree module loaded through `tools/profile_scope_bridge.py`; a profile is
  marked scoped by a `.profile-scoped` file ([chapter 9](09-profiles-and-hermes-home.md)).
- **Hardline patterns** (`tools/approval_detection.py::HARDLINE_PATTERNS`, for example recursive delete of
  system directories, raw block device redirects, fork bombs) are blocked outright and cannot be approved.
- **Unattended contexts never block on a human**: cron and other headless runs apply their configured
  deny or approve rules (`_unattended_contexts`, `_unattended_deny`), otherwise allow.
- **Session approvals** are remembered per session key and pattern key; **permanent approvals** are
  persisted in an allowlist (`save_permanent_allowlist`).
- A **denial breaker** counts consecutive denials per session and adds guidance to the tool result
  (`_record_denial`, `_denial_breaker_addendum`).
- `execute_code` has its own one-shot guard (`check_execute_code_guard`) because a script can spawn
  processes without passing through terminal approval.

### How approvals reach a UI

For gateway and WebUI sessions the decision is a blocking round trip:

1. The surface binds the session key (`tools.approval.set_current_session_key`, a re-export marked
   "SynthPulse WebUI compatibility").
2. It registers a notifier (`register_gateway_notify(session_key, cb)`).
3. A dangerous command creates an `_ApprovalEntry` in `_gateway_queues[session_key]` and the tool thread
   waits (`tools/approval_gateway_wait.py::_await_gateway_decision`).
4. The UI shows the request; the answer comes back through `resolve_gateway_approval(session_key, choice)`
   with `choice` one of `"once"`, `"session"`, `"always"` or `"deny"` (see `_ApprovalEntry` in
   `tools/approval_gateway_wait.py`). `resolve_all` answers every pending entry, `request_id` targets one.

```mermaid
sequenceDiagram
    participant T as tool thread
    participant AP as tools/approval.py
    participant Q as gateway queue
    participant UI as WebUI or platform adapter
    participant U as user

    T->>AP: check_all_command_guards(cmd)
    AP->>AP: detect_dangerous_command
    AP->>Q: enqueue _ApprovalEntry(session_key)
    AP->>UI: notify callback (approval event)
    UI->>U: show command and choices
    U-->>UI: choice once, session, always or deny
    UI->>AP: resolve_gateway_approval(session_key, choice)
    AP-->>T: approved or denied result
```

## 5.5 Other security layers

- **File write guards** (`tools/file_tools_write_guards.py`, `tools/write_approval.py`).
- **Self-repo guard** (`tools/self_repo_guard.py`) and **plugin guard** (`tools/plugin_guard.py`).
- **Skills guard** (`tools/skills_guard.py`) scans skills from the hub.
- **Model gateway tool backend hook** (`agent/model_gateway.py::tool_backend_allowed`) for speech,
  transcription, image and video backends.
- **Governance** tool, argument and usage decisions ([chapter 15](15-governance.md)).

## 5.6 Subprocess environments

Every spawn goes through one environment builder: `tools/environments/local.py::build_subprocess_env`
(plus `hermes_constants.apply_subprocess_home_env`). A child acting for a served profile uses
`served_profile_child_env(target_home=..., inherit_credentials=...)`, which drops the launch profile's
`.env` residue and overlays only the target's own secrets. `os.environ.copy()` is a bug in this codebase
because it pins the launch profile (`tools/AGENTS.md`).
