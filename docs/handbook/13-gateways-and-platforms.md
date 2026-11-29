# 13. Gateways, messaging platforms and the WebUI boundary

The **gateway** is the long-running process that connects the engine to the outside world: messaging
platforms (Telegram, Slack, Discord, e-mail, ...), the OpenAI-compatible API server, webhooks, the cron
ticker and background watchers. One gateway process can serve many profiles (multiplexing).

Area rules: `gateway/AGENTS.md` (read section "Profile scope" before touching anything that runs outside a
turn). Upstream long form: `website/docs/developer-guide/gateway-internals.md`,
`website/docs/developer-guide/multiplexing-gateway.md`, `website/docs/developer-guide/gateway-session-lifecycle.md`,
`website/docs/developer-guide/gateway-local-sessions.md`, `website/docs/developer-guide/adding-platform-adapters.md`,
`gateway/platforms/ADDING_A_PLATFORM.md`.

## 13.1 Shape

`gateway/run.py` is the facade: it provides `start_gateway()` and `GatewayRunner` (run with
`python -m gateway.run` or `hermes gateway run`). `GatewayRunner` is built from about 19 mixins, each in a
`run_*.py` sibling. `gateway/run_bootstrap.py::start_gateway` calls `runner.start()`, waits for shutdown and
calls `runner.stop()`.

| Phase | Owner files |
|---|---|
| Startup | `run_startup.py::GatewayStartupMixin.start` (recover previous run, prefilter platforms, connect, start secondary profiles, wiring, background watchers), `run_bootstrap.py`, `run_runtime_init.py`, `run_runtime.py` (per-profile session authority) |
| Adapters | `run_adapters.py::GatewayAdapterLifecycleMixin` (connect with timeout, reconnect watcher, per-profile message handlers), `gateway/platform_registry.py` (lazy loading) |
| Inbound | `run_inbound.py::GatewayInboundMixin._handle_message` plus `run_inbound_hooks.py`, `run_inbound_consumer.py`, `run_inbound_media.py`, `run_inbound_transcription.py`, `run_inbound_unauthorized.py`; busy sessions in `run_busy.py` |
| Turn | `run_turn.py::GatewayTurnMixin`, `run_turn_prepare.py`, `run_turn_runner.py::TurnRunner`, `run_turn_persistence.py`, `run_turn_hygiene.py`, `run_turn_progress.py` |
| Delivery | `gateway/platforms/base.py` (final send), `gateway/delivery.py` (`DeliveryRouter` for cron and targets), `gateway/delivery_ledger.py` (durable obligations: pending, attempting, delivered or failed, abandoned) |
| Agent cache | `run_agent_cache.py::GatewayAgentCacheMixin`, `gateway/agent_cache_pressure.py` |
| Shutdown | `run_shutdown.py::GatewayShutdownMixin.stop`, `run_shutdown_session_end.py` |

## 13.2 One platform message, end to end

```mermaid
sequenceDiagram
    autonumber
    participant PL as platform (for example Telegram)
    participant AD as adapter (plugins/platforms/NAME)
    participant BA as BasePlatformAdapter
    participant GR as GatewayRunner
    participant AU as session authority
    participant TR as TurnRunner
    participant AG as AIAgent
    participant LG as delivery ledger

    PL->>AD: raw event
    AD->>BA: handle_message(MessageEvent)
    BA->>BA: canonical identity, busy guard
    BA->>GR: profile message handler in profile scope
    GR->>GR: _handle_message: authorize, pending reply intercepts
    GR->>AU: authority admission (may queue durably and stop here)
    GR->>GR: idle commands, claim session slot
    GR->>GR: _handle_message_with_agent: resolve session, prepare turn
    GR->>GR: acquire per-session turn lease, emit agent:start hook
    GR->>TR: run on executor with inactivity watchdog
    TR->>AG: run_conversation (cached agent or new one)
    AG-->>TR: result
    TR-->>GR: response, emit agent:end, persist transcript
    GR-->>BA: response text
    BA->>LG: record obligation
    BA->>AD: send with retry
    AD->>PL: reply
    BA->>LG: finalize obligation
```

