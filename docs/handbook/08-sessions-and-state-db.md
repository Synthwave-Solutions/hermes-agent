# 8. Sessions and the state database

Every conversation, message, usage figure and runtime ledger entry of a profile lives in one SQLite file:
`<HERMES_HOME>/state.db`. Upstream long form: `website/docs/developer-guide/session-storage.md`,
`website/docs/developer-guide/gateway-session-lifecycle.md`, `website/docs/developer-guide/gateway-local-sessions.md`,
`website/docs/developer-guide/state-db-recovery.md`.

## 8.1 Code layout

`hermes_state.py` is the facade. `SessionDB` is assembled from mixins that live in `hermes_state_*.py`
siblings (`SessionSessionsMixin`, `SessionMessagesMixin`, `SessionSearchMixin`, `SessionCompressionMixin`,
`SessionGatewayMixin`, `SessionUsageMixin`, `SessionTitlesMixin`, `SessionRewindMixin`, ...). The docstring
sums it up: "SQLite-backed session storage with FTS5 search; many reader threads, one writer (WAL)."

| Topic | File |
|---|---|
| Schema SQL and `SCHEMA_VERSION` (32 at this commit) | `hermes_state_common.py` |
| Migrations | `hermes_state_schema.py` |
| Journal mode and PRAGMAs | `hermes_state_wal.py` |
| One shared `SessionDB` per path per process | `hermes_state_registry.py` (`acquire`, `release`, `close_all`, `close_all_under`) |
| Messages, in-place compaction | `hermes_state_messages.py`, `hermes_state_compression.py`, `hermes_state_mutation_*.py` |
| Full-text search | `hermes_state_fts.py`, `hermes_state_search.py` |
| Session admissions, owner epoch, workers | `hermes_state_runtime.py`, `hermes_state_runtime_workers.py` |
| Lock diagnostics | `hermes_state_lockowners.py`, `hermes_state_errors.py` |
| Recovery and repair | `hermes_state_repair.py`, `hermes_state_reconcile.py`, `hermes_state_portability.py` |
| Async background delegations ledger | table `async_delegations` (used by `tools/async_delegation.py`) |
| Gateway outbox | `gateway/delivery_ledger.py` creates `delivery_obligations` lazily |

## 8.2 Schema

The core tables from `SCHEMA_SQL` in `hermes_state_common.py` (only the most useful columns are shown):

```mermaid
erDiagram
    SYSTEM_PROMPTS ||--o{ SESSIONS : "system_prompt_hash"
    SESSIONS ||--o{ SESSIONS : "parent_session_id"
    SESSIONS ||--o{ MESSAGES : contains
    SESSIONS ||--o{ SESSION_MODEL_USAGE : "usage per model and task"
    SESSIONS ||--o{ SESSION_ADMISSIONS : "input FIFO"
    SESSIONS ||--o{ WORKER_EXECUTIONS : "managed workers"
    WORKER_EXECUTIONS ||--o{ WORKER_RECEIPTS : "ordered results"

    SESSIONS {
        text id PK
        text source
        text session_key
        text model
        text system_prompt
        text system_prompt_hash FK
        text parent_session_id FK
        real started_at
        real ended_at
        text end_reason
        int message_count
        int input_tokens
        int output_tokens
        int cache_read_tokens
        text title
        text profile_name
        int transcript_revision
        int archived
    }
    MESSAGES {
        int id PK
        text session_id FK
        text role
        text content
        text tool_calls
        text tool_call_id
        text tool_name
        text reasoning
        real timestamp
        int active
        int compacted
        text api_content
        text message_uid
    }
    SYSTEM_PROMPTS {
        text hash PK
        text prompt
    }
    SESSION_MODEL_USAGE {
        text session_id FK
        text model
        text billing_provider
        text task
        int api_call_count
        real estimated_cost_usd
    }
    SESSION_ADMISSIONS {
        int seq PK
        text admission_id UK
        text request_id
        text principal_id
        text target_session_id FK
        text intent
        text status
        int owner_epoch
        int generation
    }
    WORKER_EXECUTIONS {
        text execution_id PK
        text session_id FK
        text kind
        int owner_epoch
        text status
    }
    WORKER_RECEIPTS {
        text execution_id FK
        int sequence
        text payload_digest
        text result_json
    }
```

Supporting tables without foreign keys:

| Table | Purpose |
|---|---|
| `schema_version` | Single row with the migration level. |
| `state_meta` | Key/value metadata. |
| `runtime_epoch` | One row: the session authority's owner epoch and instance id. |
| `session_turn_leases` | Cross-process turn lease per conversation (`holder`, `expires_at`). |
| `compression_locks` | Cross-process compression lock per session. |
| `async_delegations` | Background subagent records and their delivery state ([chapter 6](06-subagents-and-delegation.md)). |
| `gateway_routing`, `gateway_hygiene_state`, `conversation_generations`, `gateway_heartbeats` | Gateway routing and liveness metadata. |
| `messages_fts`, `messages_fts_trigram` (and a CJK variant) | FTS5 indexes over message content, maintained by triggers. |
| `delivery_obligations` | Gateway outbox for owed replies (created lazily by `gateway/delivery_ledger.py`). |

Triggers keep `transcript_revision`, `message_uid`, display order and display identity consistent
(`CREATE TRIGGER` statements after the table definitions in `hermes_state_common.py`).

