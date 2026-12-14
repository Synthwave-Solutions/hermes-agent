# Per-user roots: `{user}` and `{user_local}`

Several people often share one profile and one role (for example every
partner on the `partner` profile with role `businessconsultant`). A role can
only list paths, so `read_roots: [/workspace/partners]` lets every partner
read and write every colleague's folder. A root may therefore name the person
instead of the folder:

```yaml
roles:
  businessconsultant:
    grants:
      files:
        read_roots:  [/workspace/partners/{user}, /workspace/academy/kennis]
        write_roots: [/workspace/partners/{user}]
        denied_globs: ["/workspace/partners/{user_local}-archive/**"]
      cli:
        workdir_roots: [/workspace/partners/{user}]
      workspaces: [/workspace/partners/{user}]
```

## Contract

This contract is identical in hermes-agent
(`hermes_cli/dashboard_governance/models.py`, `resolver.py`) and hermes-webui
(`api/governance/models.py`, `resolver.py`). Change both together.

| Placeholder | Value |
|---|---|
| `{user}` | the governance subject's e-mail address, trimmed and lowercased (`Ann@Example.com` becomes `ann@example.com`) |
| `{user_local}` | the part before the `@` (`ann`) |

- **When:** `resolve_effective_access` fills placeholders in for the subject of the request or turn. That covers the WebUI, a gateway message (the WhatsApp or e-mail identity), and a cron job (its owner). Expansion happens before any merge, whitelist intersection or per-user deny, so every later check sees concrete paths. Previews and the effective-access API show the expanded values.
- **Where:** placeholders are filled in only in path dimensions:
  - `files.read_roots`
  - `files.write_roots`
  - `files.allow_globs`
  - `files.denied_globs`
  - `cli.workdir_roots`
  - `workspaces`
  
  In every other dimension they are literal text.
- **Sources:** placeholders are filled in for the grants and the `deny` set of roles, groups, the partner role (WebUI) and the user entry.
- **Valid subject:** the address must match `[a-z0-9._%+-]+@[a-z0-9.-]+`. Neither the part before the `@` nor the part after it may consist of dots only. A valid address therefore never contains `/`, glob characters or a `..` segment.
- **Unknown or invalid subject: fail closed.**
  - An allow entry (roots, `allow_globs`, `workspaces`) is dropped. It is replaced by `/dev/null/unresolved-user`, a sentinel that matches nothing, so a dimension left empty never reads as "no restriction".
  - A deny entry (`denied_globs`, and every dimension of a user `deny` set) widens instead: the placeholder becomes `*`.
- **Admins:** bootstrap admins hold wildcards, so placeholders do not change what they can reach.

## Notes

- Legacy users (no `access_mode` or `access_level`, for example partners who get their rights only through a group) are confined to non-empty roots by the engine's file and terminal tools. The WebUI file API (`/api/file`, `/api/list`, uploads, downloads) has historically checked roots only for users with an access mode or level. Set `HERMES_WEBUI_GOVERNANCE_FILE_ROOTS=enforce` on the WebUI to apply the engine's rule there as well. Before you switch it on, check that every partner's chat workspace lies inside their roots.
- The folder itself is not created by governance. Provision `/workspace/partners/<email>` when you onboard someone, or let the first write create it.
- The out-of-tree `profile_scope` (`/workspace/partners/{user}` in `profile-scopes.yaml`) uses the same value: the lowercased login address. Keep both layers aligned so the OS-level scope and governance agree.
- These checks govern the file and terminal tools. They are not an OS sandbox: an allowed interpreter can still reach whatever the host user can. Combine them with `profile_scope` or containerisation where that matters.