Steps from the code (`gateway/platforms/base.py`, `gateway/run_inbound.py`, `gateway/run_turn.py`):

1. The adapter builds a `MessageEvent` and calls `BasePlatformAdapter.handle_message`, which canonicalizes
   identity and applies the busy guard (an active session goes to `_handle_message_while_active`).
2. The message handler installed by `run_adapters.py` enters `_async_profile_runtime_scope(home)` and calls
   `GatewayRunner._handle_message`.
3. `_handle_message` runs authorization (`_hm_admit_event`), pending reply intercepts, authority admission
   (may admit into the durable FIFO and stop), the running-session path, idle commands, session slot claim
   and post-admission consumers, then `_handle_message_with_agent`.
4. `_handle_message_with_agent` resolves the session, prepares the turn (including
   `_hmwa_acquire_turn_lease`), emits `agent:start`, and runs the agent through `TurnRunner` on an executor
   with an inactivity watchdog.
5. After the turn: shape the response, post-turn hooks (`agent:end`), persist the transcript, return the
   text.
6. Back in the base adapter: `_send_final_text` and `send_final_ledgered` record a ledger obligation, send
   with retry, finalize the obligation, then deliver attachments.

## 13.3 Multiplexing: one process, many profiles

- `gateway.multiplex_profiles` (default `true`; env `GATEWAY_MULTIPLEX_PROFILES` wins over config) controls
  whether one process serves several profiles' **adapters**. An unset flag is decided at boot by
  `hermes_cli/gateway_multiplex_mode.py::resolve_multiplex_mode`. Cron ticks every profile regardless
  ([chapter 14](14-cron.md)).
- `GatewayRunner.__init__` calls `agent.secret_scope.set_multiplex_active(...)`, which makes unscoped secret
  reads fail closed.
- Profiles to serve come from `hermes_cli/profiles.py::profiles_to_serve(...)`: default plus every live named
  profile, skipping tombstoned, parked and `gateway.standalone: true` profiles. Hot reconcile
  (`run_profile_reconcile.py`) grows and shrinks the set. (The upstream doc shows a `profile_allowlist`
  parameter that does not exist in this code.)
