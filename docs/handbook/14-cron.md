# 14. Cron scheduler

Scheduled jobs let an agent run unattended: a daily brief, a nightly check, a weekly report. Cron in this
engine is per profile, runs inside the gateway process, and executes each job in a fresh agent session.

Area rules: `cron/AGENTS.md` (hardening invariants, read it before editing). Upstream long form:
`website/docs/developer-guide/cron-internals.md`, `website/docs/developer-guide/chronos-managed-cron-contract.md`.

## 14.1 Files

| File | Role |
|---|---|
| `cron/jobs.py` | Job store: model, validation, atomic read and write of `<HERMES_HOME>/cron/jobs.json`, due-job evaluation (`_evaluate_due_job`), `mark_job_run`, `claim_job_for_fire` |
| `cron/scheduler.py` (+ `scheduler_*.py`) | Execution: `run_job`, prompt preparation, agent construction, delivery, failure handling |
| `cron/scheduler_tick.py::tick` | One tick: lock, due scan, pre-dispatch advance, dispatch |
| `cron/scheduler_provider.py` | Trigger providers (`InProcessCronScheduler` built in, named providers such as Chronos), multiplex ticker (`_start_multiplex`, `_profile_cron_scope`) |
| `cron/scheduler_thread.py::SupervisedTickerThread` | Ticker supervision per served home |
| `cron/scheduler_prompt.py` | `_build_job_prompt`, skills loading, `context_from`, wake gate, injection scan |
| `cron/scheduler_script.py` | Pre-run and `no_agent` scripts, `_resolve_script_path` |
| `cron/scheduler_delivery.py` | Delivery target resolution and sending, Bot Chat delivery |
| `cron/delivery_queue.py`, `cron/delivery_outcome.py` | Durable delivery queue (`cron/deliveries.db`) and write-back of outcomes |
| `cron/occurrences.py`, `cron/executions.py` | Missed-occurrence accounting and executions ledger |
| `cron/lifecycle_guard.py` | Refuses jobs that would restart or stop the gateway from inside it |
| `cron/scheduler_gateway_gate.py` | Headless ticks refuse instead of spawning a gateway |
| `tools/cronjob_tools.py` | Model-facing `cronjob` / `cronjob_manage` tool |
| `hermes_cli/cron.py` | `hermes cron list, add, edit, pause, resume, run, remove` |

## 14.2 A job record

Jobs live in `<HERMES_HOME>/cron/jobs.json` (each profile has its own; atomic write via temp file and
rename). The upstream doc shows the full JSON shape. Important fields:

| Field | Meaning |
|---|---|
| `id`, `name` | Identity |
| `prompt` | Task text for the agent |
| `schedule` | `{kind, expr, display}`; kinds include one-shot, interval and cron expression |
| `skills` | Skills loaded into the prompt in order (legacy single `skill` is normalized) |
| `script` | Pre-run script file whose stdout is injected into the prompt |
| `no_agent` | The script **is** the job: no model call, stdout is delivered |
| `context_from` | Chain the last output of job A into job B's prompt |
| `workdir` | Run with that directory's `AGENTS.md` or `CLAUDE.md` loaded |
| `model`, `provider`, `base_url` | Pin the job's route (pinned jobs get no global fallback chain) |
| `deliver` | Target(s): `origin`, `local`, a bare platform (home channel), `platform:target[:thread]`, `bot-chat[:profile]` |
| `repeat` | `{times, completed}` |
| `state`, `enabled` | `scheduled`, `paused`, `completed`, `error` |
| `next_run_at`, `last_run_at`, `last_status`, `last_error`, `last_delivery_error` | Bookkeeping |
| `pending_slot`, `fire_claim` | Occurrence accounting and the fire lease (below) |
| `managed_by` | For example `scout`: such jobs use the owning profile's current CLI tool selection |

Schedules accept durations (`30m`, `2h`, `1d`), "every" phrases (`every 2h`, `every monday 9am`), 5-field
cron expressions (`0 9 * * *`) and ISO timestamps (one-shot).

### `last_status` values

| Value | Meaning |
|---|---|
| `ok` | Run succeeded and, when targeted, delivery was confirmed |
| `delivery_queued` | Run succeeded; the send sits in the durable delivery queue |
| `error` | Run failed (`last_error`) |
| `delivery_failed` | Run succeeded but output never reached its target (`last_delivery_error`) |
| `blocked_config` | Pre-dispatch validation refused to burn a run |

Never test `last_status == "ok"` to mean "the user got the result"; map every literal.

## 14.3 Prompt jobs and script jobs

