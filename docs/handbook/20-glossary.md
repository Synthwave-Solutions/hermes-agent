# 20. Glossary

| Term | Meaning |
|---|---|
| **AIAgent** | The engine's agent class (`run_agent.py`), one instance per conversation; runs turns with `run_conversation`. |
| **API mode** | Wire format of a model call: `chat_completions`, `codex_responses`, `anthropic_messages`, or opt-in `codex_app_server`. |
| **Admission** | A durable request to deliver input to a session (`session_admissions`, intents `queue`, `steer`, `redirect`). |
| **Auxiliary call** | A side model call (compression summary, vision, titles, curator) routed through `agent/auxiliary_client.py`. |
| **Background review** | An optional fork after a turn that may update memory and skills (`agent/background_review.py`). |
| **Bot Chat** | A profile's canonical bot conversation; also a cron delivery target (`bot-chat:<profile>`). |
| **Cache break** | Any change to the cached prompt prefix; only compression is sanctioned. |
| **check_fn** | A tool's availability probe (reachability or opt-in for the current profile), TTL-cached. |
| **Compaction (in place)** | Compression that keeps the session id: old rows `active=0`, new rows `active=1`. |
| **Context tier** | Middle tier of the system prompt: caller message, project context files, workspace snapshot. |
| **Credential pool** | Several keys for one provider, rotated on rate limit and auth errors (`agent/credential_pool.py`). |
| **Delegation** | Handing work to child agents with `delegate_task` (leaf or orchestrator role). |
| **Delivery ledger** | The gateway's durable record of owed replies (`delivery_obligations`). |
| **Facade and siblings** | Code layout rule: a facade module keeps public entry points, `<stem>_<topic>.py` siblings own the behaviour. |
| **Fallback chain** | Ordered `fallback_providers` entries tried when the primary model fails. |
| **Fire claim** | The lease a cron run holds on its job while firing (heartbeat 60 s, lease 300 s). |
| **FailoverReason** | The error class assigned by `agent/error_classifier.py`, with recovery hints. |
| **Gateway** | The long-running process for platforms, the API server, cron and watchers (`gateway/run.py`). |
| **Governance context** | The frozen `DashboardGovernanceContext` describing who is acting and what they may do. |
| **HERMES_HOME** | The active profile's home directory; resolved with `get_hermes_home()`. |
| **Hardline pattern** | A command pattern that is always blocked and cannot be approved. |
| **Iteration budget** | Count of model calls a turn (and each child) may make. |
| **Lifecycle guard** | Cron check that refuses jobs which restart or stop the gateway from inside it. |
| **Model gateway** | The installation's single OpenAI-compatible router that every model call must use when enforcement is on (`agent/model_gateway.py`). |
| **Multiplexing** | One gateway process serving several profiles' adapters (`gateway.multiplex_profiles`). |
| **Owner epoch** | Counter in `runtime_epoch`, incremented at each authority start; fences stale claims. |
| **pending_slot** | Cron stamp recording an advanced but not yet claimed occurrence, restored once if its owner died. |
| **Persist before execute** | Rule that the assistant row with tool calls is durable before any tool side effect. |
| **Phase helper** | One step of the turn loop in `agent/turn_*.py`, called through `_run_phase`. |
| **Profile** | An isolated Hermes home for one person or bot. |
| **Profile scope** | The bound home, secret scope and terminal scope for work done on behalf of one profile. |
| **Scoped profile** | A SynthPulse profile confined to assigned project folders by the profile scope guard. |
| **Scout** | SynthPulse proactive job type (`managed_by: scout`) with packages in `deploy/synthwave-scout/`. |
| **Session authority** | The gateway component that owns a profile's session FIFO (`gateway/session_authority.py`). |
| **SessionDB** | The `state.db` access class (`hermes_state.py`), shared per path through the registry. |
| **Skill** | A folder with `SKILL.md` instructions, indexed in the prompt and loaded with `skill_view`. |
| **Stable tier** | First tier of the system prompt: identity, guidance, coding brief. |
| **Steer** | A user correction delivered mid-turn as a standalone user row after a tool result. |
| **Stale-code yield** | A gateway whose checkout changed under it hands cron ticks to a fresh gateway. |
| **Toolset** | A named group of tools; a registered tool is exposed only when a toolset names it. |
| **Turn** | Processing one user message until a final answer, interrupt or failure. |
| **Turn lease** | Lock ensuring one process at a time runs a given session's turn (`session_turn_leases`, `gateway/turn_lease.py`). |
| **Volatile tier** | Last tier of the system prompt: skills index, memory snapshots, profile line, date, runtime environment. |
| **Wake gate** | A cron pre-run script printing JSON `{"wakeAgent": false}` as its last line, which skips the agent. |
| **WAL** | SQLite write-ahead logging, the default journal mode of `state.db`. |
| **YOLO** | Approval bypass, per session or process-wide (`HERMES_YOLO_MODE`, frozen at import). |
