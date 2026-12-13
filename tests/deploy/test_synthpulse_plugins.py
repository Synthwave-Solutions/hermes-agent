"""Profile-local deployment contracts for the SynthPulse plugin pair."""

from copy import deepcopy

import pytest

from deploy.synthpulse_plugins.install import CANVAS, route_settings, verify_tree


@pytest.fixture
def profile():
    return {
        "model": {
            "provider": "custom:omniroute",
            "routing": {"candidates": {
                "general": {"model": "synthwave-auto", "description": "Choose automatically."},
                "review": {"model": "review-model", "description": "Check work.", "api_key": "private"},
            }},
        },
        "delegation": {"model": "synthwave-auto", "max_concurrent_children": 3},
    }


def test_routes_copy_only_public_fields_and_keep_the_same_default(profile):
    original = deepcopy(profile)
    routes = route_settings(profile)
    assert profile == original
    assert routes["default"] == "general"
    assert routes["options"] == [
        dict(name="general", model="synthwave-auto", description="Choose automatically.", provider="custom:omniroute"),
        dict(name="review", model="review-model", description="Check work.", provider="custom:omniroute"),
    ]
    profile["delegation"].update(backend="model_map", backends={"model_map": routes})
    assert route_settings(profile) == routes


@pytest.mark.parametrize("existing", [
    {"backend": "profile_routes"},
    {"provider": "another-service"},
    {"backends": {"model_map": {"options": [{"name": "local"}]}}},
])
def test_conflicting_settings_are_preserved(profile, existing):
    profile["delegation"].update(existing)
    before = deepcopy(profile)
    with pytest.raises(ValueError):
        route_settings(profile)
    assert profile == before


def test_unknown_plugin_tree_is_left_alone(tmp_path):
    plugin = tmp_path / CANVAS
    plugin.mkdir()
    manifest = plugin / "plugin.yaml"
    manifest.write_text("version: locally-modified", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected"):
        verify_tree(plugin, CANVAS)
    assert manifest.read_text(encoding="utf-8") == "version: locally-modified"
