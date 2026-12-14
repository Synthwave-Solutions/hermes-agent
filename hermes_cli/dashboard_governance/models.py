from __future__ import annotations

import re
from dataclasses import dataclass, field, fields, replace
from fnmatch import fnmatchcase
from typing import Any, Mapping


_ALLOWED_MODES = frozenset({"off", "report_only", "enforce"})

ACCESS_LEVELS = frozenset({"user", "elevated", "admin"})
ACCESS_MODES = frozenset({"whitelist", "blacklist"})
APPROVAL_MODES = frozenset({"manual", "automatic"})


def grant_matches(values, value: str, *, path: bool = False) -> bool:
    """One matcher for retained denies, envelopes and runtime grant checks."""
    return any(pattern == "*" or fnmatchcase(value, pattern)
               or (path and value.startswith(pattern.rstrip("/") + "/"))
               for pattern in values)


# Reserved permission namespaces (plan 3.6, 3.11 and 4.3). Organisation,
# billing, department and support designations, A2A calls and the bot screen
# are control-plane rights: a wildcard grant ("*", or a glob that does not name
# the namespace) never reaches them, so an elevated blacklist account holding
# the operational wildcard does not silently inherit them. Inside a namespace a
# glob still works ("a2a:call:*"), except for "screen:", which is granted only
# by an entry that names the permission exactly. The WebUI keeps the same rule
# (api/governance/models.py); keep both lists identical.
RESERVED_NAMESPACES = ("org:", "billing:", "departments:", "support:", "a2a:", "screen:")
EXACT_ONLY_NAMESPACES = ("screen:",)


def reserved_namespace(value: str) -> str:
    """The reserved namespace ``value`` belongs to, or "" when it is ordinary.

    Case-insensitive and blind to surrounding whitespace, so a differently
    spelled name cannot slip past the rule.
    """
    lowered = str(value or "").strip().lower()
    for namespace in RESERVED_NAMESPACES:
        if lowered.startswith(namespace):
            return namespace
    return ""


def permission_matches(values, value: str) -> bool:
    """Positive permission match that keeps wildcards out of reserved names.

    Ordinary names match like ``grant_matches``. A reserved name matches only
    a pattern that itself starts with the same namespace, and an exact-only
    namespace ("screen:") matches only the identical name. Denies keep using
    ``grant_matches``: a broad deny still denies a reserved name.
    """
    namespace = reserved_namespace(value)
    if not namespace:
        return grant_matches(values, value)
    if namespace in EXACT_ONLY_NAMESPACES:
        return any(str(pattern) == value for pattern in values)
    return any(str(pattern).lower().startswith(namespace) and fnmatchcase(value, str(pattern))
               for pattern in values)


def intersect_grants(grants: GrantSet, ceiling: GrantSet) -> GrantSet:
    def intersect(left, right, path=False, permissions=False):
        if permissions:
            return frozenset(v for v in left if permission_matches(right, v)) | frozenset(
                v for v in right if permission_matches(left, v))
        return frozenset(v for v in left if grant_matches(right, v, path=path)) | frozenset(
            v for v in right if grant_matches(left, v, path=path))
    values = {}
    for f in fields(GrantSet):
        a, b = getattr(grants, f.name), getattr(ceiling, f.name)
        if f.name == "usage_caps":
            values[f.name] = dict(b)
        elif f.name in {"file_denied_globs", "cli_denied_commands", "cli_approval_commands"}:
            values[f.name] = a | b
        elif f.name == "mcp_tools":
            values[f.name] = {
                server: intersect(a.get(server, a.get("*", frozenset())), b.get(server, b.get("*", frozenset())))
                for server in set(a) | set(b) | set(grants.mcp_servers) | set(ceiling.mcp_servers)
                if grant_matches(grants.mcp_servers, server) and grant_matches(ceiling.mcp_servers, server)
            }
        else:
            values[f.name] = intersect(a, b, f.name in {"file_read_roots", "file_write_roots", "cli_workdir_roots"},
                                       permissions=f.name == "permissions")
    return GrantSet(**values)