- Scope binding: `run.py::_profile_runtime_scope(home)` and its async twin set the Hermes home override, the
  secret scope (that profile's `.env`) and the terminal scope, and never write `os.environ`. The rule is
  scope per profile **activity**: routed turns, cache eviction, shutdown finalization, media delivery and
  cron all bind it.
- Routing identity: `gateway/session_identity.py::resolve_identity` pins a frozen `RoutingIdentity` per
  event; `gateway/profile_routing.py` matches `profile_routes`; a route to an unserved profile is dropped.
- Session keys look like `agent:{namespace}:{platform}:{chat_type}:{chat_id}` where the namespace is `main`
  or the profile name (`gateway/session.py`). API routes of secondary profiles are mirrored under
  `/p/<profile>/`.

```mermaid
flowchart LR
    subgraph proc["one gateway process"]
        runner["GatewayRunner"]
        subgraph pA["profile default"]
            aA["adapters"]
            sA["session authority and state.db"]
        end
        subgraph pB["profile B"]
            aB["adapters"]
            sB["session authority and state.db"]
        end
        ticker["cron ticker: every served home in turn"]
    end
    runner --> pA
    runner --> pB
    runner --> ticker
    aA -->|"_profile_runtime_scope(home A)"| sA
    aB -->|"_profile_runtime_scope(home B)"| sB
```

## 13.4 Platform adapters

Core keeps only the base class and HTTP ingress adapters in `gateway/platforms/` (`base.py`,
`api_server*.py`, `webhook*.py`, `msgraph_webhook.py`, `shared_ingress.py`); every messaging platform is a
plugin under `plugins/platforms/`: a2a, bluebubbles, buzz, dingtalk, discord, email, feishu, google_chat,
irc, line, matrix, mattermost, ntfy, photon, qqbot, raft, signal, simplex, slack, sms, teams, telegram,
wecom, weixin, whatsapp, whatsapp_cloud, yuanbao. A generic relay adapter lives in `gateway/relay/`.

`BasePlatformAdapter` (`gateway/platforms/base.py`) contract:

- abstract: `connect(*, is_reconnect)`, `disconnect()`, `send(chat_id, content, reply_to, metadata) -> SendResult`,
  `get_chat_info`;
- optional: `edit_message`, `delete_message`, typing indicators, media senders (`send_image`, `send_voice`,
  `send_video`, `send_document`, `send_animation`), `send_exec_approval`, `send_clarify`, `send_draft`,
  processing start and complete callbacks, streaming TTS hooks;
- ingress: `handle_message`, `set_message_handler`, `set_busy_session_handler`;
- adapters with unique credentials take a scoped lock (`gateway.status.acquire_scoped_lock`); the IRC adapter
  is the reference example.

## 13.5 The API server

`gateway/platforms/api_server.py` (`APIServerAdapter`, aiohttp, default port 8642) refuses to start without
an `API_SERVER_KEY` of at least 16 characters that is not a placeholder. Every route is registered natively
and under `/p/{profile}/...`.

| Family | Examples |
|---|---|
| Health | `/health`, `/health/detailed`, `/v1/health` |
| OpenAI-compatible | `/v1/models`, `/v1/capabilities`, `POST /v1/chat/completions`, `/v1/responses` (`api_server_openai_routes.py`) |
| Runs | `POST /v1/runs`, `GET /v1/runs/{id}` and `/events`, `POST .../approval`, `/clarify`, `/steer`, `/resolve-unknown`, `/stop` (`api_server_runs.py`) |
| Sessions | `/api/sessions` CRUD, `/messages`, `/fork`, `/chat`, `/chat/stream`, `/model` |
| Jobs and cron | `/api/jobs` CRUD with pause, resume, run; `/api/cron/fire` |
| Other | `/v1/skills`, `/v1/toolsets`, platform events, browser control, artifacts, Bot Chat peer turns, room grants |

Governance is bound per request from the `X-Synthpulse-Actor` header ([chapter 15](15-governance.md)).
When a session authority exists, turns go through `gateway/session_api_turn.py::run_api_turn` and the
durable admission FIFO; otherwise the adapter builds an agent and runs it in an executor.

## 13.6 Session authority, admissions and leases

- `gateway/session_authority.py::SessionAuthority` runs the durable per-session FIFO
  (`admit_native`, `submit`, `attach`, `detach`, `interrupt`, `steer_agent`, `respond`).
- `hermes_state_runtime.py::admit_session_input` writes `session_admissions` rows with intent `queue`,
  `steer` or `redirect`; at boot `begin_runtime_epoch` starts a new owner epoch and `recover_session_inputs`
  marks orphaned started inputs `unknown` ([chapter 8](08-sessions-and-state-db.md)).
- Busy behaviour: `interrupt`, `steer` or `queue` (`gateway/session_busy_controls.py`).
- `gateway/turn_lease.py::SessionTurnLeaseRegistry`: an asyncio lease per resolved session id around the
  load, run and flush region; a waiter that times out fails closed (`TurnLeaseTimeoutError`). The agent adds
  the cross-process durable lease ([chapter 2](02-agent-turn-loop.md)).
- Local clients (CLI, TUI, Desktop) talk to the gateway over WebSocket (`hermes_cli/web_routers/chat_ws.py`,
  `tui_gateway/ws.py`); an accepted receipt means durable admission, not completion.

## 13.7 Agent cache and timeouts

- The gateway caches `AIAgent` instances per session in an LRU (`_AGENT_CACHE_MAX_SIZE = 128`,
  `_AGENT_CACHE_IDLE_TTL_SECS = 3600` in `gateway/run.py`); config `agent.agent_cache` (`max_size`,
  `idle_ttl_secs`, `memory_high_mb` default `auto`, `max_evictions_per_pass`, `protect_recent`).
  `gateway/agent_cache_pressure.py` soft-evicts least recently used agents when anonymous RSS exceeds the
  budget (auto: 0.65 of the cgroup limit, 512 MB floor); evicted agents are rebuilt from the persisted session.
  Eviction commits memory under the owning profile (`_run_release_in_profile_scope`).
- `HERMES_AGENT_TIMEOUT` is an **inactivity** timeout (default 1800 s, `0` unlimited), warning at
  `HERMES_AGENT_TIMEOUT_WARNING` (default 900 s); config `agent.gateway_timeout` is bridged to it. It is
  enforced by `run_turn.py::_run_agent_start_turn_worker` and a daemon watcher thread that keeps running when
  asyncio is starved.

## 13.8 Gateway event hooks

`gateway/hooks.py`: hooks live in `<profile home>/hooks/<name>/` with `HOOK.yaml` and `handler.py`
(`handle(event_type, context)`, sync or async); errors never block. Events: `gateway:startup`,
`session:start`, `session:end`, `session:reset`, `agent:start`, `agent:step`, `agent:end`, `command:*`. One
registry per served profile home. No built-in hooks ship (`gateway/builtin_hooks/` holds only a docstring).

## 13.9 The WebUI boundary

The SynthPulse WebUI is a separate repository. It does **not** talk to the engine over the API server for
chat; it imports the engine and runs `AIAgent` **in process**.

```mermaid
flowchart LR
    subgraph webui["WebUI process (separate repo)"]
        launcher["scripts/with_agent_runtime.py"]
        rt["api/agent_runtime.py: lazy import of run_agent.AIAgent"]
        stream["api/streaming.py: build AIAgent, run_conversation, SSE events"]
        appr["approval mirror and SSE approval event"]
    end
    subgraph engine["engine checkout (this repo)"]
        aia["run_agent.AIAgent"]
        approval["tools/approval.py"]
        cron["cron.jobs, cron.scheduler"]
        state["hermes_state.SessionDB"]
        other["agent.*, tools.*, hermes_cli.* helpers"]
    end
    launcher -->|"engine python, PYTHONPATH with engine and webui"| rt
    rt --> aia
    stream --> aia
    stream -->|"set_current_session_key, register_gateway_notify"| approval
    approval --> appr
    stream --> cron
    stream --> state
    stream --> other
    aia --> mg["model gateway (router)"]
```

What the WebUI relies on (read from the WebUI repository only to describe this boundary):

- **Launcher.** `scripts/with_agent_runtime.py` locates the engine directory (`HERMES_WEBUI_AGENT_DIR`, else
  the default checkout under the Hermes root), picks the engine's own Python through the engine's `pm`
  package, puts the engine and the WebUI on `PYTHONPATH` and re-executes into that interpreter. The WebUI
  state directory defaults to `<HERMES_HOME>/webui` (`webui.state_dir`, legacy env `HERMES_WEBUI_STATE_DIR`,
  see `hermes_cli/config_defaults_synthpulse.py`).
- **Agent construction.** The WebUI imports `run_agent.AIAgent` lazily and refuses to mix modules when the
  engine revision changed after load. Its streaming module builds the agent with keyword arguments and calls
  `run_conversation`, translating callbacks into SSE events.
- **Engine modules imported directly** include `cron.jobs`, `hermes_cli.models`, `agent.model_metadata`,
  `tools.skills_tool`, `tools.async_delegation`, `hermes_cli.auth`, `agent.auxiliary_client`,
  `tools.process_registry`, `tools.approval`, `hermes_cli.profiles`, `tools.registry`,
  `hermes_cli.runtime_provider`, `agent.credential_pool`, `hermes_state` and `cron.scheduler`. Treat these as a
  de facto API: renaming them breaks the WebUI.
- **Compatibility re-exports** in the engine are marked with the comment "SynthPulse WebUI compatibility":
  `tools/approval.py` (session key setters and `_ApprovalEntry`), `tools/mcp_tool.py` (lazy resolution of
  moved MCP entry points), `cron/scheduler.py` (`_KNOWN_DELIVERY_PLATFORMS`). Keep them when refactoring.
- **Approvals** reach the browser through `set_current_session_key` and `register_gateway_notify`
  ([chapter 5](05-tools-and-approvals.md)).
- **Governance** is bound by the WebUI per run ([chapter 15](15-governance.md)).
- **Provider identity.** The WebUI must pass `requested_provider` so a named router route survives
  normalization (`docs/router-provider-wait-timeouts.md`).
- Engine and WebUI are released as a pair; restart both long-lived processes when deploying
  (`SYNTHPULSE.md`).
