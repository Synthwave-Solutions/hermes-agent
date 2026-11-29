# 16. Configuration and the CLI

## 16.1 Where settings come from

| Source | Holds | Code |
|---|---|---|
| `<HERMES_HOME>/config.yaml` | All behaviour | `hermes_cli/config.py` (`load_config`, `load_config_readonly`, `save_config`), defaults in `hermes_cli/config_defaults.py` |
| SynthPulse defaults | `model_gateway`, `webui`, `opencode`, `api_server`, `bot_desktop` blocks | `hermes_cli/config_defaults_synthpulse.py` (merged first into `DEFAULT_CONFIG`) |
| `<HERMES_HOME>/.env` | **Secrets only** (API keys, tokens) | `hermes_cli/env_loader.py`, read per profile through `agent.secret_scope.get_secret` |
| Installation env contract (SynthPulse) | Model gateway URL, key file, enforcement, audit salt file (`SP_*` variables) | `agent/model_gateway.py` |
| Legacy launcher env | Fallbacks for a few SynthPulse settings | `hermes_cli/synthpulse_settings.py` ([chapter 9](09-profiles-and-hermes-home.md#95-synthpulse-settings-per-profile)) |
| Process metadata | Governed caller, scheduler's current job, scoped-profile attestation | Deliberately not configuration (`SYNTHPULSE.md`, `HX002` exceptions) |

The contribution rubric in `AGENTS.md` rejects new `HERMES_*` environment variables for non-secret
configuration: behaviour belongs in `config.yaml`. `cli-config.yaml.example` documents the file and its
`_config_version` (51 at this commit). A corrupt `config.yaml` makes agent cron jobs refuse to run rather
than fall back to defaults (`require_parseable_user_config`, [chapter 14](14-cron.md)).

```mermaid
flowchart LR
    req["explicit request (CLI flag, API field, session override)"] --> cfg["config.yaml (profile)"]
    cfg --> envs[".env secrets and documented env overrides"]
    envs --> def["DEFAULT_CONFIG (config_defaults.py plus SynthPulse defaults)"]
    def --> eff["effective value"]
```

For provider selection the precedence is explicit request, then `config.yaml`, then environment, then
provider defaults ([chapter 4](04-providers-and-routing.md)). For SynthPulse settings an explicit
`config.yaml` value always wins over the legacy environment fallback.

## 16.2 Important sections of `config.yaml`

Defaults are taken from `hermes_cli/config_defaults.py` and `config_defaults_synthpulse.py` at this commit.

| Section | Key settings (default) | Chapter |
|---|---|---|
| `model` | default model, provider, `base_url`, `routing` (automatic model routing), `tiering`, `openai_runtime` | [4](04-providers-and-routing.md) |
| `providers` | named custom providers (for example the model router), per-provider timeouts and `enabled` | [4](04-providers-and-routing.md) |
| `fallback_providers`, `fallback` | runtime fallback chain (`[]`), `min_switch_reset_seconds` | [4](04-providers-and-routing.md) |
| `model_gateway` | `base_url: ""`, `enforce: false`, `module: "engine"`, `user_field: "pseudonym"`, `session_header: "X-SP-Session"` | [4](04-providers-and-routing.md) |
| `agent` | `max_turns` (None), `api_max_retries` (3), `auto_recovery_cycles` (5), `gateway_timeout`, `agent_cache`, `platform_hints` overrides, `reasoning_effort` | [2](02-agent-turn-loop.md) |
| `compression` | `threshold` (0.50), `target_ratio` (0.20), `tail_mode` (`lean`), `protect_last_n` (20), `max_attempts` (3), `failover_context_length` (fork, unset) | [7](07-compression-and-recovery.md) |
| `auxiliary` | per side task: provider, model, base URL, reasoning effort, `fallback_chain` | [4](04-providers-and-routing.md) |
| `delegation` | `max_iterations` (250), `max_concurrent_children` (10), `max_spawn_depth` (1), `orchestrator_enabled` (true) | [6](06-subagents-and-delegation.md) |
| `toolsets`, `tools` | enabled toolsets per platform | [5](05-tools-and-approvals.md) |
| `approvals` | `mode` (`manual`, `smart`, `off`) | [5](05-tools-and-approvals.md) |
| `terminal` | backend, cwd, daemon grace | [5](05-tools-and-approvals.md) |
| `mcp_servers` | MCP servers (no default entry); `mcp` holds runtime behaviour | [12](12-mcp.md) |
| `skills`, `curator` | `index_mode` (`full`), external dirs, curator schedule | [10](10-skills.md) |
| `memory` | `provider`, char limits | [11](11-memory.md) |
| `cron` | `provider` (empty = built in), `max_parallel_jobs` (None), `catch_up_missed`, `script_timeout_seconds`, `wrap_response` | [14](14-cron.md) |
| `gateway` | `multiplex_profiles`, `standalone`, platform settings | [13](13-gateways-and-platforms.md) |
| `dashboard` | `governance.policy_file` and dashboard options | [15](15-governance.md) |
| `api_server` | `disable_caller_governance` (SynthPulse) | [15](15-governance.md) |
| `webui`, `opencode` | WebUI state and attachment dirs, OpenCode binary and slots (SynthPulse) | [13](13-gateways-and-platforms.md) |
| `database` | `journal_mode` (`wal` or `delete`) | [8](08-sessions-and-state-db.md) |
| `platform_hints` | per-platform `append` or `replace` | [3](03-prompt-construction.md) |
| `plugins`, `hooks`, `security`, `logging`, `updates`, `display` | | |

`hermes config show | edit | get | set | unset | path | env-path | check | migrate` manage the file
(`hermes_cli/subcommands/config.py`). Use `hermes config set` or `save_config`; other writers are linted
(`scripts/check_config_yaml_writers.py`).

## 16.3 Environment variables you will meet

| Variable | Meaning |
|---|---|
| `HERMES_HOME` | Active profile home ([chapter 9](09-profiles-and-hermes-home.md)) |
| `HERMES_AGENT_TIMEOUT`, `HERMES_AGENT_TIMEOUT_WARNING` | Gateway turn inactivity timeout (1800 s) and warning (900 s) |
| `HERMES_CRON_TIMEOUT` | Cron agent inactivity timeout (600 s, `0` unlimited) |
| `HERMES_CRON_SCRIPT_TIMEOUT` | Cron script timeout (3600 s) |
| `HERMES_YOLO_MODE` | Process-wide approval bypass, frozen at import |
| `GATEWAY_MULTIPLEX_PROFILES` | Overrides `gateway.multiplex_profiles` |
| `API_SERVER_KEY` | Required key for the API server (16 characters or more) |
| `HERMES_DASHBOARD_GOVERNANCE_CONTEXT` | Serialized governance context for child processes (set by the engine, not by hand) |
| `SP_MODEL_GATEWAY_URL`, `SP_MODEL_GATEWAY_KEY_FILE`, `SP_MODEL_GATEWAY_ENFORCE`, `SP_AUDIT_ORG_SALT_FILE` | SynthPulse model gateway installation contract |
| `HERMES_WEBUI_AGENT_DIR`, `HERMES_WEBUI_STATE_DIR` | Used by the WebUI to find the engine and its state |

## 16.4 The CLI

`hermes` is built in `hermes_cli/main.py` (parser tree) with one builder per command in
`hermes_cli/subcommands/*.py`. `-p/--profile` is handled before parsing; `hermes pm ...` is intercepted
before argparse and dispatched to `pm.cli.main`.

| Group | Commands |
|---|---|
| Chat and models | `chat` (default), `model`, `moa`, `fallback`, `codex-runtime`, `prompt-size` |
| Gateway and services | `gateway` (run, install, restart, status, ...), `serve`, `dashboard`, `desktop`, `acp`, `peer`, `webhook`, `send` |
| Profiles and config | `profile`, `config`, `setup`, `secrets`, `auth`, `login`, `logout`, `skin` |
| Work | `cron`, `kanban`, `project`, `worktree`, `sessions`, `checkpoints`, `memory`, `skills`, `bundles`, `curator`, `tools`, `mcp`, `connectors`, `plugins`, `hooks` |
| Security and governance | `approvals`, `security`, `governance` (SynthPulse), `vault`, `egress`, `pairing` |
| Operations | `update`, `doctor`, `verify`, `status`, `logs`, `debug`, `dump`, `backup`, `import`, `migrate`, `insights`, `usage`, `monitoring`, `uninstall`, `pm` |

Inside a chat, slash commands (`/model`, `/compress`, `/steer`, `/stop`, `/yolo`, `/skills`, `/cron`,
skill commands, ...) are registered through the slash registry described in `hermes_cli/AGENTS.md`. Commands
that would change system-prompt state defer to the next session unless `--now` is given (root `AGENTS.md`).

```mermaid
flowchart LR
    argv["hermes -p NAME command args"] --> pre["_apply_profile_override: set HERMES_HOME"]
    pre --> pm{"command is pm?"}
    pm -->|yes| pmc["pm.cli.main"]
    pm -->|no| parse["argparse tree from hermes_cli/subcommands"]
    parse --> run["command handler"]
    run --> chat{"chat?"}
    chat -->|yes| cli["HermesCLI REPL (cli.py) builds AIAgent"]
    chat -->|no| other["gateway, cron, profile, config, ..."]
```