def _norm_email(value: str | None) -> str:
    return (value or "").strip().lower()


# Per-user roots. A role shared by many people (one profile, one role for
# every partner) cannot list each person's folder, so a root may name the
# person instead: "/workspace/partners/{user}". The resolver fills these in
# for the governance subject of the turn. Contract (identical in hermes-agent
# hermes_cli/dashboard_governance/models.py and hermes-webui
# api/governance/models.py, documented in docs/governance-user-roots.md):
#   {user}        the subject e-mail address, lowercased
#   {user_local}  the part before the "@"
# Unknown or malformed subject: an allow entry (roots, allow_globs,
# workspaces) is dropped and replaced by a sentinel that matches nothing, so
# an emptied dimension never reads as "unrestricted"; a deny entry
# (denied_globs, every dimension of a deny set) widens to "*" instead.
USER_PLACEHOLDERS = ("{user}", "{user_local}")
PLACEHOLDER_ALLOW_DIMENSIONS = ("file_read_roots", "file_write_roots", "file_allow_globs",
                                "cli_workdir_roots", "workspaces")
PLACEHOLDER_DENY_DIMENSIONS = ("file_denied_globs",)
UNRESOLVED_USER_ROOT = "/dev/null/unresolved-user"
_SUBJECT_EMAIL_RE = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+")


def user_placeholder_values(email: str | None) -> dict[str, str]:
    """``{placeholder: value}`` for ``email``, or {} when it cannot name a folder."""
    value = _norm_email(email)
    if not _SUBJECT_EMAIL_RE.fullmatch(value):
        return {}
    local = value.split("@", 1)[0]
    if local.strip(".") == "" or value.split("@", 1)[1].strip(".") == "":
        return {}
    return {"{user}": value, "{user_local}": local}


def _has_placeholder(value: str) -> bool:
    return any(token in value for token in USER_PLACEHOLDERS)


def _expand_entries(values: frozenset[str], subst: Mapping[str, str], *, deny: bool) -> frozenset[str]:
    if not any(_has_placeholder(value) for value in values):
        return values
    out: set[str] = set()
    dropped = False
    for value in values:
        if not _has_placeholder(value):
            out.add(value)
            continue
        if subst:
            for token, replacement in subst.items():
                value = value.replace(token, replacement)
            out.add(value)
        elif deny:
            for token in USER_PLACEHOLDERS:
                value = value.replace(token, "*")
            out.add(value)
        else:
            dropped = True
    if dropped:
        out.add(UNRESOLVED_USER_ROOT)
    return frozenset(out)


def expand_user_placeholders(grants: "GrantSet", email: str | None, *, deny: bool = False) -> "GrantSet":
    """``grants`` with ``{user}``/``{user_local}`` filled in for ``email``.

    ``deny=True`` treats every dimension as a deny (a per-user deny set), so
    an unknown subject widens the entry instead of dropping it.
    """
    subst = user_placeholder_values(email)
    changes: dict[str, frozenset[str]] = {}
    for name in PLACEHOLDER_ALLOW_DIMENSIONS + PLACEHOLDER_DENY_DIMENSIONS:
        current = getattr(grants, name)
        expanded = _expand_entries(current, subst, deny=deny or name in PLACEHOLDER_DENY_DIMENSIONS)
        if expanded is not current:
            changes[name] = expanded
    return replace(grants, **changes) if changes else grants


def _string_set(value: Any) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value.strip()}) if value.strip() else frozenset()
    if isinstance(value, Mapping):
        return frozenset(str(k).strip() for k in value.keys() if str(k).strip())
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item).strip() for item in value if str(item).strip())
    return frozenset({str(value).strip()}) if str(value).strip() else frozenset()


