# 2. The agent turn loop, end to end

This chapter follows one user message through the engine: from the moment a surface (CLI, gateway,
WebUI, cron) hands it to `AIAgent`, through prompt restore, the model call, streaming, tool
execution and finalization, until a result dictionary comes back. It is the most important chapter
of the handbook: almost every other subsystem plugs into one of the phases described here.

Upstream long form: `website/docs/developer-guide/agent-loop.md`. Area rules: `agent/AGENTS.md`.

## 2.1 Where the loop lives

| Piece | File | Role |
|---|---|---|
| `AIAgent` facade | `run_agent.py` | Public class, assembled from mixins (`agent/turn_facade.py`, `agent/client_lifecycle.py`, `agent/stream_delivery.py`, `agent/session_persistence.py`, `agent/compression_facade.py`, ...). |
| Constructor | `agent/agent_init.py::init_agent` | Wires credentials, routing, toolsets, memory, compressor, callbacks. About 60 parameters. |
| Durable turn lease | `agent/turn_facade.py::run_conversation`, `agent/turn_facade_lease.py` | One process at a time may load, run and flush a session (`LEASE_TTL_SECONDS = 300`, `LEASE_WAIT_SECONDS = 1800`). The gateway adds its own in-process lease per session (`gateway/turn_lease.py`). |
| The loop | `agent/conversation_loop.py::run_conversation` and `_run_conversation_turn` | Drives the phase helpers. |
| Phase helpers | `agent/turn_*.py` | One file per phase (preflight, request assembly, API call, error handling, tool round, finalizer, ...). |
| Tool dispatch | `agent/tool_executor.py`, `agent/tool_dispatch_helpers.py`, `model_tools.py::handle_function_call` | Sequential, concurrent and segmented execution, governance checks, hooks. |

`AIAgent.chat(message)` is a thin wrapper that returns only `final_response`.
`AIAgent.run_conversation(user_message, system_message=None, conversation_history=None, task_id=None, ...)`
returns the full result dictionary (`final_response`, `messages`, `api_calls`, `failed`,
`turn_exit_reason`, usage data and more).

## 2.2 Sequence of one turn

```mermaid
sequenceDiagram
    autonumber
    participant S as Surface (CLI, gateway, WebUI, cron)
    participant A as AIAgent facade
    participant L as conversation_loop
    participant P as prompt and context
    participant M as model client
    participant T as tool executor
    participant D as SessionDB (state.db)

    S->>A: run_conversation(user_message, history)
    A->>D: admit_durable_turn_lease (session_turn_leases row)
    A->>L: run_conversation(agent, ...)
    L->>L: refresh .env client credentials
    L->>P: build_turn_context()
    P->>D: get_session() and read stored system_prompt
    P-->>L: restored or freshly built system prompt, messages
    loop until text answer, budget exhausted or interrupt
        L->>L: begin_iteration, prepare_iteration
        L->>L: assemble_api_request, run_preflight_gate
        L->>M: perform_api_call (streaming when possible)
        M-->>S: stream deltas via stream_delta_callback
        M-->>L: normalized response
        alt response has tool_calls
            L->>D: persist assistant row BEFORE running tools
            L->>T: _execute_tool_calls (segments in emission order)
            par parallel-safe segment
                T->>T: tool A
            and
                T->>T: tool B
            end
            T->>D: commit tool result rows
            T-->>L: tool messages appended in original order
            L->>L: compress_after_tool_results if needed
        else plain text
            L->>L: finish_text_response
        end
    end
    L->>L: finalize_turn (hooks, micro compaction, close tail)
    L->>D: final flush of messages and usage
    L-->>A: result dict (final_response, messages, ...)
    A->>D: release turn lease
    A-->>S: result
```

## 2.3 Before the first iteration

`_run_conversation_turn` (in `agent/conversation_loop.py`) does the per-turn setup:

1. **Inline MoA decode.** `_decode_inline_moa_turn` unpacks a mixture-of-agents request when the caller
   did not pass `moa_config`.
2. **Reset per-turn state.** The gateway and the WebUI cache agents across turns, so compaction flags,
   interim commentary dedup, persistence failure flags and pool refresh counters are reset at the start of
   every turn.
3. **Credential refresh.** `agent._try_refresh_env_client_credentials()` adopts `.env` edits made since
   the previous turn (a settings save changes `.env`, not the live client).
4. **Turn context.** `agent/turn_context.py::build_turn_context` appends the user message, binds the
   session identity, refreshes MCP tools between turns (`_refresh_mcp_tools_between_turns`), restores or
   builds the system prompt and runs the turn-start preflight. When preflight compression times out it
   raises `PreflightCompressionTimedOut`, and the turn ends with a typed result
   (`turn_exit_reason="context_compression_timeout"`).
