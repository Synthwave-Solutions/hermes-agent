"""Reproduce the two SynthPulse plugins in one provisioned Hermes profile."""

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from hermes_cli import config
from hermes_constants import get_hermes_home

ROOT = Path(__file__).resolve().parents[2]
CANVAS = "hermes-canvas"
DELEGATION = "advanced-delegation"
CANVAS_REF = "d6eeff0d6f7ec653262537bdd7bb001cc6d3c7f8"
DELEGATION_REF = "a2cd37a61a887b9f82125be046bb7e096e349610"
# Digests cover the installed trees, including the local Canvas manifest change.
DIGESTS = {
    CANVAS: "995b8cb5f1ae4d801db5eeceb186390193d7de52364c932a4ba1b361e0449d70",
    DELEGATION: "51716f8922dc4aafa39f365b884e75cfa1f9fbb84c23bc56b26cabdb05895f04",
}


def verify_tree(directory, name):
    digest = hashlib.sha256()
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Expected a local plugin directory for {name}")
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in {name}")
        if "__pycache__" in relative.parts or relative.as_posix() == "LOCAL-BUILD.txt":
            continue
        if path.is_file():
            digest.update(relative.as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != DIGESTS[name]:
        raise ValueError(f"Unexpected {name} files. Inspect the installation before continuing.")


def route_settings(data):
    model = data["model"]
    delegation = data["delegation"]
    if model["provider"] != "custom:omniroute" or delegation["model"] != "synthwave-auto":
        raise ValueError("This deployment expects Synthwave Auto and OmniRoute")
    if any(delegation.get(k) for k in ("provider", "base_url", "api_key", "api_mode", "request_overrides")):
        raise ValueError("Review existing delegation overrides before switching to model routes")
    candidates = model["routing"]["candidates"]
    if candidates["general"]["model"] != delegation["model"]:
        raise ValueError("The general route must preserve the delegation model")
    options = []
    for name, candidate in candidates.items():
        # Copy only the fields used for routing. Hermes resolves credentials at runtime.
        options.append(dict(name=name, model=candidate["model"], provider=model["provider"],
                            description=" ".join(candidate["description"].split())))
    settings = dict(default="general", options=options)
    if delegation.get("backend", "default") not in ("default", "model_map"):
        raise ValueError("A different delegation backend is active")
    previous = delegation.get("backends", {}).get("model_map", {})
    if any(key in previous and previous[key] != value for key, value in settings.items()):
        raise ValueError("Review existing model routes before replacing them")
    return settings


def hermes(*args):
    subprocess.run([sys.executable, str(ROOT / "hermes"), *args], cwd=ROOT, check=True)


def install_canvas(home):
    from hermes_cli.plugins_cmd import _resolve_git_executable

    git = _resolve_git_executable()
    if not git:
        raise RuntimeError("Git is required to fetch Canvas")
    # Keep incomplete plugins outside the discovery tree until validation passes.
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        stage = Path(tmp) / CANVAS
        prefix = [git, "-C", str(stage)]
        stage.mkdir(mode=0o700)
        subprocess.run([*prefix, "init", "-q"], check=True)
        subprocess.run([*prefix, "fetch", "-q", "--depth=1", "https://github.com/0xbyt4/hermes-canvas.git",
                        CANVAS_REF], check=True)
        subprocess.run([*prefix, "-c", "core.autocrlf=false", "checkout", "-q", "--detach", CANVAS_REF], check=True)
        shutil.rmtree(stage / ".git")
        manifest = stage / "plugin.yaml"
        text = manifest.read_text(encoding="utf-8").replace("version: 0.1.0", "version: 0.1.0+synthpulse.1")
        text = text.replace('requires_hermes: ">=0.22.7"',
                            '# Locally tested on SynthPulse 0.22.5+304. Upstream minimum 0.22.7.\n'
                            'requires_hermes: ">=0.22.5"')
        manifest.write_text(text, encoding="utf-8")
        verify_tree(stage, CANVAS)
        hermes("plugins", "validate", str(stage))
        stage.rename(home / "plugins" / CANVAS)


def configure(check):
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    from tools.delegate_tool_routes import schema_extension

    discover_plugins(force=True)
    loaded = {p["name"] for p in get_plugin_manager().list_plugins() if p["enabled"] and not p["error"]}
    if not loaded.issuperset(DIGESTS):
        raise RuntimeError("Both plugins must load before switching delegation")
    path = config.get_config_path()
    data = config.require_readable_config_before_write(path)
    settings = route_settings(data)
    section = data["delegation"]
    block = section.setdefault("backends", {}).setdefault("model_map", {})
    changed = section.get("backend") != "model_map" or any(block.get(k) != v for k, v in settings.items())
    block.update(settings)
    section["backend"] = "model_map"
    names = [entry["name"] for entry in settings["options"]]
    if schema_extension(section)[0].get("option", {}).get("enum") != names:
        raise RuntimeError("delegate_task did not expose all configured routes")
    if changed:
        if check:
            raise ValueError("Model routes are not active")
        config.atomic_config_write(path, data)
    print(f"Canvas and Advanced Delegation ready. {len(names)} model routes, default general.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify without installing or editing config")
    args = parser.parse_args()
    home = get_hermes_home()
    data = config.require_readable_config_before_write(config.get_config_path())
    route_settings(data)
    plugins = home / "plugins"
    for name in DIGESTS:
        path = plugins / name
        if args.check or path.exists() or path.is_symlink():
            verify_tree(path, name)
    if not args.check:
        if config.is_managed():
            raise RuntimeError(config.format_managed_message("install SynthPulse plugins"))
        plugins.mkdir(exist_ok=True)
        if not (plugins / CANVAS).exists():
            install_canvas(home)
        if not (plugins / DELEGATION).exists():
            hermes("plugins", "install", "NousResearch/hermes-official-plugins#advanced-delegation",
                   "--ref", DELEGATION_REF, "--no-enable")
            verify_tree(plugins / DELEGATION, DELEGATION)
        for name in DIGESTS:
            if name not in data.get("plugins", {}).get("enabled", []):
                hermes("plugins", "enable", name)
    configure(args.check)


if __name__ == "__main__":
    main()
