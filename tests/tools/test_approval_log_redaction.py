"""Blocked-command WARNING logs must not carry secrets passed on the command line."""
import logging
from unittest.mock import patch

from tools import approval
from tools.approval import _log_safe_command


def test_secret_flag_values_are_masked():
    assert _log_safe_command("tool login --password hunter2 --user alice") == (
        "tool login --password *** --user alice (42 chars)")
    assert "hunter2" not in _log_safe_command("tool --wachtwoord 'hunter2 x' run")
    assert "hunter2" not in _log_safe_command('mysql --password="hunter2" db')
    assert "s3cr3t" not in _log_safe_command("curl --api-key s3cr3t https://example.com")
    assert _log_safe_command("export TOKEN=abc && ls") == "export TOKEN=*** && ls (22 chars)"
    assert _log_safe_command("ls -la") == "ls -la (6 chars)"


def test_long_command_is_clipped_with_length():
    out = _log_safe_command("echo " + "a" * 500)
    assert out.endswith("(505 chars)") and len(out) < 230


def test_profile_scope_block_log_is_redacted(caplog):
    class _Scope:
        resolve_profile = staticmethod(lambda: "scoped")
        is_scoped = staticmethod(lambda profile: True)
        check_command = staticmethod(lambda profile, command, cwd=None: (False, "outside project"))

    with patch.object(approval, "_load_profile_scope", return_value=_Scope), \
            caplog.at_level(logging.WARNING, logger=approval.logger.name):
        res = approval._check_profile_scope_guard("tool login --password hunter2 --token=abc123")
    assert res["approved"] is False
    assert "hunter2" not in caplog.text and "abc123" not in caplog.text
    assert "--password ***" in caplog.text


def test_user_deny_block_log_is_redacted(caplog):
    with patch.object(approval, "_match_user_deny_rule", return_value="tool *"), \
            caplog.at_level(logging.WARNING, logger=approval.logger.name):
        assert approval._user_deny_block("tool --secret hunter2") is not None
    assert "hunter2" not in caplog.text
