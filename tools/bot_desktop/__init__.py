"""Bot Desktop: per-profile headless Xfce desktop over RFB, viewed from Hermes Desktop.

``runtime`` owns the Xvnc/Xfce process and the published env; ``lease`` owns who may drive the
screen (agent vs. human); ``rfb_filter`` is the byte-level input gate the WebSocket bridge applies.
"""

import os as _os
import re as _re

_DEFAULT_DIRNAME = "bot-desktop"


def desktop_dirname() -> str:
    """Name of the per-profile desktop state dir under ``HERMES_HOME`` (default ``bot-desktop``).

    ``HERMES_BOT_DESKTOP_DIRNAME`` lets two processes that share one ``HERMES_HOME`` but not one
    ``/tmp`` (e.g. a gateway and a WebUI container on the same volume) each run their own desktop
    instead of overwriting each other's ``Xauthority``/``rfb.sock``. Only a plain directory name is
    accepted; anything else falls back to the default.
    """
    name = (_os.environ.get("HERMES_BOT_DESKTOP_DIRNAME") or "").strip()
    return name if _re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name) and name not in (".", "..") else _DEFAULT_DIRNAME

