"""HERMES_BOT_DESKTOP_DIRNAME: separate desktop state dirs for processes sharing one HERMES_HOME."""

import pytest

from tools.bot_desktop import desktop_dirname


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def test_default_dirname(monkeypatch):
    monkeypatch.delenv("HERMES_BOT_DESKTOP_DIRNAME", raising=False)
    assert desktop_dirname() == "bot-desktop"


@pytest.mark.parametrize("value", ["bot-desktop-webui", "desk_2", "a.b"])
def test_custom_dirname(monkeypatch, value):
    monkeypatch.setenv("HERMES_BOT_DESKTOP_DIRNAME", value)
    assert desktop_dirname() == value


@pytest.mark.parametrize("value", ["", "  ", "..", ".", "../x", "a/b", "x" * 65, "bad name"])
def test_invalid_dirname_falls_back(monkeypatch, value):
    monkeypatch.setenv("HERMES_BOT_DESKTOP_DIRNAME", value)
    assert desktop_dirname() == "bot-desktop"


def test_runtime_and_lease_follow_dirname(home, monkeypatch):
    from tools.bot_desktop import lease, runtime

    monkeypatch.setenv("HERMES_BOT_DESKTOP_DIRNAME", "bot-desktop-webui")
    assert runtime.state_dir() == home / "bot-desktop-webui"
    assert lease._path(None) == home / "bot-desktop-webui" / "lease.json"
    assert lease._path(str(home)) == home / "bot-desktop-webui" / "lease.json"

    monkeypatch.delenv("HERMES_BOT_DESKTOP_DIRNAME")
    assert runtime.state_dir() == home / "bot-desktop"
