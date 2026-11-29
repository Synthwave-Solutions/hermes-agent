# 15. Governance hooks the engine exposes

SynthPulse is multi-user: several people and bots share one installation, and an administrator decides who
may use which profiles, tools, skills, MCP servers, models, folders and commands. The WebUI owns login and
the admin screens; the **engine** owns enforcement at the points where work actually happens. This chapter
lists those points.

Existing docs: `docs/dashboard-governance.md` (policy file, modes, quick start),
`docs/governance-schema-projection.md`, `docs/governance-approval-parking.md`,
`docs/project-file-runtime-scope.md`, `docs/operations/governance-policy-parsing-performance.md`, and the
design folder `docs/plans/dashboard-governance/` (research, architecture, policy schema, admin UI spec,
implementation and rollout plans, route enforcement map).

## 15.1 Layers at a glance

```mermaid
flowchart TB
    subgraph policy["Policy (data)"]
        pf["dashboard-governance.yaml: roles, groups, users, grants, mode"]
        au["dashboard-governance-audit.jsonl"]
    end
    subgraph binding["Who is acting (bound per run)"]
        webui["WebUI binds DashboardGovernanceContext per turn"]
        api["API server: X-Synthpulse-Actor header to _bind_caller_governance"]
        cronb["cron: owner policy loaded from the owning profile"]
        env["child processes: HERMES_DASHBOARD_GOVERNANCE_CONTEXT env payload"]
    end
    subgraph enforce["Enforcement points in the engine"]
        e1["model policy when a client is built"]
        e2["tool schema projection (what the model sees)"]
        e3["dispatch: tool, argument and usage decisions"]
        e4["file tools, terminal environment, OpenCode tool"]
        e5["approval gate and profile scope guard"]
        e6["cron job creation and runs"]
    end
    policy --> binding --> enforce
    e3 -->|denied| park["access request filed, optional approval wait, fresh revalidation"]
    enforce --> au
```

## 15.2 The policy

`hermes_cli/dashboard_governance/` holds the implementation: `loader.py` (parse the policy), `models.py`
(`GovernanceSubject`, `EffectiveAccess`, `GrantSet`), `resolver.py` (`resolve_effective_access`),
`tool_policy.py`, `model_policy.py`, `route_catalog.py` and `enforcement.py` (route checks for the dashboard
and API), `grant_requests.py` and `action_approval.py` (access requests), `usage.py` (usage caps),
`audit.py`, `cli.py` (`hermes governance init | validate | preview`).

From `docs/dashboard-governance.md`:

- Default policy path `~/.hermes/dashboard-governance.yaml`, overridable with
  `dashboard.governance.policy_file` or `--policy`.
- Modes: `off` (legacy behaviour), `report_only` (allow, but write would-deny events to the audit file),
  `enforce` (deny with 401 or 403 and audit).
- `default_effect: deny`; grants are additive per role, group and user; `bootstrap_admins` exist for first
  setup.
- Grant sections cover permissions, profiles, routes, tools (toolsets and builtins), skills (view, load,
  manage), MCP servers and tools, models, files, CLI commands and usage caps.

The API server reads the machine policy from the account's home directory, independent of `HERMES_HOME`
(`gateway/platforms/api_server_governance.py::_beleidspad`).

## 15.3 Binding the actor

The runtime principal is a frozen `DashboardGovernanceContext`
(`hermes_cli/dashboard_governance/context.py`): subject, effective access, active profile, session and
request ids, a SHA-256 and a redacted copy of the user message, optional bot access ceiling, project and
workspace access callbacks, an optional `approval_waiter` and `approval_policy_path`, and retained
continuation envelopes (extra ceilings, never substitutes for current access).

- In process it is a context variable: `bind_governance_context`, `reset_governance_context`,
  `governance_context(ctx)` context manager; readers call `current_governance_context()`.
- For child processes it is serialized into the environment variable
  `HERMES_DASHBOARD_GOVERNANCE_CONTEXT` (`serialize_context_for_env`, `context_from_env_payload`). In-memory
  capabilities (callbacks, the approval waiter) are never serialized (`docs/project-file-runtime-scope.md`,
  `docs/governance-approval-parking.md`).
- The **WebUI** binds a context for each run it starts in process.
- The **API server** binds one per request in its profile-prefix middleware:
  `_bind_caller_governance(request)` reads `X-Synthpulse-Actor` (fallback: a caller-prefixed
  `X-Hermes-Session-Key`), resolves effective access and binds the context. The setting
  `api_server.disable_caller_governance` (legacy env `HERMES_DISABLE_CALLER_GOVERNANCE`, resolved through
  `hermes_cli/synthpulse_settings.py`) turns this off.
- **Cron** loads the owner's policy from the owning profile's store; per-fire trigger metadata is
  operational metadata, not a principal (`SYNTHPULSE.md`, `cron/run_context.py`, `cron/jobs.py`).

## 15.4 Enforcement points

