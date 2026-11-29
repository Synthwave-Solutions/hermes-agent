# 6. Subagents and delegation

The model can hand work to child agents with the `delegate_task` tool. Children run with their own
context, terminal session and iteration budget, and report a summary back. Area rules: section
"Delegation" in `tools/AGENTS.md`. Plugin-facing API: `website/docs/developer-guide/subagent-lifecycle-api.md`.

> Note on defaults: `tools/AGENTS.md` still mentions older defaults (3 children, depth 2). The values below
> come from the code at this commit (`tools/delegate_tool_config.py`, `hermes_cli/config_defaults.py`).

## 6.1 Files

| File | Role |
|---|---|
| `tools/delegate_tool.py` | Tool schema, `delegate_task` entry, `_build_child_agent`, `DEFAULT_MAX_ITERATIONS = 250` |
| `tools/delegate_tool_config.py` | Limits: `_DEFAULT_MAX_CONCURRENT_CHILDREN = 10`, `MAX_DEPTH = 1` |
| `tools/delegate_tool_dispatch.py` | Synchronous fan-out and background dispatch, completion units |
| `tools/delegate_tool_child_run.py`, `delegate_tool_results.py` | Running one child and shaping its result entry |
| `tools/delegate_tool_routes.py`, `delegate_tool_tuning.py` | Per-task route (model, provider, profile, service tier) |
| `tools/delegate_tool_toolsets.py` | `_resolve_child_toolsets` by role |
| `tools/async_delegation.py` (+ `_worker`, `_recovery_hints`) | Background delegations, durable records, completion delivery |
| `agent/delegation_context.py` | Context variables marking delegated child execution |
| `agent/delegation_provider.py`, `agent/delegation_backends.py`, `plugins/delegation/default` | Pluggable delegation backends (routes only, never lifecycle) |
| `agent/subagent_lifecycle.py` | Lifecycle API for plugins (`launch`, `status`, `wait`, `cancel`, `steer`, `result`, `reconnect`) |
| `run_agent.py::AIAgent._dispatch_delegate_task` | The single call site from the agent |

## 6.2 Configuration

Under `delegation:` in `config.yaml` (defaults from `hermes_cli/config_defaults.py`):

| Key | Default | Meaning |
|---|---|---|
| `max_iterations` | 250 | Iteration budget of each child; a value passed by the model is ignored. |
| `max_concurrent_children` | 10 | Concurrency cap for a batch and size of the background pool. |
| `max_spawn_depth` | 1 | 1 = flat (parent to child), 2 = orchestrator to leaf, 3+ deeper. |
| `orchestrator_enabled` | true | Kill switch for `role="orchestrator"`. |
| `independent_completions`, `child_timeout_seconds`, `subagent_auto_approve`, `inherit_mcp_toolsets`, `backend`, `backends` | see `tools/AGENTS.md` | |

## 6.3 Roles

- **leaf** (default): no `delegate_task`, `clarify`, `memory`, `send_message` or `cronjob`; keeps
  `execute_code`.
- **orchestrator**: keeps `delegate_task`; only when `orchestrator_enabled` and the child depth is below
  `max_spawn_depth`.

## 6.4 Building a child

`tools/delegate_tool.py::_build_child_agent` constructs a new `AIAgent` with:

- the runtime from `_resolve_child_runtime` (provider, model, base URL and key inherited from the parent
  unless `delegation` override settings or a per-task route apply);
- toolsets from `_resolve_child_toolsets(parent, toolsets, role)`;
- `ephemeral_system_prompt` set to the child's task prompt, `platform="subagent"`, `quiet_mode=True`,
  `skip_context_files=True`, `skip_memory=True`, `clarify_callback=None`;
- a dedicated session database handle and `parent_session_id` pointing at the parent session;
- `iteration_budget=None`, so every child gets a fresh budget of `delegation.max_iterations`.

The child runs under `delegated_child_context()` so Kanban identity checks and other guards can tell it
is a child without touching `os.environ`. It is attached to the parent for interrupt propagation and the
`subagent_start` hook fires. A per-task `profile` route builds the child inside that profile's scope.

The process-global `model_tools._last_resolved_tool_names` is saved and restored around child runs
(`_run_single_child`); readers may see a stale value during a child run (`agent/AGENTS.md`).