def _deep_merge_grants(base: GrantSet, other: GrantSet) -> GrantSet:
    return GrantSet(
        permissions=base.permissions | other.permissions,
        profiles=base.profiles | other.profiles,
        routes=base.routes | other.routes,
        settings_read=base.settings_read | other.settings_read,
        settings_write=base.settings_write | other.settings_write,
        toolsets=base.toolsets | other.toolsets,
        tools=base.tools | other.tools,
        skills_view=base.skills_view | other.skills_view,
        skills_load=base.skills_load | other.skills_load,
        skills_manage=base.skills_manage | other.skills_manage,
        mcp_servers=base.mcp_servers | other.mcp_servers,
        mcp_tools={**base.mcp_tools, **{k: base.mcp_tools.get(k, frozenset()) | v for k, v in other.mcp_tools.items()}},
        model_providers=base.model_providers | other.model_providers,
        models=base.models | other.models,
        file_read_roots=base.file_read_roots | other.file_read_roots,
        file_write_roots=base.file_write_roots | other.file_write_roots,
        file_denied_globs=base.file_denied_globs | other.file_denied_globs,
        file_allow_globs=base.file_allow_globs | other.file_allow_globs,
        cli_commands=base.cli_commands | other.cli_commands,
        cli_approval_commands=base.cli_approval_commands | other.cli_approval_commands,
        cli_denied_commands=base.cli_denied_commands | other.cli_denied_commands,
        cli_workdir_roots=base.cli_workdir_roots | other.cli_workdir_roots,
        workspaces=base.workspaces | other.workspaces,
        env_vars=base.env_vars | other.env_vars,
        usage_caps={**base.usage_caps, **other.usage_caps},
    )


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str
    sources: tuple[str, ...] = ()
    report_only: bool = False
    # Human-readable specifier of WHAT was denied (skill name, command word,
    # file path) so a deny is diagnosable without transcript archaeology.
    detail: str = ""


