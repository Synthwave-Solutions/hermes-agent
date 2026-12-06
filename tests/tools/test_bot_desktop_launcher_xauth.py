"""A Bot Desktop launch must not invalidate the cookie of an X server that is still running.

The launcher truncated the profile's Xauthority before adding its own display's cookie. When a
second launch ran beside a surviving Xvnc (another display number), the live server's entry was
gone and every client of it, the bot's Chromium included, died with "Authorization required, but
no authorization protocol specified".
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[2] / "tools" / "bot_desktop" / "launcher.sh"
pytestmark = pytest.mark.platforms("linux")


def _run_launcher(tmp_path: Path, display: int) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for stub in ("Xvnc", "xdpyinfo", "setxkbmap", "xsetroot", "xset", "dbus-run-session"):
        p = bindir / stub
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    for tool in ("mkdir", "sed", "cat", "printf", "dirname", "bash", "sh", "rm", "ln", "touch", "chmod",
                 "xauth", "od", "tr", "awk", "grep", "seq", "sleep", "kill"):
        real = shutil.which(tool)
        if real and not (bindir / tool).exists():
            (bindir / tool).symlink_to(real)
    env = {
        "PATH": str(bindir), "HOME": str(tmp_path),
        "HERMES_BD_PROFILE": "t", "HERMES_BD_DISPLAY_NUM": str(display),
        "HERMES_BD_SOCKET": str(tmp_path / "rfb.sock"), "HERMES_BD_XAUTH": str(tmp_path / "Xauthority"),
        "HERMES_BD_ENV_FILE": str(tmp_path / "env"), "HERMES_BD_CONFIG_HOME": str(tmp_path / "xdg"),
    }
    subprocess.run(["bash", str(LAUNCHER)], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)


def _cookies(xauth: Path) -> dict[str, str]:
    out = subprocess.run(["xauth", "-f", str(xauth), "list"], capture_output=True, text=True, check=True).stdout
    return {line.split()[0].split(":")[-1]: line.split()[-1] for line in out.splitlines() if line.strip()}


@pytest.mark.skipif(shutil.which("xauth") is None, reason="xauth not installed")
def test_relaunch_on_other_display_keeps_live_servers_cookie(tmp_path):
    _run_launcher(tmp_path, 41)
    first = _cookies(tmp_path / "Xauthority")
    assert set(first) == {"41"}
    _run_launcher(tmp_path, 42)
    after = _cookies(tmp_path / "Xauthority")
    assert after["41"] == first["41"], "a still-running server's cookie must survive another launch"
    assert "42" in after and after["42"] != first["41"]
    assert oct(os.stat(tmp_path / "Xauthority").st_mode & 0o777) == "0o600"


@pytest.mark.skipif(shutil.which("xauth") is None, reason="xauth not installed")
def test_relaunch_on_same_display_rotates_its_cookie(tmp_path):
    _run_launcher(tmp_path, 43)
    first = _cookies(tmp_path / "Xauthority")["43"]
    _run_launcher(tmp_path, 43)
    after = _cookies(tmp_path / "Xauthority")
    assert list(after) == ["43"] and after["43"] != first  # replaced, not duplicated
