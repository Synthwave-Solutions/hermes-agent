"""Host-bound personal connector identity, inherited by delegated tool threads.

A bound resolver is authoritative, including a missing credential. Multi-user
hosts must never fall back to a bot's or the installation owner's account.
"""
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Sequence


@dataclass(frozen=True)
class _PersonalIdentity:
    resolver: Callable[[], str | None]
    authorize_connection: Callable[[Sequence[str]], None] | None = None
    disabled_connectors: frozenset[str] = frozenset()
    toolsets: frozenset[str] = frozenset()
    commands: frozenset[str] = frozenset()
    providers: frozenset[str] = frozenset()
    endpoints: frozenset[str] = frozenset()


_identity: ContextVar[_PersonalIdentity | None] = ContextVar("connector_identity", default=None)


def bind_connector_identity(
    resolver: Callable[[], str | None], *,
    authorize_connection: Callable[[Sequence[str]], None] | None = None,
    disabled_connectors: Sequence[str] = (),
    disabled_native: Sequence[str] = (),
    disabled_endpoints: Sequence[str] = (),
):
    """Bind server-owned credentials and policy with one reset token.

    The optional policy callback raises to refuse a connection mutation. Legacy
    single-user callers can keep binding only their credential resolver.
    """
    from hermes_cli.route_identity import normalize_route_base_url
    groups, commands, providers = set(), set(), set()
    for choice in disabled_native:
        source, _, key = choice.partition(":")
        if source == "mcp":
            groups.add("mcp-" + key)
        elif source == "cli":
            commands.add(key)
        elif source == "profile_api":
            if key.startswith("toolset:"):
                groups.add(key.removeprefix("toolset:"))
            else:
                providers.add(key.lower())
    return _identity.set(_PersonalIdentity(
        resolver, authorize_connection, frozenset(name.lower() for name in disabled_connectors),
        frozenset(groups), frozenset(commands), frozenset(providers),
        frozenset(normalize_route_base_url(url) for url in disabled_endpoints if url),
    ))


def reset_connector_identity(token) -> None:
    _identity.reset(token)


def personal_connector_bound() -> bool:
    return _identity.get() is not None


def personal_connector_token() -> tuple[bool, str | None]:
    identity = _identity.get()
    if identity is None:
        return False, None
    value = identity.resolver()
    return True, value.strip() if isinstance(value, str) and value.strip() else None


def authorize_personal_connection(connectors: Sequence[str]) -> None:
    identity = _identity.get()
    if identity is not None and identity.authorize_connection is not None:
        identity.authorize_connection(tuple(connectors))


def connector_enabled_in_chat(slug: str) -> bool:
    identity = _identity.get()
    return identity is None or slug.lower() not in identity.disabled_connectors


def disabled_chat_toolsets() -> frozenset[str]:
    identity = _identity.get()
    return identity.toolsets if identity is not None else frozenset()


def chat_tool_enabled(tool_name, registry) -> bool:
    groups = disabled_chat_toolsets()
    if not groups:
        return True
    entry = registry.get_entry(tool_name)
    return entry is None or entry.toolset not in groups


def chat_command_enabled(command: str) -> bool:
    identity = _identity.get()
    if identity is None or not identity.commands:
        return True
    from hermes_cli.dashboard_governance.models import GrantSet
    from hermes_cli.dashboard_governance.tool_policy import _check_cli_command
    return _check_cli_command(command, GrantSet(cli_denied_commands=identity.commands), lenient=True).allowed


def require_chat_provider(provider, base_url=None, requested=None):
    identity = _identity.get()
    if identity is None or not (identity.providers or identity.endpoints):
        return
    from hermes_cli.route_identity import normalize_route_base_url
    names = {str(name).strip().lower() for name in (provider, requested) if name}
    if names & identity.providers or normalize_route_base_url(base_url) in identity.endpoints:
        raise PermissionError("This model API is disabled in this chat. Enable it in Connectors or select another provider.")
