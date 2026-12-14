# Dashboard Governance MVP

Dashboard governance adds explicit RBAC around the Hermes WebUI/API surface. It is fail-closed on unknown API routes and can run in `report_only` before enforcement.

## Quick start

```bash
hermes governance init
hermes governance validate
hermes governance preview --email admin@example.com
```

The default policy path is `~/.hermes/dashboard-governance.yaml`. Override with `dashboard.governance.policy_file` in `config.yaml` or pass `--policy` to the CLI commands.

## Modes

- `off`: legacy behavior.
- `report_only`: requests are allowed, but would-deny events are written to `~/.hermes/dashboard-governance-audit.jsonl`.
- `enforce`: denied requests return `401` or `403` and are audited.

Recommended migration:

1. Run `hermes governance init`.
2. Replace `admin@example.com` with your real dashboard admin email.
3. Keep `mode: report_only` for at least one working session.
4. Open `/governance` in the dashboard and review audit/usage.
5. Tighten roles, profiles, routes, tools, skills, MCP servers/tools, models, files, CLI commands and usage caps.
6. Switch to `mode: enforce` only after `hermes governance validate` succeeds and report-only audit has no unexpected would-deny events.

## Policy shape

Top level:

```yaml
version: 1
mode: report_only
default_effect: deny
bootstrap_admins:
  - admin@example.com
roles: {}
groups: {}
users: {}
```

Role/user grants are additive. `*` is allowed but should be reserved for administrators.

Common grant sections:

```yaml
grants:
  permissions: [sessions:read, files:read, governance:read]
  profiles: [default]
  routes: [/api/sessions*, /api/files*, /api/governance/effective-access]
  tools:
    toolsets: [web]
    builtins: [read_file]
  skills:
    view: [hermes-agent]
    load: [hermes-agent]
    manage: []
  mcp:
    servers: [github]
    tools:
      github: [list_issues, get_issue]
  models:
    providers: [openai]
    models: [gpt-5.5]
  files:
    read_roots: [/home/user/work]
    write_roots: [/home/user/work]
    denied_globs: ["**/.env", "**/*secret*"]
  cli:
    commands: [git, python, npm]
    approval_commands: [git]
    workdir_roots: [/home/user/work]
  usage_caps:
    daily_tool_calls: 500
    monthly_tool_calls: 10000
    daily_file_writes: 100
    daily_mcp_calls: 200
    daily_background_processes: 20
```

## Security notes

- Unknown `/api/*` routes are denied in governance-enabled modes until classified in the backend route catalog.
- Backend authorization is authoritative; frontend filtering is UX only.
- Report-only audit redacts secret-like fields and stores subject hashes, not raw emails.
- MCP tools require both server and tool grants. Granting `mcp-<server>` as a toolset alone does not allow calls. Tool lists accept local names (such as `list_issues`) or the complete registered name (`mcp__github__list_issues`). Local-name denies also block native registered names, including when a server name is sanitized for registration.
- `skill_view` and `skill_manage` require name-specific skill grants.
- File roots are checked after path normalization; denied globs apply before root allowlists.
- File roots, `allow_globs`, `denied_globs`, `cli.workdir_roots` and `workspaces` may contain `{user}` (the subject's lowercased e-mail) or `{user_local}`. The resolver fills them in per request or turn, and an unknown subject fails closed. See [governance-user-roots.md](governance-user-roots.md).
- Terminal command permissions check each parsed executable (`argv0` or its basename), including command chains, newlines and nested `$(...)` substitutions. Backticks and process substitutions remain blocked.
- `cli.approval_commands` requires one-shot **manual** approval for matching terminal invocations, even when the person's general approval mode is automatic or omitted. Matching uses the same executable parser as command permissions and accepts wildcard selectors. Hard denies and missing permissions are checked first; human approval cannot override them. The authoritative policy is read again after the decision, and a changed policy cancels that invocation. Nonmatching commands keep their existing per-user approval behavior.
- Compound shell syntax (conditions, loops, functions and command grouping) exceeds this parser's command-by-command verification. It is denied when a command deny or finite command allowlist applies. With an otherwise unrestricted command envelope and configured approval selectors, it requires manual review. Comments, quoted heredoc examples and line breaks cannot hide subsequent commands; actual heredoc payloads retain their expansion rules.
- Command selectors govern parsed executable names, not arbitrary code inside a permitted interpreter or a separate executable. They are not an operating-system sandbox. Grant powerful interpreters only within the intended host privilege envelope; use a broad `approval_commands: ['*']` floor when every terminal invocation needs a human. Async continuations retain their original hard permission ceilings while using the current policy's approval rules.

## Dashboard UX

- Sidebar entries are hidden when the current subject lacks the matching read/admin permission.
- Direct navigation to a hidden built-in route shows an Access Denied page.
- The global profile switcher only shows profiles in the effective profile grant set.
- `/governance` shows effective access, policy JSON, recent audit events and usage state for admins.

## Troubleshooting

- `403 Forbidden`: run `hermes governance preview --email <you>` and confirm the required permission, route and profile are granted.
- New endpoint denied as `unknown_route`: add it to `hermes_cli/dashboard_governance/route_catalog.py` with the narrowest permission.
- Policy parse errors: run `hermes governance validate --policy /path/to/file`.
- Lockout during rollout: edit the policy file locally and set `mode: report_only` or `off`, then restart the dashboard/gateway process.
