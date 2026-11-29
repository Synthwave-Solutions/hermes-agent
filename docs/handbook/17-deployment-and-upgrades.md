# 17. Deployment, services, upgrades and the upstream fork

## 17.1 What runs in production

`SYNTHPULSE.md` describes the product split: this repository is the **engine**; the SynthPulse WebUI, the
deploy template (systemd units, backup, health checks, self-healing for an on-premises device) and a branded
desktop app are separate repositories.

```mermaid
flowchart TB
    subgraph host["installation host"]
        subgraph webuiProc["WebUI process"]
            web["WebUI server"]
            eng1["engine imported in process (AIAgent turns)"]
        end
        subgraph gw["gateway process (hermes gateway run)"]
            adapters["platform adapters and API server"]
            ticker["cron ticker for every served profile"]
            kanban["kanban dispatcher (in gateway by default)"]
            eng2["engine agents for gateway turns and cron"]
        end
        homes["HERMES_HOME root: profiles, state.db files, config, scripts"]
        router["model gateway (router)"]
        mcps["MCP servers (stdio children or remote)"]
    end
    web --> eng1
    eng1 --> homes
    eng2 --> homes
    eng1 --> router
    eng2 --> router
    eng1 --> mcps
    eng2 --> mcps
```

### Services

- **Gateway.** `hermes gateway run` runs it in the foreground; service management
  (`hermes gateway setup | start | stop | restart | status | uninstall`, implementation in
  `hermes_cli/gateway.py`) uses generated user-level systemd units named `hermes-gateway` for the default home
  and `hermes-gateway-<profile>` for a standalone profile. Unit files are generated, not committed. With multiplexing one gateway serves every profile ([chapter 13](13-gateways-and-platforms.md)).
- **Dashboard and `serve`.** `hermes dashboard` and `hermes serve` run the same headless backend; `serve` never
  opens a browser (`hermes_cli/subcommands/dashboard.py`).
- **Kanban dispatcher.** Runs inside the gateway by default (`kanban.dispatch_in_gateway: true`); the standalone
  unit `plugins/kanban/systemd/hermes-kanban-dispatcher.service` is marked deprecated.
- **Docker.** `Dockerfile` (multi-stage, s6 `/init` as PID 1, `HERMES_HOME` volume at `/opt/data`), `docker/`
  (entrypoints, `s6-rc.d` services, init scripts), `docker-compose.yml` (gateway plus dashboard).

### `deploy/` in this repository

| Path | Purpose |
|---|---|
| `deploy/BOTS-SCOUT.md` | How the Scout and autonomy policy packages are installed alongside a WebUI release |
| `deploy/synthwave-scout/` | Read-only signal collector, dedup ledger and Scout prompt; `install.sh` copies into each profile's `scripts/scout/` |
| `deploy/synthwave-policy/` | Pre-tool-call autonomy plugin and diagnostic CLIs; shared policy that a profile can only tighten; starts in `observe` |
| `deploy/opencode/` | `deploy.sh` (dry run by default, `--apply`, `--restart`, `--rollback`), wrapper, `opencode-web.service`, patch |
| `deploy/performance/` | Performance patches with a README |

Installers copy files only; they do not enable plugins or jobs.

## 17.2 Deploying the engine and WebUI as a pair

From `SYNTHPULSE.md`:

- The WebUI pins the engine revision in CI; the two are deployed together.
- Back up persistent state and **drain active work** before switching the runtime.
- Restart **both** long-lived processes (gateway and WebUI). The WebUI refuses to mix modules from two engine
  revisions in one process (`AgentRuntimeChangedError` on the WebUI side).
- Validation covers the fork regression suite, the API server, the dashboard build and WebUI flows; the
  integration PRs record exact results. A branch existing does not mean it is deployed.

```mermaid
sequenceDiagram
    participant Op as operator
    participant GW as gateway
    participant WU as WebUI
    participant FS as engine checkout
    participant ST as HERMES_HOME state

    Op->>ST: backup (hermes backup or snapshot)
    Op->>GW: drain active turns (drain-first restart path)
    Op->>FS: move checkout to the reviewed commit
    Op->>GW: restart gateway
    Op->>WU: restart WebUI
    GW->>GW: stale-code checks pass, new owner epoch, resume pending sessions
    Op->>WU: smoke test a streamed turn, cron run, approvals
```

