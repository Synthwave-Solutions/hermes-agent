from unittest.mock import Mock

from tools.connectors import identity
from tools.connectors.gateway.bridge import run_remote
from tools.connectors.gateway.merge import partition_calls


def test_disabled_connector_never_reaches_gateway_and_reset_restores_defaults():
    plans = partition_calls([{"name": "connectors__calendar__list", "arguments": {}}]).remote
    factory = Mock(side_effect=AssertionError("disabled connector reached the gateway"))
    token = identity.bind_connector_identity(lambda: None, disabled_connectors={"calendar"})
    try:
        result = run_remote(plans, "chat-turn", availability=lambda: True, client_factory=factory)
        assert result[0]["error"]["code"] == "CONNECTOR_DISABLED_IN_CHAT"
        factory.assert_not_called()
        assert identity.connector_enabled_in_chat("mail")
    finally:
        identity.reset_connector_identity(token)
    assert identity.connector_enabled_in_chat("calendar")


def test_mixed_batch_preserves_slots_and_allowed_connectors():
    calls = [{"name": f"connectors__{name}__list", "arguments": {}} for name in ("mail", "calendar", "drive")]
    plans = partition_calls(calls).remote
    client = Mock()
    client.execute.return_value = [{"response": "a"}, {"response": "b"}]
    token = identity.bind_connector_identity(lambda: None, disabled_connectors={"calendar"})
    try:
        entries = run_remote(plans, "mixed", availability=lambda: True, client_factory=lambda: client)
        assert [entry["index"] for entry in entries] == [0, 1, 2]
        assert entries[1]["error"]["code"] == "CONNECTOR_DISABLED_IN_CHAT"
        assert [plan.connector for plan in client.execute.call_args.args[0]] == ["mail", "drive"]
    finally:
        identity.reset_connector_identity(token)


def test_native_chat_choices_scope_discovery_cli_dispatch_and_model_routes(monkeypatch):
    import json
    import pytest
    from types import SimpleNamespace
    import model_tools
    from agent.agent_init_governance import _enforce_dashboard_governance_model_policy
    from tools.terminal_tool import terminal_tool

    names = {"lookup_notes": "mcp-notes", "list_docs": "mcp-docs", "search_web": "web"}
    monkeypatch.setattr(model_tools.registry, "get_entry", lambda n: SimpleNamespace(toolset=names.get(n, "")))
    schemas = [{"function": {"name": n}} for n in names]
    agent = SimpleNamespace(provider="custom", requested_provider="custom:example", base_url="https://api.example.test/v1", model="chat")
    token = identity.bind_connector_identity(lambda: None, disabled_native={
        "mcp:notes", "cli:gh", "profile_api:toolset:web", "profile_api:custom:example"},
        disabled_endpoints={"https://api.example.test/v1"})
    try:
        assert model_tools._filter_tools_by_governance(schemas) == schemas[1:2]
        assert "disabled in this chat" in model_tools.handle_function_call("lookup_notes", {})
        assert "disabled in this chat" in json.loads(terminal_tool("gh --version"))["error"]
        with pytest.raises(PermissionError, match="disabled in this chat"):
            _enforce_dashboard_governance_model_policy(agent)
        agent.requested_provider = "custom"
        with pytest.raises(PermissionError, match="disabled in this chat"):
            _enforce_dashboard_governance_model_policy(agent)
        agent.base_url = "https://other.example.test/v1"
        _enforce_dashboard_governance_model_policy(agent)
    finally:
        identity.reset_connector_identity(token)
    assert model_tools._filter_tools_by_governance(schemas) == schemas


def test_auxiliary_requests_honor_the_same_chat_endpoint_on_retries():
    import asyncio
    import pytest
    from types import SimpleNamespace
    from agent.auxiliary_client import _relay_sync_completion, _relay_async_completion, _relay_sync_stream
    client = SimpleNamespace(base_url="https://api.example.test/v1/")
    token = identity.bind_connector_identity(lambda: None, disabled_endpoints={"https://api.example.test/v1"})
    try:
        for send in (_relay_sync_completion, _relay_sync_stream):
            with pytest.raises(PermissionError, match="disabled in this chat"):
                send(client, {}, provider="custom")
        with pytest.raises(PermissionError, match="disabled in this chat"):
            asyncio.run(_relay_async_completion(client, {}, provider="custom"))
    finally:
        identity.reset_connector_identity(token)
