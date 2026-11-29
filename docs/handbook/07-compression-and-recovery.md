# 7. Context compression and turn recovery

Long conversations outgrow the model's context window. The engine shrinks history with **compression**
(the only sanctioned break of the prompt cache) and keeps turns alive through failures with several
**recovery** mechanisms. Upstream long form:
`website/docs/developer-guide/context-compression-and-caching.md`,
`website/docs/developer-guide/micro-compaction.md`, `website/docs/developer-guide/state-db-recovery.md`.

## 7.1 Two compression layers

| Layer | Threshold | Where |
|---|---|---|
| Agent `ContextCompressor` | `compression.threshold` default 0.50 of the window (windows below 512K are floored at 0.75, raise-only) | `agent/context_compressor.py` (+ `_prellm`, `_prune`, `_summary`, `_retry`, `_tail`, `_telemetry` siblings) |
| Gateway session hygiene | 0.85, deliberately higher, as a safety net between turns | `gateway/run_turn_hygiene.py` |

Other `compression.*` defaults (`hermes_cli/config_defaults.py`): `target_ratio: 0.20`,
`tail_mode: "lean"` (tail of 2.5 percent of the window, 10K floor, 25K cap), `protect_last_n: 20`,
`min_tail_user_messages: 1`, `max_attempts: 3`, `proactive_prune_tokens: 0` (off),
`checkpoint_required: false`. Context engines are pluggable (`agent/context_engine.py`,
`website/docs/developer-guide/context-engine-plugin.md`); the compressor is the default engine.

## 7.2 When compression runs

```mermaid
flowchart TD
    ts["turn start: build_turn_context"] --> tcc["turn_context_compaction: idle compaction (opt-in), preflight compression"]
    tcc --> loop["iteration"]
    loop --> pg{"run_preflight_gate: request above threshold?"}
    pg -->|yes| c1["compress, then continue the iteration"]
    pg -->|no| mcall["model call"]
    mcall --> err{"provider says context overflow or 413?"}
    err -->|yes| ov["turn_overflow: compress and restart, defer, or end with typed result"]
    err -->|no| tools["tool round"]
    tools --> pt["compress_after_tool_results if over threshold"]
    pt --> loop
    ov --> loop
    manual["manual /compress on any surface"] --> cn["conversation_compression_manual.compress_now"]
    hyg["gateway hygiene at 85 percent between turns"] --> cn2["compress before the next turn"]
```

- `agent/turn_context_compaction.py`: turn-start passes (idle-triggered compaction, preflight compression,
  re-arming the overflow warning).
- `agent/turn_preflight_gate.py::run_preflight_gate`: pre-API pressure check every iteration.
- `agent/turn_overflow.py`: reacts to provider overflow and 413 errors; can compress and restart, defer
  softly (lock held, transient block) or end the turn with a typed result.
- Manual `/compress` on every surface runs through
  `agent/conversation_compression_manual.py::compress_now` (`here [N]`, focus topic, `--preview`,
  `--aggressive`).
- A shared attempt cap (`max_compression_attempts`) stops a loop of ineffective compressions; it is
  re-armed only after a provider response reports a prompt below threshold (`_LoopState` comment in
  `agent/conversation_loop.py`).

## 7.3 The algorithm

`ContextCompressor.compress` (`agent/context_compressor.py`):

1. **Prune** old tool-result bodies without an LLM call; tool-call arguments stay intact.
2. **Protect** the head (`protect_first_n`) and a token-budgeted tail (`protect_last_n`,
   `min_tail_user_messages`, `tail_mode`).
3. **Summarize** the middle with the auxiliary compression model (`auxiliary.compression`, with its own
   `fallback_chain`). A stalled summary stream retries once on the fallback chain; a repeated stall ends
   with a deterministic fallback summary through the same pipeline (`agent/AGENTS.md`).
4. **Repair** orphaned tool-call and tool-result pairs so the history stays valid.

Before lossy compaction, memory providers get `on_pre_compress` (`agent/conversation_compression.py`).
With `compression.checkpoint_required: true` the compaction fails closed unless an active memory provider
confirms and completes a checkpoint.

## 7.4 In-place compaction and locking

```mermaid
sequenceDiagram
    participant L as turn loop
    participant CC as conversation_compression
    participant LK as compression_locks table
    participant AUX as auxiliary model
    participant DB as messages table

    L->>CC: compress(messages)
    CC->>LK: try_acquire_compression_lock(session_id, holder, ttl 300 s)
    LK-->>CC: acquired
    CC->>CC: deep copy history on a pooled daemon thread
    CC->>AUX: summarize middle section
    AUX-->>CC: structured summary
    CC->>DB: one transaction: old rows active=0 compacted=1, new rows active=1
    CC->>DB: re-sequence rows that arrived during the summary
    CC->>LK: release
    CC-->>L: compacted messages, system prompt rebuilt once
```