@dataclass(frozen=True)
class GrantSet:
    permissions: frozenset[str] = field(default_factory=frozenset)
    profiles: frozenset[str] = field(default_factory=frozenset)
    routes: frozenset[str] = field(default_factory=frozenset)
    settings_read: frozenset[str] = field(default_factory=frozenset)
    settings_write: frozenset[str] = field(default_factory=frozenset)
    toolsets: frozenset[str] = field(default_factory=frozenset)
    tools: frozenset[str] = field(default_factory=frozenset)
    skills_view: frozenset[str] = field(default_factory=frozenset)
    skills_load: frozenset[str] = field(default_factory=frozenset)
    skills_manage: frozenset[str] = field(default_factory=frozenset)
    mcp_servers: frozenset[str] = field(default_factory=frozenset)
    mcp_tools: dict[str, frozenset[str]] = field(default_factory=dict)
    model_providers: frozenset[str] = field(default_factory=frozenset)
    models: frozenset[str] = field(default_factory=frozenset)
    file_read_roots: frozenset[str] = field(default_factory=frozenset)
    file_write_roots: frozenset[str] = field(default_factory=frozenset)
    file_denied_globs: frozenset[str] = field(default_factory=frozenset)
    # Per-user allow exceptions that override a denied glob. A path matching an
    # allow_glob is readable/writable even when it also matches a denied glob,
    # so an admin can grant one person access to a specific secret-bearing path
    # (e.g. via the approvals queue) without loosening denied_globs for anyone
    # else. Allow beats deny only for the exact paths/globs listed here.
    file_allow_globs: frozenset[str] = field(default_factory=frozenset)
    cli_commands: frozenset[str] = field(default_factory=frozenset)
    # Mirrors the hermes-webui vendored GrantSet: commands that require an
    # approval before running, and commands explicitly denied for a user
    # (populated in subtract from a per-user cli deny). Kept in parity so a
    # dimension is never silently dropped on the agent side.
    cli_approval_commands: frozenset[str] = field(default_factory=frozenset)
    cli_denied_commands: frozenset[str] = field(default_factory=frozenset)
    cli_workdir_roots: frozenset[str] = field(default_factory=frozenset)
    # Workspaces zijn de mappen die de WebUI in zijn kiezer toont. Ze horen
    # hier thuis en niet in een los bestand: anders bepaalt de ene plek wat je
    # ziet en de andere wat je mag openen, en dan lopen die uit elkaar.
    workspaces: frozenset[str] = field(default_factory=frozenset)
    # Environment variables a caller's shell may receive. The terminal cannot
    # read the Hermes .env any more (it holds every platform key), so a person
    # who legitimately needs one key gets exactly that name granted and the
    # value is filled in for their child processes. Naming the variable is the
    # authorisation, so it is revocable and visible in the policy instead of
    # being a file everyone could open.
    env_vars: frozenset[str] = field(default_factory=frozenset)
    usage_caps: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> GrantSet:
        if not isinstance(data, Mapping):
            return cls()
        settings = data.get("settings") if isinstance(data.get("settings"), Mapping) else {}
        tools = data.get("tools") if isinstance(data.get("tools"), Mapping) else {}
        skills = data.get("skills") if isinstance(data.get("skills"), Mapping) else {}
        mcp = data.get("mcp") if isinstance(data.get("mcp"), Mapping) else {}
        models = data.get("models") if isinstance(data.get("models"), Mapping) else {}
        files = data.get("files") if isinstance(data.get("files"), Mapping) else {}
        cli = data.get("cli") if isinstance(data.get("cli"), Mapping) else {}
        env = data.get("env") if isinstance(data.get("env"), Mapping) else {}
        mcp_tools: dict[str, frozenset[str]] = {}
        raw_mcp_tools = mcp.get("tools") if isinstance(mcp, Mapping) else None
        if isinstance(raw_mcp_tools, Mapping):
            for server, names in raw_mcp_tools.items():
                mcp_tools[str(server)] = _string_set(names)
        command_ids: set[str] = set()
        for item in cli.get("commands", []) if isinstance(cli, Mapping) else []:
            if isinstance(item, Mapping):
                ident = item.get("id") or item.get("argv0")
                if ident:
                    command_ids.add(str(ident))
            elif item:
                command_ids.add(str(item))
        return cls(
            permissions=_string_set(data.get("permissions")),
            profiles=_string_set(data.get("profiles")),
            routes=_string_set(data.get("routes")),
            settings_read=_string_set(settings.get("read") if isinstance(settings, Mapping) else None),
            settings_write=_string_set(settings.get("write") if isinstance(settings, Mapping) else None),
            toolsets=_string_set(tools.get("toolsets") if isinstance(tools, Mapping) else data.get("toolsets")),
            tools=_string_set(tools.get("builtins") if isinstance(tools, Mapping) else data.get("tools")),
            skills_view=_string_set(skills.get("view") if isinstance(skills, Mapping) else None),
            skills_load=_string_set(skills.get("load") if isinstance(skills, Mapping) else None),
            skills_manage=_string_set(skills.get("manage") if isinstance(skills, Mapping) else None),
            mcp_servers=_string_set(mcp.get("servers") if isinstance(mcp, Mapping) else None),
            mcp_tools=mcp_tools,
            model_providers=_string_set(models.get("providers") if isinstance(models, Mapping) else None),
            models=_string_set(models.get("models") if isinstance(models, Mapping) else None),
            file_read_roots=_string_set(files.get("read_roots") if isinstance(files, Mapping) else None),
            file_write_roots=_string_set(files.get("write_roots") if isinstance(files, Mapping) else None),
            file_denied_globs=_string_set(files.get("denied_globs") if isinstance(files, Mapping) else None),
            file_allow_globs=_string_set(files.get("allow_globs") if isinstance(files, Mapping) else None),
            cli_commands=frozenset(command_ids),
            cli_approval_commands=_string_set(cli.get("approval_commands") if isinstance(cli, Mapping) else None),
            cli_denied_commands=_string_set(cli.get("denied_commands")),
            cli_workdir_roots=_string_set(cli.get("workdir_roots") if isinstance(cli, Mapping) else None),
            workspaces=_string_set(data.get("workspaces")),
            env_vars=_string_set(env.get("vars") if isinstance(env, Mapping) else None),
            usage_caps=dict(data.get("usage_caps") or {}),
        )

    def merge(self, other: GrantSet) -> GrantSet:
        return _deep_merge_grants(self, other)

    def is_empty(self) -> bool:
        """True when this grant set carries nothing (an absent deny block)."""
        return self == GrantSet()

    def to_mapping(self) -> dict:
        """Policy-shaped, secret-free effective grant/deny representation."""
        return {
            "permissions": sorted(self.permissions), "profiles": sorted(self.profiles),
            "routes": sorted(self.routes), "workspaces": sorted(self.workspaces),
            "settings": {"read": sorted(self.settings_read), "write": sorted(self.settings_write)},
            "tools": {"builtins": sorted(self.tools), "toolsets": sorted(self.toolsets)},
            "skills": {"view": sorted(self.skills_view), "load": sorted(self.skills_load), "manage": sorted(self.skills_manage)},
            "mcp": {"servers": sorted(self.mcp_servers), "tools": {k: sorted(v) for k, v in self.mcp_tools.items()}},
            "models": {"providers": sorted(self.model_providers), "models": sorted(self.models)},
            "files": {"read_roots": sorted(self.file_read_roots), "write_roots": sorted(self.file_write_roots),
                      "denied_globs": sorted(self.file_denied_globs), "allow_globs": sorted(self.file_allow_globs)},
            "cli": {"commands": sorted(self.cli_commands), "approval_commands": sorted(self.cli_approval_commands),
                    "denied_commands": sorted(self.cli_denied_commands), "workdir_roots": sorted(self.cli_workdir_roots)},
            "env": {"vars": sorted(self.env_vars)}, "usage_caps": dict(self.usage_caps),
        }

    def subtract(self, deny: GrantSet) -> GrantSet:
        """Return this grant set with everything in ``deny`` removed.

        A per-user (or per-group) deny block overrides the grants inherited
        from roles and groups: a member of a group that grants a skill can be
        individually blocked from that one skill. ``"*"`` in a deny field wipes
        the whole category. A specific deny cannot narrow a wildcard grant
        (``"*"`` stays ``"*"``): a bootstrap admin is never run through this
        path anyway. denied_globs and usage_caps are left untouched: they are
        deny-by-nature (adding to them is a grant merge, not a subtraction),
        and caps are numeric limits, not grants to remove.
        """
        def sub(base: frozenset[str], remove: frozenset[str]) -> frozenset[str]:
            if "*" in remove:
                return frozenset()
            return base - remove

        mcp_tools: dict[str, frozenset[str]] = {}
        if "*" not in deny.mcp_servers:
            for server, tools in self.mcp_tools.items():
                if server in deny.mcp_servers:
                    continue  # whole server denied
                dtools = deny.mcp_tools.get(server)
                mcp_tools[server] = frozenset() if (dtools and "*" in dtools) else (
                    tools - dtools if dtools else tools)

        return GrantSet(
            permissions=sub(self.permissions, deny.permissions),
            profiles=sub(self.profiles, deny.profiles),
            routes=sub(self.routes, deny.routes),
            settings_read=sub(self.settings_read, deny.settings_read),
            settings_write=sub(self.settings_write, deny.settings_write),
            toolsets=sub(self.toolsets, deny.toolsets),
            tools=sub(self.tools, deny.tools),
            skills_view=sub(self.skills_view, deny.skills_view),
            skills_load=sub(self.skills_load, deny.skills_load),
            skills_manage=sub(self.skills_manage, deny.skills_manage),
            mcp_servers=sub(self.mcp_servers, deny.mcp_servers),
            mcp_tools=mcp_tools,
            model_providers=sub(self.model_providers, deny.model_providers),
            models=sub(self.models, deny.models),
            file_read_roots=sub(self.file_read_roots, deny.file_read_roots),
            file_write_roots=sub(self.file_write_roots, deny.file_write_roots),
            file_denied_globs=self.file_denied_globs,
            file_allow_globs=sub(self.file_allow_globs, deny.file_allow_globs),
            cli_commands=sub(self.cli_commands, deny.cli_commands),
            cli_approval_commands=self.cli_approval_commands,
            cli_denied_commands=self.cli_denied_commands | deny.cli_commands,
            cli_workdir_roots=sub(self.cli_workdir_roots, deny.cli_workdir_roots),
            workspaces=sub(self.workspaces, deny.workspaces),
            env_vars=sub(self.env_vars, deny.env_vars),
            usage_caps=dict(self.usage_caps),
        )