5. **System prompt restore.** `_restore_or_build_system_prompt` reads `sessions.system_prompt` from the
   database. If the stored prompt still matches the runtime (`_stored_prompt_matches_runtime`), the exact
   stored bytes are reused so the provider prompt cache keeps hitting. Otherwise a fresh prompt is built
   and persisted. See [chapter 3](03-prompt-construction.md).
6. **Voice route.** `agent/voice_turn_route.py::begin_voice_turn_route` can switch a voice turn to
   `auxiliary.voice_chat`; it is undone in `finalize_turn`.
7. **Codex app-server shortcut.** When `api_mode == "codex_app_server"` the whole turn is handed to the
   app-server subprocess (`_codex_app_server_turn`); a failure can activate a fallback and continue on
   the generic loop.
8. **Scripted prelude.** `agent/turn_scripted_prelude.py::play_prelude` plays tool calls that a prompt
   built-in requested before the first model call.

## 2.4 The phase pattern

Every local the loop needs is a field of the `_LoopState` dataclass. A phase helper declares the
fields it reads as keyword arguments and returns a verdict dataclass whose fields carry the same names.
`_run_phase(fn, agent, state)` passes the named fields in and copies the verdict fields back, so adding
an input or output to a phase only needs a new `_LoopState` field. Each verdict has an `action`:
`"return"` (end the turn with `result`), `"break"` (leave the loop and finalize), `"continue"` (start the
next iteration) or a fall-through.

The loop condition is:

```python
while (s.api_call_count < agent.max_iterations and agent.iteration_budget.remaining > 0) \
        or agent._budget_grace_call:
```

In this fork the `AIAgent` constructor defaults `max_iterations` to `sys.maxsize` (unlimited, see the
signature in `run_agent.py`); surfaces pass a limit when `agent.max_turns` is configured (its default in
`hermes_cli/config_defaults.py` is `None`). Older upstream docs still mention 500. The separate
`iteration_budget` and a one-call grace (`_budget_grace_call`) let a budget-exhausted turn still produce a
summary.

```mermaid
flowchart TD
    start["Iteration start"] --> bi["begin_iteration: interrupt and budget checks"]
    bi -->|break| fin["finalize_turn"]
    bi --> pi["prepare_iteration: steer injection, budget warnings"]
    pi --> ar["assemble_api_request: api_messages, tools_for_api"]
    ar --> pg{"run_preflight_gate: context pressure"}
    pg -->|compress then continue| start
    pg -->|return or break| fin
    pg --> ann["announce_api_call"]
    ann --> retry["_run_api_retry_loop"]
    retry -->|early result| done["return result"]
    retry --> rs{"apply_retry_restarts"}
    rs -->|continue| start
    rs -->|break| fin
    rs --> nr["normalize_model_response"]
    nr --> tc{"tool_calls present?"}
    tc -->|yes| tr["run_tool_round"]
    tc -->|no| ft["finish_text_response"]
    tr -->|continue| start
    tr -->|break| fin
    ft -->|return| done
    ft -->|break| fin
    fin --> done
```

Phase files, in the order they run:

| Phase | File and function |
|---|---|
| Interrupt and budget gate | `agent/turn_iteration_prep.py::begin_iteration` |
| Steer, budget warning, replay echo cleanup | `agent/turn_iteration_prep.py::prepare_iteration` |
| Request assembly | `agent/turn_request_assembly.py::assemble_api_request` |
| Context pressure gate (may compress) | `agent/turn_preflight_gate.py::run_preflight_gate` |
| Status line for the call | `agent/turn_iteration_prep.py::announce_api_call` |
| Provider rate guard | `agent/turn_api_call.py::nous_rate_limit_guard` |
| Build kwargs | `agent/turn_api_request.py::build_api_request` |
| Model call | `agent/turn_api_call.py::perform_api_call` |
| Response validation | `agent/turn_response_check.py::check_api_response` |
| Interrupt during call | `agent/turn_api_call.py::handle_api_interrupt` |
| Error recovery | `agent/turn_api_error.py::handle_api_error` (see [chapter 4](04-providers-and-routing.md)) |
| Restarts after redirect or fallback | `agent/turn_iteration_prep.py::apply_retry_restarts` |
| Normalize provider response | `agent/turn_response_intake.py::normalize_model_response` |
| Tool round | `agent/turn_tool_round.py::run_tool_round` |
| Text answer | `agent/turn_final_response.py::finish_text_response` |
| Unexpected exception | `agent/turn_loop_errors.py::handle_outer_loop_error` |
| Post-loop | `agent/turn_finalizer.py::finalize_turn` |