## 8.3 Session lineage and in-place compaction

- `parent_session_id` links sessions: delegation children, branches and older compression splits point at
  their parent. Title helpers resolve the newest session in a lineage (`hermes_state_titles.py`).
- In-place compaction keeps one session id and marks old rows `active=0, compacted=1`
  ([chapter 7](07-compression-and-recovery.md)). Replay for the model reads active rows; search can still
  find archived rows.
- `sessions.system_prompt` and `system_prompt_hash` hold the cached prompt that later turns restore
  verbatim ([chapter 3](03-prompt-construction.md)).

## 8.4 Input admission and the owner epoch

The gateway's session authority (`gateway/session_authority.py`) serializes input per session through the
durable FIFO in `session_admissions`:

- `hermes_state_runtime.py::admit_session_input(intent=...)` accepts `queue`, `steer` or `redirect`; it is
  idempotent on `(principal_id, target_session_id, request_id)` plus the payload digest, and the queue is
  capped (`ADMISSION_QUEUE_MAX = 32`).
- At boot, `begin_runtime_epoch` increments the single `runtime_epoch` row; claims stamp `owner_epoch` and
  `generation`, and settlement checks the epoch.
- An input that was `started` when its owner died becomes `unknown` at the next owner start and is never
  replayed; later inputs wait until it is resolved.

```mermaid
stateDiagram-v2
    [*] --> queued: admit_session_input
    queued --> started: claim_session_input (owner_epoch, generation)
    started --> terminal: turn settled
    queued --> terminal: cancelled (outcome cancelled)
    started --> unknown: owner process died
    unknown --> terminal: resolved by operator or client (prompt.resolve_unknown)
    terminal --> [*]
```

Who writes sessions: the upstream design makes each profile's gateway the canonical writer of its
sessions, with CLI, TUI, Desktop, API, ACP, cron, Bot Chat and Kanban clients admitting input over
`/api/ws` (`session-storage.md`). The SynthPulse WebUI, however, constructs `AIAgent` in-process
([chapter 13](13-gateways-and-platforms.md#139-the-webui-boundary)) and relies on the cross-process durable
turn lease (`agent/turn_facade_lease.py`, table `session_turn_leases`) so only one process at a time loads,
runs and flushes a given session.

## 8.5 WAL, write contention and the registry

- **Journal mode.** `database.journal_mode` (`wal` default, `delete` for filesystems without safe WAL such
  as some network or virtual filesystems), resolved by `hermes_state_wal.py::resolve_journal_mode`. When WAL
  is refused (`locking protocol`, `not authorized`, `disk i/o error`) the store falls back to `DELETE`. The
  WAL size is limited to 64 MiB (`_WAL_SIZE_LIMIT_BYTES`). On macOS `synchronous=FULL` is enforced.
- **Write patience.** `SessionDB` uses a 1 s SQLite busy timeout plus time-budgeted retries with jitter:
  `_WRITE_PATIENCE_S = 20.0` for routine writes, `_TRANSCRIPT_WRITE_PATIENCE_S = 60.0` for transcript
  writes (their failure aborts the turn), `_ACTIVITY_WRITE_PATIENCE_S = 0.5` for observation-only writes;
  `BEGIN IMMEDIATE` transactions; a passive WAL checkpoint every `_CHECKPOINT_EVERY_N_WRITES = 50` writes
  (`hermes_state.py`).
- **Lock owner diagnostics.** When a writer exhausts its budget the turn ends with
  `session_persistence_failed:locked` and, on Linux, `hermes_state_lockowners` logs which process held the
  WAL write lock (read from `/proc/locks`).
- **Shared registry.** Each bare `SessionDB()` used to mint its own writer connection and close-time
  checkpoint, which could race. `hermes_state_registry.py` keeps one refcounted `SessionDB` per resolved path
  per process; `close()` on a shared instance releases one reference; a replaced file (restore, recovery
  swap) retires the old generation, which stays alive until its holders release it. Teardown happens outside
  the registry lock.

```mermaid
flowchart LR
    c1["agent turn"] --> acq["registry.acquire(path)"]
    c2["cron job"] --> acq
    c3["WebUI request"] --> acq
    acq --> gen{"current generation for path?"}
    gen -->|yes| ref["refcount + 1, return shared SessionDB"]
    gen -->|no or inode changed| open["open new generation, retire old one"]
    open --> ref
    ref --> use["reads from pool, writes through one writer connection"]
    use --> rel["release(db): refcount - 1"]
    rel --> last{"last reference of a retired or closing generation?"}
    last -->|yes| close["checkpoint and close outside the registry lock"]
```

## 8.6 Test isolation

Tests must use a temporary `HERMES_HOME` or an explicit temporary database path; a live-system guard raises
before a test process opens a production `state.db` (`hermes_state.py::_ensure_test_isolation`,
"Test isolation guard" in `session-storage.md`). Never export the test-only bypass variable in a normal
shell.

## 8.7 Useful commands

- `hermes sessions list`, `hermes sessions recover` (row-bearing tables only, ledger excluded),
  `hermes backup` (full copy including the ledger).
- The `session_search` tool queries the FTS5 indexes without an LLM call (`tools/session_search_tool.py`).