```mermaid
flowchart TD
    fire["run_job(job)"] --> cfg{"config.yaml parseable? (agent jobs only)"}
    cfg -->|no| fail["error result, refuse to run"]
    cfg --> na{"no_agent?"}
    na -->|yes| nar["_run_no_agent_job: run script, stdout is the output (no model)"]
    na -->|no| empty{"payload empty?"}
    empty -->|yes| pause["block and pause the job"]
    empty --> mon["monitor gate (optional cheap check)"]
    mon --> scr{"script attached?"}
    scr -->|yes| run["run pre-run script (timeout 3600 s by default)"]
    run --> wake{"last stdout line is JSON with wakeAgent false?"}
    wake -->|yes| silent["silent run: no model call, no delivery"]
    wake -->|no| build["_build_job_prompt: skills, context_from, script output, delivery hint"]
    scr -->|no| build
    build --> scan{"prompt-injection scan passes?"}
    scan -->|no| blocked["blocked result, operator told why"]
    scan --> agent["fresh AIAgent(platform cron, skip_memory False, skip_background_review True)"]
    agent --> conv["run_conversation(prompt)"]
    conv --> out["output document plus final response"]
    nar --> deliver["_deliver_result"]
    out --> deliver
```

Details from `cron/scheduler.py::_prepare_job_prompt` and the agent constructor call:

- `no_agent` jobs short-circuit before `run_agent` is imported or the session database is opened.
- The **wake gate** (`cron/scheduler_prompt.py::_parse_wake_gate`): only a last non-empty stdout line that is
  JSON `{"wakeAgent": false}` skips the agent; anything else wakes it.
- The cron agent is built with `platform="cron"`, `quiet_mode=True`, `skip_context_files` unless a
  `workdir` is set (SOUL.md always loads), `skip_memory=False` and `skip_background_review=True`, its own
  fresh `session_id`, the profile's fallback chain (unpinned jobs only) and credential pool. Note that
  `agent/AGENTS.md` and `cron/AGENTS.md` still say cron passes `skip_memory=True`; the code at this commit
  passes `False`.
- The `cronjob` toolset is disabled inside cron runs (recursion guard). Approvals never block: cron is an
  unattended context ([chapter 5](05-tools-and-approvals.md)).
- Inactivity watchdog: an agent session idle for `HERMES_CRON_TIMEOUT` seconds (default 600, `0` = unlimited)
  is interrupted. This is idle time, not wall-clock. Scripts are bounded separately by the script timeout
  (`cron.script_timeout_seconds` or `HERMES_CRON_SCRIPT_TIMEOUT`, default 3600 s).
- A response starting with `[SILENT]` suppresses delivery.

### The scripts directory rule

A cron `script` is always a **file** under the profile's own `<HERMES_HOME>/scripts/`, never a command line:

- `script='echo hi'` is refused at creation (`cron/AGENTS.md`).
- `cron/scheduler_script.py::_resolve_script_path` resolves relative, absolute and `~` paths and blocks any
  path that escapes the scripts directory (traversal, absolute path, symlink). Profiles never share scripts:
  a missing file reports that scripts are looked up only in this profile's folder.
- The subprocess cwd is the job's `workdir` when set, otherwise the scripts directory's parent; the process
  itself never `chdir`s.
- On timeout or cancellation the whole process tree is killed (`agent.deadline.kill_process_tree`).

### The lifecycle guard

`cron/jobs.py::create_job` calls `cron/lifecycle_guard.py::check_gateway_lifecycle(prompt, script)` on every
creation path. A job that restarts or stops the gateway from inside the gateway (`hermes gateway restart`,
`systemctl restart` of a gateway unit, launchctl variants, killing the gateway process) would create a
SIGTERM and respawn loop, so such specs raise `GatewayLifecycleBlocked`. The patterns are command-shaped
(anchored on concrete command identifiers) so prose does not trigger them, and referenced shell scripts are
scanned too (`contains_gateway_lifecycle_command_or_referenced_script`).

## 14.4 The tick

The in-process provider calls `cron/scheduler_tick.py::tick()` every 60 seconds. One gateway process ticks
**every** served profile's store, sequentially, under `_profile_cron_scope(home)` (home, secret scope and
terminal scope bound for the whole tick). `gateway.multiplex_profiles` gates adapters, not cron. A profile
that runs its own gateway is skipped (`gateway/run.py::_cron_profile_gate`).

```mermaid
sequenceDiagram
    participant TK as ticker thread
    participant SC as profile cron scope
    participant LK as cron/.tick.lock
    participant ST as jobs.json
    participant EX as executions ledger
    participant WP as per-home worker pool
    participant DL as delivery

    loop every 60 s, for each served profile home
        TK->>SC: enter _profile_cron_scope(home)
        SC->>LK: acquire per-home tick lock (skip tick if held)
        SC->>ST: load jobs, evaluate due jobs
        SC->>ST: advance next_run_at and stamp pending_slot (same save)
        SC->>EX: check completed occurrence for scheduled_instant
        SC->>WP: dispatch run_job (bounded by cron.max_parallel_jobs)
        WP->>ST: claim_job_for_fire (fire_claim, heartbeat every 60 s, lease 300 s)
        WP->>WP: run_job (script, agent)
        WP->>DL: deliver or queue delivery
        WP->>ST: mark_job_run (last_status, repeat, next state)
        SC->>LK: release
    end
```

Invariants (`cron/AGENTS.md`, cron-internals "Missed-occurrence contract"):

