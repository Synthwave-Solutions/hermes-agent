# 19. Troubleshooting

Start with the logs of the affected profile: `<HERMES_HOME>/logs/agent.log`, `errors.log` and `gateway.log`
(`hermes logs`). Most failures carry a typed `turn_exit_reason` or `last_status` that points to the right
chapter.

## 19.1 Turn-level symptoms

| Symptom | Likely cause | Where to look |
|---|---|---|
| Turn ends with `session_persistence_failed` (often `:locked`) | Another process held the SQLite write lock longer than the write patience (60 s for transcript writes) | `errors.log`: the lock owner line from `hermes_state_lockowners` names the PID. [Chapter 8](08-sessions-and-state-db.md#85-wal-write-contention-and-the-registry) |
| Turn ends with `context_compression_timeout` | Turn-start preflight compression did not finish in time | `agent/turn_context.py` (`PreflightCompressionTimedOut`); try `/compress` or a new session. [Chapter 7](07-compression-and-recovery.md) |
| "max compression attempts reached" | Compression could not bring the request under threshold within `compression.max_attempts` (default 3) | Large tool schemas or huge tool results; raise `max_attempts` or prune. [Chapter 7](07-compression-and-recovery.md) |
| Turn ends with `guardrail_halt` | Tool guardrail loop cap tripped | `agent/tool_guardrails.py`, `loop_caps`. [Chapter 5](05-tools-and-approvals.md) |
| Turn ends with `pending_tool_result` | The model stopped right after a tool result without answering | `agent/turn_finalizer.py`; the engine closes the transcript with a visible explanation. [Chapter 2](02-agent-turn-loop.md#27-finalization) |
| "Model fallback: X via P unavailable ..." notice | Primary failed with a fallback-eligible reason after retries | `agent/chat_completion_helpers.py::try_activate_fallback`; `errors.log` shows the classified reason. [Chapter 4](04-providers-and-routing.md) |
| `ModelGatewayRefused` | Gateway enforcement is on and a direct provider route was requested | `agent/model_gateway.py`; route the model through the gateway or adjust the profile's `model_gateway` block |
| `ModelGatewayUnavailable` | Enforcement is on but the gateway URL or key file is unusable | `SP_MODEL_GATEWAY_URL`, `SP_MODEL_GATEWAY_KEY_FILE`, `model_gateway.base_url` |
| Slow first turn on a router route | Context metadata reconciliation or constructor work | `docs/constructor-timings.md`, `docs/router-context-catalog.md`, `docs/router-cached-context-recheck.md`, `docs/explicit-router-metadata.md` |
| Router route waits far too long on a stuck stream | The named router identity was lost and local-model patience applied | `docs/router-provider-wait-timeouts.md`: the caller must pass `requested_provider` |
| Prompt cache misses every turn | The stored system prompt no longer matches the runtime (cwd or host changed) or a capability epoch changed | WARNING lines from `_restore_or_build_system_prompt` in `agent/conversation_loop.py`. [Chapter 3](03-prompt-construction.md) |
| Gateway kills a long turn | Inactivity, not wall-clock, exceeded `HERMES_AGENT_TIMEOUT` (1800 s) | A tool that blocks without progress; `gateway/run_turn.py`. [Chapter 13](13-gateways-and-platforms.md#137-agent-cache-and-timeouts) |
| `UnscopedSecretError` | Code read a secret outside a bound profile scope while multiplex is active | Fix the spawn or thread site to bind the scope (`spawn_context_thread`, `served_profile_child_env`), never fall back to `os.getenv`. [Chapter 9](09-profiles-and-hermes-home.md#93-one-process-many-profiles) |
| A secondary profile's data shows up in the default profile | Work ran outside `_profile_runtime_scope` (module global or `os.environ` read) | `gateway/AGENTS.md` section "Profile scope" |

## 19.2 Tools, approvals and governance

| Symptom | Likely cause | Where to look |
|---|---|---|
| "Tool denied by dashboard governance: ..." | Actor lacks the grant, or the policy is in `enforce` with a deny | `hermes governance preview`, audit file `dashboard-governance-audit.jsonl`. [Chapter 15](15-governance.md) |
| Command blocked with no prompt | Hardline pattern, user deny rule, or scoped profile outside its folders | `tools/approval_detection.py::HARDLINE_PATTERNS`, `_check_profile_scope_guard`. [Chapter 5](05-tools-and-approvals.md) |
| Cron or other headless run never asks for approval | By design: unattended contexts apply their deny or approve rules | `tools/approval.py::_unattended_contexts` |
| Approval card never appears in the UI | Session key or notifier not bound for the turn | `set_current_session_key`, `register_gateway_notify`. [Chapter 5](05-tools-and-approvals.md#how-approvals-reach-a-ui) |
| Expected parallel tools run one by one | A barrier tool in the batch, overlapping write paths, or an MCP server without `supports_parallel_tool_calls` | `agent/tool_dispatch_helpers.py::_plan_tool_batch_segments`. [Chapter 2](02-agent-turn-loop.md#parallel-execution) |
| MCP tools missing | Server failed to connect (cooldown), suspicious-server filter, include and exclude filters, or governance projection | `tools/mcp_tool_discovery.py`, `hermes mcp ...`. Remember names are `mcp__server__tool`. [Chapter 12](12-mcp.md) |
| MCP tool asks for approval every time | Server trust is `untrusted` (or an unrecognized value) and the tool is not read-only | `trust:` in `mcp_servers`. [Chapter 12](12-mcp.md) |
| Subagent request refused for capacity | Too many concurrent units on a non-WebUI platform | `delegation.max_concurrent_children`. [Chapter 6](06-subagents-and-delegation.md) |

## 19.3 Cron

| Symptom | Likely cause | Where to look |
|---|---|---|
| Job never fires | Paused, disabled, or a profile running its own gateway owns the store | `hermes cron list`, `hermes cron status`. [Chapter 14](14-cron.md) |
| `hermes cron status` says the gateway runs STALE code and fires nothing | Checkout updated under a running gateway; it yields every tick | Restart the gateway (drain-first). [Chapter 14](14-cron.md#144-the-tick) |
| System-crontab `hermes cron tick` skips agent jobs | Headless ticks refuse when no gateway owns the home | `cron/scheduler_gateway_gate.py`; run a gateway instead |
| Missed runs after downtime were skipped | `cron.catch_up_missed: false`, or the miss was past grace for a one-shot | Logged skip reason. [Chapter 14](14-cron.md#144-the-tick) |
| Job `state` is `error` | Next run of a recurring schedule could not be computed (for example `croniter` missing in the gateway's Python) | `last_error` on the job |
| `last_status` stays `delivery_queued` | No gateway has drained the durable delivery queue yet | Gateway housekeeping; `cron/delivery_queue.py` |
| `last_status` is `delivery_failed` | Target unreachable, Bot Chat target without a running authority, or send outcome unknown | `last_delivery_error`, `hermes cron runs` |
| Script refused or "Script not found" | Script given as a command line, or path outside this profile's `scripts/` | `cron/scheduler_script.py::_resolve_script_path` |
| Job creation fails with `GatewayLifecycleBlocked` | The prompt or script restarts or stops the gateway | `cron/lifecycle_guard.py`; such jobs are never allowed |
| Agent job refuses to run with a config error | `config.yaml` is not parseable | `require_parseable_user_config`; fix the YAML |

## 19.4 WebUI pairing

| Symptom | Likely cause | Where to look |
|---|---|---|
| WebUI refuses turns after an engine update (`AgentRuntimeChangedError` on the WebUI side) | The engine revision changed while the WebUI process had it loaded | Restart the WebUI after deploying the engine. [Chapter 17](17-deployment-and-upgrades.md) |
| Import errors in the WebUI after an engine refactor | A module or symbol the WebUI imports directly was moved | List in [chapter 13](13-gateways-and-platforms.md#139-the-webui-boundary); keep compatibility re-exports |