## 17.3 `hermes update`

`hermes_cli/update_cmd.py` (split into `update_cmd_*.py`; flags in `hermes_cli/subcommands/update.py`):
`--check`, `--plan`, `--backup` / `--no-backup`, `--yes`, `--keep-stash`, `--branch`, `--switch-branch`,
`--channel` / `--set-channel` (stable or canary), `--no-gateway-restart`.

Phases (`website/docs/developer-guide/source-update-completion.md`):

1. The command process owns the update lock, inventory, all-profile snapshots, gateway pause, Git selection,
   stash and restore, and syntax and HEAD guards.
2. Once the final tree is selected it sends one versioned JSON request to `update_completion.py` **from the
   new tree**, which prepares dependencies through PM, runs maintenance and restarts the fleet.

Rollback limits: there is a pre-move startup syntax check and a syntax rollback of HEAD and index
(`hermes_cli/update_cmd_commit.py`), but "no automatic code rollback after maintenance has begun" (SQLite
snapshots are file-loss recovery, not rollback). A gateway proven stale after an update is restarted through
the drain-first path; cron's stale-code yield covers the window in between ([chapter 14](14-cron.md)).

For SynthPulse installations the reviewed pairing process in 17.2 is the normal route; `hermes update` is the
upstream mechanism and must be used with the fork's branch, never by pulling plain upstream.

Stable upstream releases: `website/docs/developer-guide/stable-releases.md`.

## 17.4 Keeping the fork in sync with upstream

Rules from `SYNTHPULSE.md`:

- This is a **maintained product fork** with source changes (governance, identity and profile isolation,
  model router routing, background work, scheduled tasks, WebUI integration). Do not replace it with an
  unmodified upstream checkout.
- Upstream integrations are done on an `integrate/hermes-vX.Y.Z` branch that **replays** the SynthPulse
  feature tree onto the upstream release. A history-only merge retains the original fork commits, so shared
  `main` history is never rewritten or force-pushed.
- Each engine integration branch has a paired WebUI compatibility branch whose CI pins the engine revision.
- Branding stays at the product and UI layer: package names, `HERMES_*` variables and wire protocols remain
  Hermes so the fork stays upstream-compatible.

Practical aids:

- Fork-specific code is often marked with `SYNTHWAVE fork` comments (19 Python files at this commit) and
  "SynthPulse WebUI compatibility" comments. Search for both before resolving a merge conflict in a file.
- `hermes update` detects a fork, offers to add an `upstream` remote and can fast-forward when strictly behind
  upstream (`hermes_cli/update_cmd_git.py`, `_is_fork`, `_add_upstream_remote`).
- The fork-specific notes in `docs/` record why each deviation exists; read the relevant note before dropping
  a change (for example `docs/responses-terminal-stream-boundary.md` is marked superseded by an upstream fix).

```mermaid
flowchart LR
    up["upstream release tag"] --> int["integrate/hermes-vX.Y.Z: replay fork feature tree"]
    fork["fork main"] --> int
    int --> tests["fork regression suite, API server, dashboard build"]
    tests --> pair["paired WebUI compat branch pins engine revision"]
    pair --> smoke["isolated smoke: WebUI loads engine, streamed turn against a stub"]
    smoke --> merge["history-only merge into fork main (no force-push)"]
    merge --> deploy["deploy pair: backup, drain, restart both"]
```

## 17.5 Operational hygiene

- Logs: `<HERMES_HOME>/logs/agent.log` (INFO and up), `errors.log` (WARNING and up), `gateway.log`
  (`hermes_logging.py`); `hermes logs` shows them.
- Health: `hermes doctor`, `hermes status`, `hermes cron status`, `hermes cron doctor`, the API server's
  `/health/detailed`.
- Backups: `hermes backup` (full, including runtime ledgers) and `hermes sessions recover` (session rows only)
  ([chapter 8](08-sessions-and-state-db.md)).
