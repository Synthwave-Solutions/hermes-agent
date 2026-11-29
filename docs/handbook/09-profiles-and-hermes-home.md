# 9. Profiles and the HERMES_HOME layout

A **profile** is an isolated Hermes home: its own configuration, secrets, sessions, memory, skills, cron
jobs and logs. SynthPulse uses profiles for people and bots. Profiles are islands on purpose: code must never
read another profile's state by accident.

Area rules: section "Profile scope" in `gateway/AGENTS.md`, profile notes in `hermes_cli/AGENTS.md`, root
rule "Never hardcode `~/.hermes`" in `AGENTS.md`.

## 9.1 Resolving the home

- `hermes_constants.py::get_hermes_home()` checks, in order: a context-local override
  (`set_hermes_home_override`, used by the multiplex gateway and the WebUI), the `HERMES_HOME` environment
  variable, then the default root. Use it for every state path.
- `display_hermes_home()` formats the same path for user-facing text (for example `~/.hermes/profiles/coder`).
- `get_default_hermes_root()` is `~/.hermes` on Linux and macOS (`%LOCALAPPDATA%\hermes` on native Windows);
  in Docker it is `HERMES_HOME` itself (`/opt/data` in the image).
- Named profiles live in `<root>/profiles/<name>/`. The sticky active profile is stored in
  `<root>/active_profile` (`hermes_cli/profiles.py`).

```mermaid
flowchart TD
    q["get_hermes_home()"] --> o{"context override set?"}
    o -->|yes| ov["override path (bound per profile activity)"]
    o -->|no| e{"HERMES_HOME set?"}
    e -->|yes| env["HERMES_HOME"]
    e -->|no| d["default root (~/.hermes)"]
```

### Selecting a profile on the CLI

`hermes_cli/main.py::_apply_profile_override` runs before the rest of Hermes is imported:

1. `-p NAME` / `--profile NAME` resolves the profile, writes its directory to `HERMES_HOME` and strips the
   flag from argv.
2. Without a flag, a `HERMES_HOME` that already points into `profiles/` is trusted.
3. Otherwise `<root>/active_profile` (written by `hermes profile use`) is read, except under supervised
   gateway and desktop backends.

Changing `HOME` is not a safe way to select a profile; subprocess spawners must pass `HERMES_HOME`
explicitly (`session-storage.md`, "Hermes home and profile isolation").

## 9.2 What is inside a profile home

```mermaid
flowchart LR
    home["HERMES_HOME (one profile)"]
    home --> cfg["config.yaml: behaviour"]
    home --> envf[".env: secrets only"]
    home --> auth["auth.json: OAuth and provider auth state"]
    home --> soul["SOUL.md: identity"]
    home --> db["state.db, state.db-wal, state.db-shm: sessions"]
    home --> mem["memories/: MEMORY.md, USER.md"]
    home --> sk["skills/: runtime skill copies, .usage.json, .archive/"]
    home --> cr["cron/: jobs.json, output/, .tick.lock, deliveries.db"]
    home --> sc["scripts/: cron scripts (only place cron runs scripts from)"]
    home --> pl["plugins/: user plugins, model-provider overrides"]
    home --> hk["hooks/: gateway event hooks"]
    home --> lg["logs/: agent.log, errors.log, gateway.log"]
    home --> wu["webui/: WebUI state and attachments (SynthPulse default)"]
    home --> prof["profiles/NAME/: named profiles (default root only)"]
```

From `hermes_cli/profiles.py`:

- Created for every profile: `memories`, `sessions`, `skills`, `skins`, `logs`, `plans`, `workspace`,
  `cron`, `home` (`_PROFILE_DIRS`).
- Copied when cloning: `config.yaml`, `.env`, `SOUL.md`, `memories/MEMORY.md`, `memories/USER.md`, plus
  `auth.json` and `plugins/`.
- Included in a profile export: configuration, identity and memory files, `skills`, `cron`, `scripts`,
  `sessions`, `plugins`, `memories` and a few more. Excluded as runtime state, secrets or caches:
  `state.db` and its WAL files, `response_store.db`, `gateway.pid`, `gateway_state.json`, `processes.json`,
  `auth.json`, `.env`, `active_profile`, caches, logs, checkpoints and sandboxes.
- `profile.yaml` holds per-profile metadata (description, Bot Mode title).
- Reserved profile names: `hermes`, `default`, `test`, `tmp`, `root`, `sudo`, and any `hermes` subcommand
  name.

Cron files (`cron/jobs.py`): `cron/jobs.json`, `cron/output/`, ticker heartbeat files; the delivery queue is
`cron/deliveries.db` (`cron/delivery_queue.py`).

## 9.3 One process, many profiles

The multiplex gateway, `hermes serve` and the WebUI serve several profiles from one process. Everything
that runs outside a turn (boot probes, eviction, tickers, deferred callbacks, thread hops, child spawns)
must bind the owning profile explicitly; `os.environ`, module globals and import-time values hold the
**launch** profile's values (root `AGENTS.md`).

| Need | Use |
|---|---|
| Path of state | `get_hermes_home()` at call time, never a module constant |
| Secret | `agent.secret_scope.get_secret` (fails closed with `UnscopedSecretError` once multiplex is active) |
| New thread from scoped code | `agent.memory_provider.spawn_context_thread` (copies context variables) |
| Child process for a served profile | `tools/environments/local.py::served_profile_child_env(target_home=...)` |
| Bind a profile for a block of work | `gateway/run.py::_profile_runtime_scope(home)` |

## 9.4 Scoped profiles (SynthPulse)

A scoped profile is confined to assigned project folders and hard-denied access to secrets and other
profiles. The rules live in an out-of-tree module that `tools/profile_scope_bridge.py` loads; a profile is
marked scoped by a `.profile-scoped` marker file. `tools/approval.py::_check_profile_scope_guard` enforces it
before every other command guard (so neither a sandbox backend nor YOLO bypasses it), and file tools, the
terminal tool, `hermes_cli/env_loader.py` and the profiles web router also consult it. For non-scoped
profiles it does nothing. `SYNTHPULSE.md` lists the "legacy scoped-profile attestation" as process metadata,
deliberately not editable configuration.

## 9.5 SynthPulse settings per profile

`hermes_cli/synthpulse_settings.py::setting(path)` resolves fork-specific settings from the **current
profile's** `config.yaml`. An explicit value (including `false`, `0` and an empty string) wins; a missing or
null value falls back to the legacy launcher environment variable. Nothing is captured at import.

| Profile setting | Legacy fallback |
|---|---|
| `model.tiering` | `HERMES_MODEL_TIERING` |
| `opencode.binary` | `HERMES_OPENCODE_BIN` |
| `opencode.max_slots` | `HERMES_OPENCODE_MAX_SLOTS` |
| `webui.state_dir` | `HERMES_WEBUI_STATE_DIR` |
| `webui.attachment_dir` | `HERMES_WEBUI_ATTACHMENT_DIR` |
| `api_server.disable_caller_governance` | `HERMES_DISABLE_CALLER_GOVERNANCE` |

## 9.6 Common profile commands

`hermes profile list | use | create | delete | show | alias | export | import` (`hermes_cli/subcommands/profile.py`), and
`hermes -p NAME <command>` to run any command against one profile.