@dataclass(frozen=True)
class GovernanceRole:
    name: str
    grants: GrantSet = field(default_factory=GrantSet)
    description: str = ""


@dataclass(frozen=True)
class GovernanceGroup:
    name: str
    roles: tuple[str, ...] = ()
    grants: GrantSet = field(default_factory=GrantSet)
    # Removed from the effective grants after all merges (see resolver). Lets a
    # group carve an exception out of what its roles grant.
    deny: GrantSet = field(default_factory=GrantSet)
    sso_groups: frozenset[str] = field(default_factory=frozenset)
    description: str = ""


@dataclass(frozen=True)
class GovernanceUser:
    email: str
    roles: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    grants: GrantSet = field(default_factory=GrantSet)
    # The per-person override: subtracted from the effective grants LAST, so it
    # beats any role or group grant. This is how one member of a group is
    # individually blocked from a capability the group otherwise hands out.
    deny: GrantSet = field(default_factory=GrantSet)

    # Empty access controls identify a legacy entry; explicit modes never
    # silently inherit legacy behavior.
    access_level: str = ""
    access_mode: str = ""
    approval_mode: str = "manual"
    approval_prompt: str = ""
    approval_configured: bool = False


@dataclass(frozen=True)
class GovernancePolicy:
    version: int = 1
    mode: str = "off"
    default_effect: str = "deny"
    bootstrap_admins: tuple[str, ...] = ()
    roles: dict[str, GovernanceRole] = field(default_factory=dict)
    groups: dict[str, GovernanceGroup] = field(default_factory=dict)
    users: dict[str, GovernanceUser] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def enabled(self) -> bool:
        return self.mode in {"report_only", "enforce"}

    @property
    def enforce(self) -> bool:
        return self.mode == "enforce"


