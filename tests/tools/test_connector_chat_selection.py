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