| Point | Code | What it checks |
|---|---|---|
| Model choice | `agent/agent_init_governance.py::_enforce_dashboard_governance_model_policy` (called from `agent/chat_completion_helpers.py`) | Provider and model allowed for the actor; in enforce mode an error fails closed with `PermissionError`. Also `tools.connectors.identity.require_chat_provider`. |
| Tool schemas | `model_tools.py` with `tool_policy.project_tool_names_for_context` | Which tools the model sees. One projection per constructor; the live scope is checked before and after; revoked scope is not cached (`docs/governance-schema-projection.md`). |
| Tool dispatch | `model_tools.py::handle_function_call`, `_governance_tool_decision` | Tool allowed at call time (fresh check, not a cache). |
| Tool arguments | `_governance_argument_decision`, `tool_policy.tool_arguments_allowed_for_context` | Paths inside allowed roots, denied globs, CLI commands (shell parsing in `tool_policy.py`), identity-bound commands. |
| Usage caps | `_governance_usage_decision`, `hermes_cli/dashboard_governance/usage.py` | Usage limits per actor. |
| File tools | `tools/file_tools.py` | Argument check on the resolved path; project workspace roots (`docs/project-file-runtime-scope.md`). |
| Terminal environment | `tools/environments/local.py` | Governance envelopes applied to spawned shells. |
| OpenCode tool | `tools/opencode_tool.py` | Tool and argument decisions for the coding agent bridge. |
| Approval gate | `tools/approval.py` | Governance context consulted inside the approval flow; the profile scope guard runs before everything else ([chapter 5](05-tools-and-approvals.md)). |
| Cron | `cron/jobs.py`, `cron/scheduler.py::run_job_governed` | Owner governance on creation and on runs. |
| A2A platform | `plugins/platforms/a2a/synthpulse_governance.py` | Governance for agent-to-agent inbound traffic. |
| Dashboard and API routes | `hermes_cli/web_server_governance.py`, `hermes_cli/web_routers/governance.py`, `enforcement.py` | Route-level RBAC, fail-closed on unknown routes. |

Denied tool calls return a JSON error with a `governance` block (`mode`, `tool`, `reason`, `detail`) and
`required_behavior` guidance, so the model explains the denial instead of retrying.

## 15.5 Access requests and approval parking

When a tool or argument is denied, `_governance_denial_payload` files an access request
(`grant_requests.py`). If the trusted adapter bound an `approval_waiter` and a policy path, the call can
**park** and wait for an administrator (`model_tools.py::_wait_for_governance_grant`):

```mermaid
sequenceDiagram
    participant M as model
    participant H as handle_function_call
    participant G as grant_requests store
    participant W as approval_waiter (WebUI, in memory)
    participant A as administrator
    participant P as policy file

    M->>H: tool call
    H->>H: governance decision: denied
    H->>G: file access request (operation record, no arguments stored)
    alt waiter bound and operation fully bound
        H->>W: waiter(operation), at most 300 s
        W->>A: show request
        A-->>W: approve
        W-->>H: True
        H->>P: reload policy (must be in enforce mode)
        H->>H: resolve fresh access, recheck tool and arguments
        alt still allowed
            H->>H: bind fresh context, continue the same call frame
        else not allowed
            H-->>M: denial JSON
        end
    else no waiter
        H-->>M: denial JSON with access request filed
    end
```

Rules from `docs/governance-approval-parking.md`: operation records hold up to 128 immutable entries keyed
by a digest of actor, session, request, tool-call id, grant and reason, with no tool arguments. Returning
`True` signals approval, **not** permission to execute: policy is reloaded and the tool and arguments are
re-authorized. A restart loses the in-memory waiter; consumers mark such requests as needing input and never
reconstruct an invocation.

## 15.6 Scoped profiles

A **scoped profile** (for example for an external collaborator) is confined to its assigned project folders.
The rules live in an out-of-tree module loaded by `tools/profile_scope_bridge.py`; a profile is marked
scoped by a `.profile-scoped` file. `tools/approval.py::_check_profile_scope_guard` runs before every other
command guard, and file tools, the terminal tool, `hermes_cli/env_loader.py` and the profiles web router
also consult it. For non-scoped profiles it is a no-op ([chapter 9](09-profiles-and-hermes-home.md)).

## 15.7 Generic extension hooks

Beyond governance, the engine exposes observer and middleware hooks that policy plugins build on:

- Plugin hooks such as `pre_tool_call`, `post_tool_call`, `pre_api_request`, `post_api_request`,
  `pre_auxiliary_call`, `post_auxiliary_call`, `subagent_start`, `post_gateway_admission`
  (`website/docs/developer-guide/observer-hooks.md`).
- Request and execution middleware for tools and LLM calls (`hermes_cli/middleware.py`,
  `website/docs/developer-guide/middleware.md`).
- Gateway event hooks in `<profile home>/hooks/<name>/` (`gateway/hooks.py`, events `gateway:startup`,
  `session:start`, `session:end`, `session:reset`, `agent:start`, `agent:step`, `agent:end`, `command:*`).

`deploy/synthwave-policy/` is an example: a pre-tool-call autonomy plugin with a shared policy file that a
profile can only tighten, installed per profile and enabled through `plugins.enabled`
(`deploy/BOTS-SCOUT.md`). It starts in `observe` and requires approval or blocks in `enforce`.

## 15.8 Model gateway as a governance boundary

With `model_gateway.enforce` on, no model call can bypass the installation's gateway, every request carries
a pseudonymous user field and session header, and non-LLM tool backends ask `tool_backend_allowed()` first
([chapter 4](04-providers-and-routing.md#43-synthpulse-one-model-gateway-for-everything)).