- The pass runs on a copy and publishes only through a commit fence (`agent/conversation_compression.py`),
  one pass per session at a time.
- `hermes_state_compression.py::try_acquire_compression_lock(session_id, holder, ttl_seconds=300.0)` guards
  the `compression_locks` table across processes.
- In-place compaction keeps **one stable session id**: old rows are soft-archived (`active=0`,
  `compacted=1`, still searchable) and the retained context is inserted as new `active=1` rows
  (`hermes_state_messages.py`). Rows that arrived above the watermark are re-sequenced after the new set.
- Compaction rebuilds the system prompt once; that is the sanctioned cache break.
- Per-session compression health lives on the `sessions` row (`compression_failure_cooldown_until`,
  `compression_ineffective_count`, `compression_fallback_streak`, ...), see [chapter 8](08-sessions-and-state-db.md).

`agent/micro_compaction.py` adds rolling per-exchange summaries after a turn. It is off by default because
it breaks the prompt cache.

## 7.5 Turn recovery mechanisms

| Mechanism | What it covers | Where |
|---|---|---|
| Retry loop | transient provider errors, `agent.api_max_retries` attempts | `agent/conversation_loop.py::_run_api_retry_loop`, `agent/turn_api_error.py` |
| Request repairs | unicode, image size, format errors, encrypted replay content | `agent/turn_recovery.py::recover_before_classification`, `recover_after_classification` |
| Credential refresh and pool rotation | 401, 403, rate limits | `agent/turn_recovery.py`, `agent/credential_pool.py` |
| Fallback chain | provider unavailable | [chapter 4](04-providers-and-routing.md) |
| Auto-recovery ladder | transient outage after retries and fallbacks | `agent/turn_recovery_autorecover.py` |
| Truncated tool-call retries | cut-off tool arguments (fork) | `agent/turn_tool_validation.py` |
| Truncation continuation | `finish_reason=length` answers | `agent/turn_truncation.py` |
| Empty response guard | provider returned nothing | `agent/turn_empty_response.py`, `agent/empty_response_guard.py` |
| Silent stop repair | turn ended on a raw tool row | `agent/turn_finalizer.py::finalize_turn` |
| Kanban worker retry | failed Kanban worker turn, `DEFAULT_MAX_RECOVERY_ATTEMPTS = 3` | `agent/kanban_turn_recovery.py` |
| Resume after gateway restart | turn interrupted by restart, SIGKILL or OOM | `gateway/session.py` (`resume_pending`), `gateway/run_startup.py::_schedule_resume_pending_sessions` |

### Auto-recovery ladder

`agent/turn_recovery_autorecover.py` starts only after the retries are spent and the fallback chain has
nothing left, only for overloaded, server error and timeout classes, and only before any answer text reached
the user. `agent.auto_recovery_cycles` defaults to 5 (0 disables). Waits are jittered from
`_LADDER_BASE_DELAY_S = 15.0` with cap `_LADDER_CAP_S = 60.0`; a provider `Retry-After` can override the
wait within a bound. An interrupt cancels the wait; a steer correction breaks out.

### Resume after a gateway restart

The gateway marks sessions whose turn was cut off (`resume_pending` with a `resume_reason`, for example
`restart_timeout`) and keeps the same session id so the agent continues automatically
(`gateway/session.py`). At startup `_schedule_resume_pending_sessions` first claims delivery-ledger rows so a
turn that already produced its answer is not run again. A started session admission whose owner died
becomes `unknown` and is never replayed automatically (`session_admissions`, [chapter 8](08-sessions-and-state-db.md)).
An interrupted cron run is treated as a permanent failure, not resumed (`gateway/restart.py`).

```mermaid
stateDiagram-v2
    [*] --> running: turn starts
    running --> completed: answer delivered
    running --> resume_pending: process restart or timeout
    resume_pending --> running: startup resumes same session id
    resume_pending --> completed: delivery ledger shows answer already produced
    resume_pending --> suspended: repeated restart failures
    completed --> [*]
```

## 7.6 State database recovery

If `state.db` is damaged, `hermes sessions recover` copies the row-bearing tables into a fresh database
(FTS indexes and `schema_version` are regenerated) and deliberately excludes the runtime-ledger tables
(`runtime_epoch`, `session_admissions`, `worker_executions`, `worker_receipts`) so no started effect is
replayed. A full `hermes backup` restore keeps the ledger for startup reconciliation. Details:
`website/docs/developer-guide/state-db-recovery.md` and "Architecture Overview" in
`website/docs/developer-guide/session-storage.md`.
