# 12. MCP client integration

The engine is a Model Context Protocol **client**: it connects to configured MCP servers, discovers their
tools and registers them in the tool registry next to the built-in tools. (Running Hermes itself as an MCP
server moved out of core into the `mcp-serve` plugin, see 12.6.)

## 12.1 Files

| File | Role |
|---|---|
| `tools/mcp_tool.py` | Facade: background event loop, `MCPServerTask`, stdio preflight, lazy re-exports for moved entry points (marked "SynthPulse WebUI compatibility") |
| `tools/mcp_tool_config.py` | `_load_mcp_config` (reads `mcp_servers`, interpolates `${VAR}`), suspicious-server filter, safe child environment |
| `tools/mcp_tool_transport.py` | stdio, SSE and Streamable HTTP transports, content-type probe |
| `tools/mcp_tool_discovery.py` | `discover_mcp_tools`, `register_mcp_servers`, registry reuse, parallel-call flags |
| `tools/mcp_tool_registration.py` | Registering tools, include and exclude filters, schema cache, per-profile trust |
| `tools/mcp_tool_schema.py` | Tool naming (`mcp_prefixed_tool_name`) |
| `tools/mcp_tool_handlers.py` | Call handler, trust gate (`_trust_gate_check`) |
| `tools/mcp_tool_costs.py` | `tool_costs` spend limits |
| `tools/mcp_tool_scope.py` | Profile-scoped server keys |
| `hermes_cli/mcp_config.py`, `mcp_catalog.py`, `mcp_picker.py`, `mcp_security.py`, `mcp_startup.py` | `hermes mcp ...` commands |
| `optional-mcps/` | Catalog of ready-made server definitions |

## 12.2 Configuration

Servers are configured under `mcp_servers` in the profile's `config.yaml` (there is no default entry). A
server with a `command` runs over **stdio**; a server with a `url` is remote and uses **Streamable HTTP**,
or **SSE** when `transport: sse` is set. Per-server options include `tools.include` / `tools.exclude`,
`trust` (`full` or `untrusted`), `supports_parallel_tool_calls`, `connect_timeout`, headers and
environment. Plugins can contribute portable server definitions.

## 12.3 Discovery and registration

```mermaid
sequenceDiagram
    participant A as agent start or turn boundary
    participant D as mcp_tool_discovery
    participant L as MCP event loop thread
    participant S as MCP server
    participant R as tools/registry.py

    A->>D: discover_mcp_tools()
    D->>D: _reuse_live_registry: all servers live with same config?
    alt reuse possible
        D-->>A: registry unchanged, no reconnect
    else
        D->>D: cross-process discovery lock
        D->>L: connect new servers (stdio spawn after malware preflight, or HTTP)
        L->>S: initialize, list_tools (paginated)
        S-->>L: tool list
        L-->>D: schemas
        D->>R: register mcp__server__tool in toolset mcp-server
        D->>D: write schema cache, apply parallel flags
        D-->>A: tools available
    end
```

- One background event loop in a daemon thread runs every server as a long-lived `MCPServerTask`.
- Tool names are `mcp__<server>__<tool>` (`MCP_TOOL_NAME_PREFIX = "mcp__"`), sanitized and capped at 64
  characters (longer names get a short hash suffix). The toolset is `mcp-<server>`.
- The schema cache fingerprint includes resolved headers, environment and auth as a digest; when every
  server matches and is live, discovery reuses the registry without taking the lock
  (`docs/mcp-discovery-reuse.md`).
- The agent refreshes MCP tools between turns (`agent/turn_context.py::_refresh_mcp_tools_between_turns`).
  Adding tools mid-conversation changes the tool list, so the engine prefers to do this at boundaries
  ([chapter 3](03-prompt-construction.md)).
- Servers that fail to connect get a backoff cooldown.

## 12.4 Calling an MCP tool

- Default tool timeout 300 s (`_DEFAULT_TOOL_TIMEOUT`), connect timeout 60 s (per-server `connect_timeout`).
- The Streamable HTTP content-type probe shares one 5 s budget across HEAD, GET and POST fallbacks and closes
  as soon as headers arrive (`docs/mcp-preflight-budget.md`, `docs/mcp-preflight-header-latency.md`).
- **Parallel calls are opt-in per server.** Only servers with `supports_parallel_tool_calls: true` join
  parallel tool runs; an explicit `false` is a barrier (`is_mcp_tool_parallel_safe`,
  `is_mcp_tool_parallel_blocked`, admission in `agent/tool_dispatch_helpers.py`).
- **Trust is per profile.** `trust: untrusted` (also the result of an unrecognized value) makes the trust gate
  ask for approval before any tool that is not marked read-only (`readOnlyHint`), and enforces `tool_costs`
  limits. Trust and cost policy belong to the profile using the server, not the one that opened the
  connection (`_record_scope_trust`). If the approval system errors, the call is blocked.
- Governance can allow or deny MCP servers and individual MCP tools per actor ([chapter 15](15-governance.md)).

```mermaid
flowchart TD
    mcpcall["model calls mcp__server__tool"] --> gov{"governance allows server and tool?"}
    gov -->|no| deny["denial JSON"]
    gov --> trust{"server trust for this profile"}
    trust -->|full| exec["call tool on the MCP loop (timeout 300 s)"]
    trust -->|untrusted| ro{"tool annotated read-only?"}
    ro -->|yes| cost
    ro -->|no| ask["approval request"]
    ask -->|approved| cost{"within tool_costs limits?"}
    ask -->|denied or error| deny
    cost -->|yes| exec
    cost -->|no| deny
    exec --> res["result converted to tool message"]
```

## 12.5 Other MCP-adjacent pieces

- `agent/transports/hermes_tools_mcp_server.py`: a stdio MCP server that exposes a selected set of Hermes
  tools to the Codex app-server runtime (`api_mode == "codex_app_server"`).
- `gateway/platforms/webhook_mcp_events.py`: MCP-related webhook events in the gateway.

## 12.6 Hermes as an MCP server

`hermes mcp serve` is no longer in core. It moved to the official plugin `mcp-serve`, run as
`hermes mcp-serve` (`plugin-catalog/mcp-serve.yaml`, migration notes in
`hermes_cli/left_core_migration.py`). It exposes conversations, events, sending messages and approvals over
stdio, and with `--tools` a limited tool set (never terminal, file or kanban tools).