@dataclass(frozen=True)
class GovernanceSubject:
    email: str = ""
    display_name: str = ""
    provider: str = ""
    user_id: str = ""
    org_id: str = ""
    roles: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    claims: Mapping[str, Any] = field(default_factory=dict)
    token_scopes: tuple[str, ...] = ()

    @property
    def normalized_email(self) -> str:
        return _norm_email(self.email)


@dataclass(frozen=True)
class EffectiveAccess:
    subject: GovernanceSubject
    mode: str
    roles: frozenset[str] = field(default_factory=frozenset)
    groups: frozenset[str] = field(default_factory=frozenset)
    permissions: frozenset[str] = field(default_factory=frozenset)
    profiles: frozenset[str] = field(default_factory=frozenset)
    routes: frozenset[str] = field(default_factory=frozenset)
    grants: GrantSet = field(default_factory=GrantSet)
    grant_sources: tuple[str, ...] = ()
    permission_sources: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    deny: GrantSet = field(default_factory=GrantSet)
    role_ceiling: GrantSet | None = None
    access_level: str = ""
    access_mode: str = ""
    approval_mode: str = "manual"
    approval_prompt: str = ""
    approval_configured: bool = False

    def host_execution_restricted(self) -> bool:
        return bool((self.access_mode or self.access_level or self.approval_configured) and (
            self.deny.file_read_roots or self.deny.file_write_roots or self.deny.file_denied_globs or self.deny.env_vars))

    def allows(self, dimension: str, value: str, *, path: bool = False) -> bool:
        # Operational default-allow does not turn a non-admin into a policy
        # administrator. Apply level limits to concrete permissions at use
        # time, including capabilities introduced after the route catalog.
        if self.access_mode == "blacklist" and "bootstrap_admin" not in self.grant_sources and dimension == "permissions":
            level = self.access_level or "user"
            if level != "admin" and value.startswith("governance:"):
                return False
            if level == "user" and (value.endswith(":admin") or value in {
                "terminal:use", "config:write", "system:write", "system:ops", "gateway:restart",
                "model:write", "mcp:write", "plugins:write",
            }):
                return False
        if self.host_execution_restricted() and (
            (dimension == "permissions" and (value == "terminal:use" or value.startswith("git:")))
            or (dimension == "tools" and value in {"terminal", "execute_code"})
        ):
            return False
        if grant_matches(getattr(self.deny, dimension), value, path=path):
            return False
        # A reserved permission (org:, billing:, departments:, support:, a2a:,
        # screen:) is never reached by a wildcard, not in the ceiling and not
        # in the grant (plan 3.6); a broad deny above still denies it.
        if dimension == "permissions":
            def matches(values, candidate, *, path=False):
                return permission_matches(values, candidate)
        else:
            matches = grant_matches
        if self.role_ceiling is not None and not matches(getattr(self.role_ceiling, dimension), value, path=path):
            return False
        values = getattr(self, dimension) if dimension in {"permissions", "profiles", "routes"} else getattr(self.grants, dimension)
        return matches(values, value, path=path)

    def configuration_denies_file(self, *paths: str) -> bool:
        """A technical-data exception cannot reopen a specific sensitive deny.

        Blacklist exceptions may cross the generic Hermes storage boundary;
        credentials/financial paths retain their configured explicit denial.
        Callers provide resolved and raw paths so aliases cannot hide a deny.
        Legacy/whitelist exception behavior is intentionally unchanged.
        """
        # Keep each pathname's exception attached to that pathname. A raw
        # workspace alias must not authorize a different canonical target.
        for path in paths:
            if not path:
                continue
            values = {str(path), str(path).rsplit("/", 1)[-1]}
            denied = {pattern for pattern in self.grants.file_denied_globs
                      if any(grant_matches({pattern}, value) for value in values)}
            if not denied:
                continue
            exception = any(grant_matches(self.grants.file_allow_globs, value) for value in values)
            if not exception:
                return True
            if self.access_mode == "blacklist" and denied - {"**/.hermes/**"}:
                # 07-10-2026 (Michael): an approved per-person exception for ONE concrete
                # path (a file, or one folder as "<dir>" / "<dir>/**") reopens a FOLDER deny
                # it lies inside (e.g. ".../clients/**"); an approval that the engine then
                # refused kept people blocked (Yaser, IvCB and CCC key folders). Name and type
                # denies ("**/.env", "*bunq*", "*/credentials/*") and wildcard exceptions
                # still never reopen anything.
                for pattern in denied - {"**/.hermes/**"}:
                    if not any(_concrete_exception_reopens(pattern, allow, value)
                               for allow in self.grants.file_allow_globs for value in values):
                        return True
        return False

    def _allowed_by_set(self, values: frozenset[str], value: str) -> bool:
        return "*" in values or value in values

    def has_permission(self, permission: str) -> bool:
        return self.allows("permissions", permission)

    def is_profile_allowed(self, profile: str) -> bool:
        return self.allows("profiles", profile or "default")

    def is_route_allowed(self, path: str) -> bool:
        return self.allows("routes", path)

    def is_tool_allowed(self, tool_name: str) -> bool:
        return self.allows("tools", tool_name)

    def explain_permission(self, permission: str) -> AccessDecision:
        if self.has_permission(permission):
            return AccessDecision(True, "allowed", tuple(self.permission_sources.get(permission) or self.permission_sources.get("*") or ()))
        return AccessDecision(False, "explicit_deny" if grant_matches(self.deny.permissions, permission) else "not_whitelisted", ())


def _concrete_base(pattern: str) -> str | None:
    """"<abs dir>" for "<abs dir>" or "<abs dir>/**" without other wildcards, else None."""
    base = pattern.removesuffix("/**")
    if not base.startswith("/") or any(ch in base for ch in "*?["):
        return None
    return base.rstrip("/") or "/"


def _concrete_exception_reopens(deny: str, allow: str, value: str) -> bool:
    """A concrete exception covering *value* reopens a concrete folder deny it lies inside."""
    deny_base, allow_base = _concrete_base(deny), _concrete_base(allow)
    if deny_base is None or allow_base is None:
        return False
    covers = value == allow_base or (allow.endswith("/**") and value.startswith(allow_base + "/"))
    inside = allow_base == deny_base or allow_base.startswith(deny_base.rstrip("/") + "/")
    return covers and inside