## 2.5 The model call and streaming

`_run_api_retry_loop` runs up to `agent._api_max_retries` attempts (config `agent.api_max_retries`,
default 3, minimum 1; set in `agent/agent_init.py`). Each attempt is guard, build, call, check. Exceptions
go to `handle_api_interrupt` or `handle_api_error`.

`perform_api_call` decides streaming with `_should_stream`:

- streaming is preferred even without a display consumer, because a live stream gives liveness signals;
- it is off when the session disabled it, for `acp://` transports, when the provider profile declares
  `supports_streaming = False`, and for external-process providers that do not opt in.

Streaming calls go through `agent._interruptible_streaming_api_call`; non-streaming calls go through
`agent/relay_llm.py::execute` around `agent._interruptible_api_call`. Both run inside
`hermes_cli/middleware.py::run_llm_execution_middleware`, which lets plugins observe or transform the
request (see `website/docs/developer-guide/middleware.md`).

The HTTP request runs on a worker thread while the main thread waits on three things: the response, the
interrupt event and the timeout. On interrupt the response is discarded and no partial answer enters
history. If a `/steer` redirect crosses the response, the response is dropped and the turn restarts from
the correction (`_retry.restart_with_redirected_messages`).

The API modes (`chat_completions`, `codex_responses`, `anthropic_messages`, plus the opt-in
`codex_app_server`) all convert to and from the internal OpenAI-style message format; see
[chapter 4](04-providers-and-routing.md).

## 2.6 The tool round

`agent/turn_tool_round.py::run_tool_round` executes one batch of tool calls:

1. **Validate** with `agent/turn_tool_validation.py::validate_tool_calls`. Truncated tool-call arguments
   are retried and counted here (a SYNTHWAVE fork addition, marked in the source).
2. **Expand local batches** (`agent/tool_call_batches.py::expand_local_tool_batches`) so every bridged call
   passes the same scope, approval and scheduling path as a single call.
3. **Guardrails.** `_cap_delegate_task_calls` limits fan-out (skipped on the `webui` platform, which
   queues instead, see [chapter 6](06-subagents-and-delegation.md)) and `_deduplicate_tool_calls` removes
   duplicates.
4. **Invalid names.** Calls to tools that are not in `agent.valid_tool_names` get an error tool result
   (`_invalid_tool_name_error_content`) so every `tool_call` still has a matching result.
5. **Persist before execute.** The assistant row with its `tool_calls` is flushed to `state.db` before any
   side effect (`agent._flush_messages_to_session_db`). If that write fails the turn ends with
   `turn_exit_reason="session_persistence_failed"`; tools never run from process-only state.
6. **Interim commentary** is emitted to the UI only after the database append.
7. **Execute** with `agent._execute_tool_calls` (below).
8. **Post checks.** A tool-result persistence failure or a tool guardrail halt
   (`agent._tool_guardrail_halt_decision`) ends the turn.
9. **Budget refund.** A round whose only tool was `execute_code` refunds the iteration.
10. **Compress if needed** (`compress_after_tool_results`), then touch the activity clock so the gateway
    inactivity watchdog (`HERMES_AGENT_TIMEOUT`, default 1800 s) does not fire between tool completion and
    the next model call.

### Parallel execution

`run_agent.py::AIAgent._execute_tool_calls` routes a batch:

- one call: sequential path;
- several calls: `agent/tool_dispatch_helpers.py::_plan_tool_batch_segments` splits the batch into
  ordered `("parallel" | "sequential", calls)` segments; a single segment runs with
  `execute_tool_calls_concurrent` or `execute_tool_calls_sequential`, several segments run with
  `agent/tool_executor.py::execute_tool_calls_segmented`.

Admission is **allow by default**, with exceptions:

| Set (in `agent/tool_dispatch_helpers.py`) | Meaning |
|---|---|
| `_NEVER_PARALLEL_TOOLS` | Interactive tools (`clarify`, `manage_connections`, ...) always act as a barrier. |
| `_SEQUENTIAL_TOOLS` | Tools that own one shared surface (browser, desktop, pane) or change what later calls resolve against (`cronjob`, `skill_manage`, `project_switch`, ...). |
| `_PARALLEL_SAFE_TOOLS` | Known read-only tools (`read_file`, `search_files`, `web_search`, `session_search`, ...). |
| MCP tools | Parallel only when their server opted in (`supports_parallel_tool_calls`), see [chapter 12](12-mcp.md). |

