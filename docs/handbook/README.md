# Hermes engine handbook (SynthPulse backend)

This handbook is the structured entry point for engineers who work on the **engine** behind SynthPulse: a
maintained fork of the open-source Hermes Agent, extended with governance, identity and profile isolation,
model gateway routing, background work, scheduled tasks and WebUI integration (`SYNTHPULSE.md`).

It explains how the pieces fit together and links to the authoritative sources instead of duplicating them:

- the root `AGENTS.md` and the area guides (`agent/AGENTS.md`, `gateway/AGENTS.md`, `cron/AGENTS.md`,
  `tools/AGENTS.md`, `hermes_cli/AGENTS.md`, `plugins/AGENTS.md`, `skills/AGENTS.md`, `tests/AGENTS.md`, ...);
- the upstream long-form internals in `website/docs/developer-guide/`;
- the fork notes in `docs/` (performance, router, governance and Responses API notes) and the governance plan in
  `docs/plans/dashboard-governance/`.

Every statement here was checked against the code at the commit this handbook was written for. Where the code
and an older document disagree, the chapter says so. Where something was not traced, the chapter says that too.

## System context

```mermaid
flowchart LR
    user["People and bots"]
    subgraph clients["Clients"]
        webui["SynthPulse WebUI (separate repo)"]
        chat["Messaging platforms"]
        cliu["CLI, TUI, desktop, editors (ACP)"]
        apic["API clients (OpenAI-compatible)"]
    end
    subgraph engine["Hermes engine (this repo)"]
        agent["AIAgent turn loop"]
        gw["Gateway: adapters, API server, session authority"]
        cron["Cron scheduler"]
        tools["Tools, approvals, governance checks"]
        mcpc["MCP client"]
    end
    subgraph storage["Per-profile storage (HERMES_HOME)"]
        db["state.db (sessions, messages, ledgers)"]
        files["config.yaml, .env, memories, skills, cron/jobs.json, scripts"]
    end
    router["Model gateway (router)"]
    providers["Model providers"]
    mcps["MCP servers"]

    user --> webui
    user --> chat
    user --> cliu
    apic --> gw
    webui -->|"imports engine in process"| agent
    chat --> gw
    cliu --> gw
    cliu --> agent
    gw --> agent
    cron --> agent
    agent --> tools
    tools --> mcpc
    mcpc --> mcps
    agent --> router
    router --> providers
    agent --> db
    gw --> db
    cron --> files
    agent --> files
```

## Reading order

New to the codebase: read chapters 1 to 4 in order, then 8 and 14. Pick the rest when you touch that area.

| # | Chapter | What you learn |
|---|---|---|
| 1 | [Repository map](01-repository-map.md) | Where things live, layout rules, how to find fork-specific code |
| 2 | [The agent turn loop](02-agent-turn-loop.md) | One message end to end: prompt restore, model call, streaming, parallel tools, finalization |
| 3 | [Prompt construction](03-prompt-construction.md) | System prompt tiers, context files, skills index, memory blocks, cache rules |
| 4 | [Providers and routing](04-providers-and-routing.md) | Runtime resolution, model gateway, error classification, retries, fallback, auto-recovery |
| 5 | [Tools and approvals](05-tools-and-approvals.md) | Registry, toolsets, dispatch, dangerous-command approval |
| 6 | [Subagents and delegation](06-subagents-and-delegation.md) | `delegate_task`, roles, background delegations, WebUI fan-out queueing |
| 7 | [Compression and recovery](07-compression-and-recovery.md) | Compression layers and algorithm, in-place compaction, recovery mechanisms |
| 8 | [Sessions and the state database](08-sessions-and-state-db.md) | Schema (ER diagram), admissions and epochs, WAL, registry |
| 9 | [Profiles and HERMES_HOME](09-profiles-and-hermes-home.md) | Home resolution, on-disk layout, profile scope, scoped profiles |
| 10 | [Skills](10-skills.md) | Skill layout, index, tools, slash commands, curator, hub |
| 11 | [Memory](11-memory.md) | Built-in memory, provider plugins, when memory work happens |
| 12 | [MCP client](12-mcp.md) | Configuration, discovery, naming, trust, parallel opt-in |
| 13 | [Gateways and platforms](13-gateways-and-platforms.md) | Gateway phases, multiplexing, adapters, API server, WebUI boundary |
| 14 | [Cron scheduler](14-cron.md) | Jobs, schedules, prompt and script jobs, scripts rule, tick, delivery, lifecycle guard |
| 15 | [Governance](15-governance.md) | Policy, actor binding, enforcement points, approval parking |
| 16 | [Configuration and CLI](16-configuration-and-cli.md) | `config.yaml` sections, env vars, command groups |
| 17 | [Deployment and upgrades](17-deployment-and-upgrades.md) | Services, pairing with the WebUI, `hermes update`, upstream sync |
| 18 | [Testing](18-testing.md) | Test runner, rules, ratchets, running locally |
| 19 | [Troubleshooting](19-troubleshooting.md) | Symptom, cause, where to look |
| 20 | [Glossary](20-glossary.md) | Terms used across the engine |

## The two invariants

Two rules from the root `AGENTS.md` shape almost every design decision. Keep them in mind in every chapter:

1. **Per-conversation prompt caching is sacred.** Never mutate past context, swap toolsets, reload memories or
   rebuild the system prompt mid-conversation. Compression is the one exception.
2. **The core is a narrow waist; capability lives at the edges.** Every tool schema is sent on every call, so
   new capability arrives as a skill, a CLI command, a service-gated tool or a plugin before it becomes a core
   tool.

## Fork notes in `docs/` by topic

| Topic | Notes |
|---|---|
| Model router and provider metadata | `docs/explicit-router-metadata.md`, `docs/router-context-catalog.md`, `docs/router-cached-context-recheck.md`, `docs/router-provider-wait-timeouts.md`, `docs/endpoint-metadata-cache.md`, `docs/lmstudio-metadata-probe.md`, `docs/local-protocol-probe-latency.md`, `docs/background-review-provider-identity.md` |
| Latency diagnostics | `docs/startup-latency.md`, `docs/constructor-timings.md`, `docs/stream-attempt-timing.md`, `docs/turn-finalization-timing.md`, `docs/background-review-trace.md` |
| Responses API | `docs/responses-terminal-stream-boundary.md` (superseded upstream), `docs/responses-terminal-failure-fidelity.md` |
| MCP | `docs/mcp-discovery-reuse.md`, `docs/mcp-preflight-budget.md`, `docs/mcp-preflight-header-latency.md` |
| Governance | `docs/dashboard-governance.md`, `docs/governance-schema-projection.md`, `docs/governance-approval-parking.md`, `docs/project-file-runtime-scope.md`, `docs/operations/governance-policy-parsing-performance.md`, `docs/plans/dashboard-governance/` |

## Conventions in this handbook

- File references are repository-relative (`agent/conversation_loop.py`), with `::function` where useful.
- Defaults quoted are those in `hermes_cli/config_defaults.py` and `hermes_cli/config_defaults_synthpulse.py`
  at the documented commit; check the file when in doubt, because defaults move.
- Diagrams are Mermaid and render on GitHub.
