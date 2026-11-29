# 1. Repository map

The filesystem is canonical; counts change constantly. This map tells you where to look first. Each area
with its own `AGENTS.md` loads automatically for AI coding assistants and is the authority for that area
(routing table in the root `AGENTS.md`).

## 1.1 Top level

| Path | What it is | Area guide |
|---|---|---|
| `run_agent.py` | `AIAgent` facade; the loop lives in `agent/` | `agent/AGENTS.md` |
| `agent/` | Turn loop phases, providers and adapters, prompt builder, compression, memory manager, error classifier, fallback, model gateway (SynthPulse) | `agent/AGENTS.md` |
| `model_tools.py` | Tool discovery, schema assembly, `handle_function_call`, governance checks at dispatch | `tools/AGENTS.md` |
| `toolsets.py` | `TOOLSETS` and `_HERMES_CORE_TOOLS` | `tools/AGENTS.md` |
| `tools/` | Tool implementations, registry, approvals, MCP client, delegation, terminal environments | `tools/AGENTS.md` |
| `hermes_state.py`, `hermes_state_*.py` | `SessionDB` facade and siblings for `state.db` | (see [chapter 8](08-sessions-and-state-db.md)) |
| `hermes_constants.py` | `get_hermes_home()`, `display_hermes_home()`, profile-aware paths | root `AGENTS.md` |
| `cli.py`, `hermes_cli/` | Interactive CLI, subcommands, config system, runtime provider resolution, profiles, update, dashboard backend, dashboard governance (SynthPulse) | `hermes_cli/AGENTS.md` |
| `gateway/` | Long-running gateway: adapters lifecycle, inbound, turns, delivery, session authority, multiplexing | `gateway/AGENTS.md` |
| `gateway/platforms/` | Base adapter, API server, webhooks | `gateway/platforms/ADDING_A_PLATFORM.md` |
| `cron/` | Job store, scheduler, delivery queue, lifecycle guard | `cron/AGENTS.md` |
| `plugins/` | Plugin kinds: `platforms/` (messaging adapters), `model-providers/`, `memory/`, `context_engine/`, `delegation/`, `cron_providers/`, `kanban/`, `image_gen/`, `video_gen/`, `browser/`, `observability/`, ... | `plugins/AGENTS.md` |
| `providers/` | Provider profile ABC and registry (`ProviderProfile`, `register_provider`) | `website/docs/developer-guide/model-provider-plugin.md` |
| `skills/`, `optional-skills/` | Bundled skills (active) and shipped-but-inactive skills | `skills/AGENTS.md` |
| `optional-mcps/` | Catalog of MCP server definitions | [chapter 12](12-mcp.md) |
| `plugin-catalog/` | Catalog of installable plugins | `plugin-catalog/README.md` |
| `acp_adapter/` | ACP adapter (named "Agent Communication Protocol" in its package docstring): wraps `AIAgent` in an async JSON-RPC stdio server for editors | `website/docs/developer-guide/acp-internals.md` |
| `tui_gateway/`, `ui-tui/` | Python JSON-RPC backend and Ink terminal UI (also serves the desktop app) | `tui_gateway/AGENTS.md` |
| `web/` | Dashboard SPA | `web/AGENTS.md` |
| `apps/desktop/`, `apps/shared/`, `apps/bootstrap-installer/` | Electron desktop app and shared code | `apps/desktop/AGENTS.md` |
| `pm/` | Dependency and environment manager (`hermes pm`, `pm.build_env`) | `pm/AGENTS.md` |
| `hermes_platform/` | Host facts and executable lookup | `hermes_platform/AGENTS.md` |
| `deploy/` | SynthPulse deployment packages (Scout, autonomy policy, OpenCode, performance patches) | [chapter 17](17-deployment-and-upgrades.md) |
| `docker/`, `Dockerfile`, `docker-compose*.yml`, `nix/`, `flake.nix` | Container and Nix packaging | |
| `scripts/` | `check` (lint gate), `run_tests.sh`, `code_health/`, `ci/`, build and maintenance scripts | `tests/AGENTS.md` |
| `tests/`, `tests-js/` | Pytest suite mirroring the source tree; JS tests | `tests/AGENTS.md` |
| `website/` | Docusaurus docs; `website/docs/developer-guide/` holds long-form internals | |
| `docs/` | SynthPulse fork notes (performance, router, governance, Responses API) and plans | this handbook links them |
| `batch_runner.py`, `mini_swe_runner.py`, `trajectory_compressor.py`, `evals/` | Research and evaluation tooling | `website/docs/developer-guide/trajectory-format.md` |
| `SYNTHPULSE.md`, `branding/` | Fork description and branding | |

## 1.2 How the main packages depend on each other

```mermaid
flowchart TB
    subgraph surfaces["Surfaces"]
        cli["cli.py and hermes_cli"]
        gw["gateway"]
        tui["tui_gateway"]
        acp["acp_adapter"]
        cronp["cron"]
        webui["WebUI (separate repo, in process)"]
    end
    subgraph core["Agent core"]
        ra["run_agent.AIAgent"]
        ag["agent: loop, prompt, providers, compression, memory"]
    end
    subgraph tooling["Tooling"]
        mt["model_tools and toolsets"]
        tl["tools: registry, approvals, MCP, delegation"]
    end
    subgraph state["State and config"]
        hs["hermes_state (state.db)"]
        hc["hermes_constants and hermes_cli.config"]
    end
    subgraph ext["Extensions"]
        pl["plugins"]
        pv["providers"]
        sk["skills"]
    end
    cli --> ra
    gw --> ra
    tui --> ra
    acp --> ra
    cronp --> ra
    webui --> ra
    ra --> ag
    ag --> mt
    mt --> tl
    ag --> hs
    tl --> hs
    ag --> hc
    ag --> pv
    pl --> pv
    pl --> tl
    ag --> sk
    gw --> hs
    cronp --> hs
```

## 1.3 Code layout rules you will see everywhere

From the root `AGENTS.md`:

- **Facade plus siblings.** Every former god file is a facade (public entry points) plus siblings
  `<stem>_<topic>.py`. Find code by topic with `grep -rn "def name" <dir>/<stem>_*.py` rather than reading the
  facade. Siblings import the facade inside functions (never a module-level cycle), so tests must patch where
  production reads.
- **Size ratchets.** New functions at most complexity 20, 300 lines, nesting 6; files at most 2,000 lines;
  behaviour goes into a sibling, never a facade.
- **Never hardcode `~/.hermes`.** Use `get_hermes_home()` for paths and `display_hermes_home()` for text.
- **One process serves many profiles.** Bind the owning profile for work outside a turn.
- **The core is a narrow waist.** New capability arrives as a CLI command plus skill, a service-gated tool or
  a plugin before it becomes a core tool (the "footprint ladder").

## 1.4 Finding SynthPulse-specific code

The fork's additions are spread across the tree. Useful searches:

```bash
grep -rln "SYNTHWAVE fork" --include=*.py .          # marked fork changes
grep -rn "SynthPulse WebUI compatibility" --include=*.py .   # re-exports the WebUI depends on
ls hermes_cli/dashboard_governance/                   # governance engine
less agent/model_gateway.py agent/model_tiering.py    # model gateway and automatic routing
less hermes_cli/synthpulse_settings.py hermes_cli/config_defaults_synthpulse.py
```