Path-scoped calls reserve their paths: two readers of the same path may share a run, but any overlap that
involves a writer closes the run. An admitted `terminal` command counts as reading everything, so no
path-scoped writer shares its run. Runs shorter than two calls are demoted to sequential. Results are
always appended in the original emission order. The worker count of a parallel run is capped
(`_max_workers_for_tool_batch`; image generation has its own cap, `image_gen.max_parallel_requests`).

```mermaid
flowchart LR
    batch["Tool calls in emission order"] --> adm{"_batch_admission per call"}
    adm -->|rejected: barrier| seq["append to sequential segment"]
    adm -->|admitted| conflict{"path or session conflict with current run?"}
    conflict -->|yes| close["close current parallel run"] --> add["start new run with this call"]
    conflict -->|no| add2["add to current parallel run"]
    seq --> next["next call"]
    add --> next
    add2 --> next
    next --> adm
    next --> out["segments: parallel runs of 2 or more, sequential otherwise"]
```

### What happens to one call

Agent-level tools (`todo`, `memory`, ...) are intercepted before the registry through the
`INLINE_TOOL_EXECUTORS` table in `agent/inline_tool_executors.py`. Everything else reaches
`model_tools.py::handle_function_call`, which in order:

1. coerces arguments and resolves legacy aliases;
2. handles the Tool Search bridge (`tool_search`, `tool_describe`, `tool_call`) and connector batches;
3. checks per-chat connector switches (`tools/connectors/identity.py::chat_tool_enabled`);
4. asks dashboard governance whether the tool is allowed (`_governance_tool_decision`); a denial can file
   an access request and park the call (see [chapter 15](15-governance.md));
5. runs request middleware, normalizes project file arguments, checks argument-level and usage-level
   governance;
6. runs pre-dispatch guards, the `pre_tool_call` plugin hook, approvals for dangerous commands
   ([chapter 5](05-tools-and-approvals.md)), and dispatches through `tools/registry.py`;
7. emits the `post_tool_call` hook with the call identity and duration.

## 2.7 Finalization

`agent/turn_finalizer.py::finalize_turn` runs after the loop exits. Notable steps:

- `_resolve_budget_fallback`: when the budget ran out, choose the best user-facing answer (for example
  one held back by a verification gate).
- **Silent stop repair.** A turn that ended on a raw `tool` row with no assistant text is marked
  `turn_exit_reason="pending_tool_result"` and closed with a visible assistant row, so the transcript never
  ends `tool -> user`.
- `_recover_final_from_stream`: if text was streamed but not captured as the final response, recover it.
- `_micro_compact_after_turn`: post-turn micro compaction (`agent/micro_compaction.py`, off by default).
- `_apply_output_hooks` and `apply_llm_output_transform`: plugin output hooks.
- `_log_turn_exit`: structured diagnostics with the exit reason.
- Finalization timing records (`docs/turn-finalization-timing.md`).

`run_conversation` then stamps the current-turn boundary (`export_current_turn_boundary`), records
whether the user intervened (steer, redirect, interrupt) and closes a durable failed turn
(`_close_durable_failed_turn`).

## 2.8 Invariants you must not break

From `agent/AGENTS.md`, enforced in review:

- **Prompt caching is sacred.** The system prompt is byte-stable for the life of a conversation. The only
  sanctioned context mutation is compression. Mid-conversation content rides a user message or a tool
  result, never the system prompt.
- **Strict role alternation.** Never two same-role messages in a row. The one exception is `/steer`,
  delivered as a standalone user row after a tool result.
- **Persist before execute.** Tool side effects only happen after the assistant row is durable.
- **Every `tool_call` gets exactly one tool result**, also for invalid or skipped calls.

## 2.9 Callbacks

Surfaces observe the loop through callbacks passed to `AIAgent` (see the table in
`website/docs/developer-guide/agent-loop.md`): `stream_delta_callback`, `tool_progress_callback`,
`thinking_callback`, `reasoning_callback`, `clarify_callback`, `step_callback`, `tool_gen_callback`,
`status_callback`. The WebUI and the gateway translate these into SSE events or platform messages.

## 2.10 Related notes in `docs/`

- `docs/stream-attempt-timing.md`: the `stream_attempt_timing` record for successful streams.
- `docs/turn-finalization-timing.md`: timing around `finalize_turn`.
- `docs/constructor-timings.md`: diagnostics for `AIAgent` construction time.
- `docs/startup-latency.md`: schema construction uses cached capability lookups only.
- `docs/responses-terminal-stream-boundary.md` and `docs/responses-terminal-failure-fidelity.md`:
  Responses API stream termination and failure status.
