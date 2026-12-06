"""`hermes mcp add --auth oauth` waits for the OAuth login like `hermes mcp login` does.

The first probe of an OAuth server IS the browser login. It was bounded by the plain 30 s
connect_timeout, so a user who opened the authorization link after a minute found the session
gone, the redirect refused and the server never saved.
"""

import argparse

import pytest


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))


def _args(**kw):
    base = {"name": "wispr", "url": "https://mcp.example.test/mcp", "mcp_command": None, "args": None,
            "auth": "oauth", "preset": None, "env": None, "connect_timeout": None, "mcp_action": "add"}
    base.update(kw)
    return argparse.Namespace(**base)


def _record_probe(monkeypatch):
    import hermes_cli.mcp_config as mc
    seen = {}

    def _probe(name, config, connect_timeout=None, **kw):
        seen["connect_timeout"] = connect_timeout
        seen["oauth"] = dict(config.get("oauth") or {})
        raise RuntimeError("probe replaced by recorder")

    monkeypatch.setattr(mc, "_probe_single_server", _probe)
    monkeypatch.setattr("tools.mcp_oauth_manager.get_manager",
                        lambda: type("M", (), {"get_or_build_provider": lambda *a, **k: object()})())
    monkeypatch.setattr("builtins.input", lambda _: "n")  # decline "save anyway"
    return mc, seen


def test_oauth_add_probe_uses_default_login_window(monkeypatch, capsys):
    mc, seen = _record_probe(monkeypatch)
    mc.cmd_mcp_add(_args())
    assert seen["connect_timeout"] == 315.0  # oauth.timeout default 300 s + 15 s exchange, not 30 s


def test_oauth_timeout_flag_extends_the_login_window(monkeypatch, capsys):
    mc, seen = _record_probe(monkeypatch)
    mc.cmd_mcp_add(_args(oauth_timeout=2700.0))
    assert seen["oauth"]["timeout"] == 2700.0
    assert seen["connect_timeout"] == 2715.0


def test_oauth_timeout_flag_rejected_without_oauth(monkeypatch, capsys):
    mc, seen = _record_probe(monkeypatch)
    mc.cmd_mcp_add(_args(auth=None, oauth_timeout=2700.0))
    assert "connect_timeout" not in seen
    assert "--oauth-timeout only applies" in capsys.readouterr().out


def test_non_oauth_add_keeps_plain_connect_bound(monkeypatch, capsys):
    mc, seen = _record_probe(monkeypatch)
    monkeypatch.setattr(mc, "_configure_http_auth", lambda *a, **k: True)
    mc.cmd_mcp_add(_args(auth=None))
    assert seen["connect_timeout"] is None  # _probe_single_server falls back to connect_timeout (30 s)


def test_parser_accepts_oauth_timeout():
    from hermes_cli.subcommands.mcp import build_mcp_parser
    parser = argparse.ArgumentParser()
    build_mcp_parser(parser.add_subparsers(dest="command"), cmd_mcp=lambda args: None)
    ns = parser.parse_args(["mcp", "add", "wispr", "--url", "https://x.test/mcp", "--auth", "oauth",
                            "--oauth-timeout", "2700"])
    assert ns.oauth_timeout == 2700.0