- **At most once per occurrence, every occurrence accounted for.** `tick()` advances `next_run_at` before
  dispatch and stamps `pending_slot`; a later scan that finds a stamp with a dead owner restores the instant
  once (`cron/occurrences.py`). The executions ledger's `scheduled_instant` blocks a second fire.
- **Catch-up.** Grace is half the period clamped to 120 s to 2 h (`cron/jobs.py::_compute_grace_seconds`).
  Late within grace: fire late. Past grace: collapse the backlog and fire once, or skip with a logged reason
  when `cron.catch_up_missed: false`. One-shots past their 120 s grace are retired.
- **Per-home locking.** `<home>/cron/.tick.lock` prevents duplicate ticks across processes for one store.
- **Headless ticks refuse, never spawn.** `hermes cron tick` from a system crontab skips agent jobs when no
  gateway owns the home (`cron/scheduler_gateway_gate.py`).
- **In-flight state is keyed by `(home, job id)`**, because two profiles may each have a job with the same
  name.
- **Stale-code yield.** A gateway whose checkout changed under it yields its tick to a fresh gateway, and
  `hermes cron status` reports it.

## 14.5 Job states

```mermaid
stateDiagram-v2
    [*] --> scheduled: create_job (lifecycle guard passed)
    scheduled --> paused: pause
    paused --> scheduled: resume (a past due instant is kept, then late or catch-up rules apply)
    scheduled --> firing: due scan, next_run_at advanced, pending_slot stamped
    firing --> scheduled: mark_job_run, next run computed
    firing --> completed: repeat count reached or one-shot done
    firing --> error: next run of a recurring schedule cannot be computed
    scheduled --> completed: one-shot past its grace is retired
    completed --> [*]

    state firing {
        [*] --> claimed: claim_job_for_fire (fire_claim lease)
        claimed --> running: script and or agent run
        running --> delivering: output ready
        delivering --> settled: delivered, queued, failed or silent
        settled --> [*]
    }
```

`firing` is not a value of the `state` field; it is the window in which a run holds its `fire_claim` and
the job is in the in-flight sets of the scheduler. The stored `state` values are `scheduled`, `paused`,
`completed` and `error` (`cron/jobs.py`). The `error` state is set when a recurring schedule's next run
cannot be computed (for example a missing `croniter` package); the job stays enabled so the schedule is not
silently dropped. How an `error` job returns to `scheduled` was not traced for this handbook.

## 14.6 Delivery

`cron/scheduler_delivery.py::_deliver_result` resolves the `deliver` value into targets and sends:

- **Live adapters** of the owning gateway when available; otherwise a standalone send or a queue entry for
  reconnect.
- **Durable queue:** an agent run with a delivery target and an `execution_id` hands its content to
  `cron/delivery_queue.py` (`cron/deliveries.db`) and books `last_status = "delivery_queued"`. The gateway
  housekeeping tick drains the queue; each row is claimed at most once
  (`pending -> delivering -> delivered | failed | suppressed`, a row whose claimer died becomes `unknown`
  and is never retried). `cron/delivery_outcome.py::settle_queued_delivery` writes the terminal outcome back
  onto the job, fenced on the `execution_id`.
- **Bot Chat** (`bot-chat`, `bot-chat:<profile>`): a machine-local pseudo-platform. The target profile's
  live authority receives a durable admission and runs a real inbound turn. Without a running authority the
  run is recorded `delivery_failed`.
- **Response wrapping:** `cron.wrap_response: true` adds a header and footer.
- **Session isolation:** cron output lives in the job's own session. Eligible deliveries may mirror a
  labelled brief into the reply-facing conversation at a turn boundary, preserving role alternation.

## 14.7 Governance and triggers

- Manual and scheduled fires carry validated per-fire trigger metadata through the owning gateway
  (`SYNTHPULSE.md`, `cron/run_context.py`); it is operational metadata, not a permission override. The owner
  loads the job and its policy from the owning profile's store.
- `cron/scheduler.py::run_job_governed` and the governance checks in `cron/jobs.py` apply the owner's
  dashboard governance to cron work ([chapter 15](15-governance.md)).
- `cron.provider` selects the trigger. Empty means the built-in in-process ticker; a named provider (for
  example `chronos` for scale-to-zero hosting) is loaded from `plugins/cron_providers/<name>/` or the profile's
  plugins. A missing or unavailable provider falls back to the built-in, so cron is never left without a
  trigger.

## 14.8 Operating cron

Subcommands of `hermes cron` (`hermes_cli/subcommands/cron.py`): `list`, `create`, `edit`, `pause`,
`resume`, `run`, `remove`, `status`, `runs`, `incidents`, `notepad`, `reassign`, `doctor`, `tick`.

- `hermes cron list` shows jobs and their last status; `hermes cron status` checks the scheduler, including
  stale-code yields; `hermes cron doctor` checks jobs for common health issues.
- `hermes cron run <id>` runs a job on the next scheduler tick.
- `hermes cron runs` shows run history, including outputs of runs whose delivery failed.
- `hermes cron tick` runs due jobs once and exits (headless: agent jobs are refused when no gateway owns the
  home).
- Output documents land in `<HERMES_HOME>/cron/output/`.