## 6.5 Synchronous and background delegation

```mermaid
sequenceDiagram
    participant P as parent agent
    participant D as delegate_task
    participant X as child pool
    participant C as child AIAgent
    participant DB as state.db async_delegations
    participant Q as completion queue

    P->>D: delegate_task(goal or tasks)
    alt depth greater than 0 (orchestrator child): synchronous
        D->>X: DaemonThreadPoolExecutor(max_children)
        X->>C: run_conversation(task)
        C-->>X: summary
        X-->>D: result entries
        D-->>P: JSON results in the same turn
    else top-level model delegation: background
        D->>DB: insert record (state running, delivery_state pending)
        D-->>P: handle with delegation_id
        D->>X: submit unit
        X->>C: run_conversation(task)
        C-->>X: summary
        X->>DB: persist completion (terminal state, result_json)
        X->>Q: publish completion event
        Q-->>P: result re-enters the conversation as a message
        P->>DB: mark delivered
    end
```

Facts from the code:

- Top-level model delegations always run in the background and return a handle; orchestrator children
  (depth greater than 0) stay synchronous because they need the results in-turn
  (`AIAgent._dispatch_delegate_task` comment, `_model_background_value`).
- The background record lives in the `async_delegations` table of `state.db`. In-memory live states are
  `running`, `stalling` and `finalizing` (`tools/async_delegation.py::_LIVE_STATES`); a record that lost
  its owner becomes `unknown`. `delivery_state` moves `pending` to `delivered` (or `dropped`), with a
  `delivery_claim` so one consumer delivers it.
- Recovery helpers re-deliver completions after a restart (`recover_abandoned_delegations`,
  `restore_undelivered_completions`, `sweep_orphaned_completions`). Background delegation is still
  process-local in the sense that a running child does not survive a restart; durable work belongs in cron
  or `terminal(background=True, notify_on_complete=True)`.
- Every stop surface (gateway `/stop`, TUI interrupt, ACP cancel, CLI `/stop`) also calls
  `async_delegation.interrupt_for_session`, because background units are detached from the turn's
  `_active_children`.

```mermaid
stateDiagram-v2
    [*] --> running: dispatch
    running --> stalling: no progress past the stale limit, child interrupted
    running --> finalizing: child finished
    stalling --> finalizing: child stopped within the grace window
    stalling --> terminal: grace window expired
    finalizing --> terminal: completion persisted
    running --> unknown: owner process lost
    terminal --> delivered: completion delivered to parent
    unknown --> delivered: recovery notice delivered
    delivered --> [*]
```

The `terminal` box stands for the stored status of the finished event (for example `completed` or
`interrupted`; `_persist_completion` writes `event["status"]`). The stall monitor
(`tools/async_delegation.py`, the pass over `_records`) uses separate quiet limits for a child that is
inside a tool and one that is idle (`_STALE_IN_TOOL_SECONDS`, `_STALE_IDLE_SECONDS`) and a grace window
(`_STALL_GRACE_SECONDS`); a unit still queued behind a full pool is never judged stalled.

## 6.6 WebUI fan-out queueing (latest fork change)

The commit this handbook is based on ("Queue WebUI subagent fan-out at worker capacity and retain pending
results") changes behaviour only when `platform == "webui"`:

- `delegate_tool.py` disables the "too many tasks" admission limit and `delegate_tool_dispatch.py` sets
  `routing["queue_at_capacity"] = True`;
- `async_delegation._dispatch_admitted(queue_at_capacity=True)` lets excess units wait in the worker pool
  instead of failing with a capacity error; a unit cancelled while still queued ends as interrupted
  without running;
- `_prune_durable_records` keeps completed results that are still pending delivery to a WebUI session
  (non-empty `origin_ui_session_id`);
- `agent/turn_tool_round.py` skips `_cap_delegate_task_calls` for the WebUI, and
  `agent/tool_guardrails.py` defaults the WebUI loop cap to `max_subagents: 0` unless an admin set
  `loop_caps`.

Other platforms keep the capacity error.

## 6.7 Fallback for children

Children inherit the parent's runtime but not the parent's global fallback chain. A child pinned to its
own provider or model uses `hermes_cli/fallback_config.py::scoped_fallback_chain()`, the same rule cron
uses for pinned jobs ([chapter 4](04-providers-and-routing.md)).
