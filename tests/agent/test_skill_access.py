"""Per-user skill access (docs/skill-access-contract.md): rules, viewer identity, skill index."""
import json

import pytest

from agent.prompt_builder import build_skills_system_prompt, clear_skills_system_prompt_cache
from agent.skill_access import (
    ACCESS_FILE, current_viewer_email, may_list, may_read, read_access, viewer_is_admin, write_access_if_absent)
from hermes_cli.dashboard_governance.context import DashboardGovernanceContext, governance_context
from hermes_cli.dashboard_governance.models import EffectiveAccess, GovernanceSubject

ALICE, BOB, ADMIN = "alice@example.com", "bob@example.com", "admin@example.com"


def _skill(root, name, access=None):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} desc\n---\nBody of {name}.\n")
    if access is not None:
        (d / ACCESS_FILE).write_text(json.dumps({"version": 1, **access}))
    return d


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    skills = tmp_path / "skills"
    _skill(skills, "alice-notes", {"owner_email": ALICE, "visibility": "private"})
    _skill(skills, "alice-draft", {"owner_email": ALICE, "visibility": "share_requested"})
    _skill(skills, "bob-notes", {"owner_email": BOB, "visibility": "private"})
    _skill(skills, "org-guide", {"owner_email": ADMIN, "visibility": "org", "content": "use_only"})
    _skill(skills, "legacy-skill")
    clear_skills_system_prompt_cache(clear_snapshot=True)
    yield tmp_path
    clear_skills_system_prompt_cache(clear_snapshot=True)


def _index_as(monkeypatch, viewer):
    if viewer:
        monkeypatch.setenv("HERMES_SESSION_USER_ID", viewer)
    else:
        monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    return build_skills_system_prompt()


def test_rules():
    private = {"owner_email": ALICE, "visibility": "private"}
    use_only = {"owner_email": ADMIN, "visibility": "org", "content": "use_only"}
    assert may_list(None, None) and may_read(None, None)
    assert may_list(private, ALICE) and not may_list(private, BOB) and not may_list(private, None)
    assert not may_list(private, ADMIN, True)  # admins do not see other users' private skills here
    assert may_list(use_only, BOB) and not may_read(use_only, BOB, False)
    assert may_read(use_only, ADMIN, True) and may_read(use_only, ADMIN, False)  # owner
    assert may_read({**use_only, "owner_email": ALICE}, ADMIN, True)
    assert may_read({"visibility": "org"}, None)  # content defaults to visible
    assert not may_list({}, ALICE)  # malformed file fails closed


def test_read_and_write_access(tmp_path):
    tmp_path = tmp_path / "skill"
    tmp_path.mkdir()
    assert read_access(tmp_path) is None
    (tmp_path / ACCESS_FILE).write_text("{not json")
    assert read_access(tmp_path) == {}
    (tmp_path / ACCESS_FILE).unlink()
    assert write_access_if_absent(tmp_path, "Alice@Example.com") is True
    data = read_access(tmp_path)
    assert (data["owner_email"], data["visibility"], data["content"]) == (ALICE, "private", "visible")
    assert write_access_if_absent(tmp_path, BOB) is False  # never overwrites
    assert read_access(tmp_path)["owner_email"] == ALICE
    assert [p.name for p in tmp_path.iterdir()] == [ACCESS_FILE]  # no temp file left behind


def test_viewer_identity_order(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    assert current_viewer_email() is None
    monkeypatch.setenv("HERMES_SESSION_USER_ID", "12345")
    assert current_viewer_email() is None
    (tmp_path / "users.json").write_text(json.dumps({"12345": "Bob@Example.com"}))
    (tmp_path / "config.yaml").write_text("skills:\n  user_map_file: users.json\n")
    assert current_viewer_email() == BOB
    monkeypatch.setenv("HERMES_SESSION_USER_ID", ALICE)
    assert current_viewer_email() == ALICE
    subject = GovernanceSubject(email=ADMIN)
    with governance_context(DashboardGovernanceContext(subject=subject, access=EffectiveAccess(subject=subject, mode="enforce"))):
        assert current_viewer_email() == ADMIN


def test_viewer_is_admin(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert viewer_is_admin(ADMIN) is False
    (tmp_path / "dashboard-governance.yaml").write_text(f"mode: enforce\nbootstrap_admins: [{ADMIN}]\n")
    assert viewer_is_admin(ADMIN) and not viewer_is_admin(ALICE) and not viewer_is_admin(None)
    (tmp_path / "dashboard-governance.yaml").write_text("mode: [broken\n")
    assert viewer_is_admin(ADMIN) is False


def test_index_shows_own_org_and_legacy_only(home, monkeypatch):
    alice = _index_as(monkeypatch, ALICE)
    assert all(n in alice for n in ("alice-notes", "alice-draft", "org-guide", "legacy-skill"))
    assert "bob-notes" not in alice
    bob = _index_as(monkeypatch, BOB)
    assert all(n in bob for n in ("bob-notes", "org-guide", "legacy-skill"))
    assert "alice-notes" not in bob and "alice-draft" not in bob
    unknown = _index_as(monkeypatch, None)
    assert "org-guide" in unknown and "legacy-skill" in unknown
    assert not any(n in unknown for n in ("alice-notes", "alice-draft", "bob-notes"))


def test_index_cache_never_crosses_viewers(home, monkeypatch):
    """Built as alice first (warm LRU and disk snapshot), bob must not get alice's skills."""
    assert "alice-notes" in _index_as(monkeypatch, ALICE)
    assert "alice-notes" not in _index_as(monkeypatch, BOB)
    clear_skills_system_prompt_cache()  # disk snapshot path, LRU empty
    assert "alice-notes" not in _index_as(monkeypatch, BOB)
    assert "alice-notes" in _index_as(monkeypatch, ALICE)


def test_index_sees_access_change_without_skill_md_change(home, monkeypatch):
    assert "alice-notes" not in _index_as(monkeypatch, BOB)
    access = home / "skills" / "alice-notes" / ACCESS_FILE
    access.write_text(json.dumps({"version": 1, "owner_email": ALICE, "visibility": "org"}))
    assert "alice-notes" in _index_as(monkeypatch, BOB)


def test_viewer_from_messaging_session_key(monkeypatch, tmp_path):
    """The API route only carries the session key (X-Hermes-Session-Key); a mapped
    number or an owui:<email> key identifies the person, anything else stays unknown."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    monkeypatch.setenv("HERMES_SESSION_KEY", "whatsapp:31612345678")
    assert current_viewer_email() is None, "unmapped number stays unknown"
    (tmp_path / "users.json").write_text(json.dumps({"31612345678": "Bob@Example.com"}))
    (tmp_path / "config.yaml").write_text("skills:\n  user_map_file: users.json\n")
    assert current_viewer_email() == BOB
    monkeypatch.setenv("HERMES_SESSION_KEY", "whatsapp:+31612345678")
    assert current_viewer_email() == BOB
    monkeypatch.setenv("HERMES_SESSION_KEY", "whatsapp:31699999999")
    assert current_viewer_email() is None
    monkeypatch.setenv("HERMES_SESSION_KEY", "owui:Alice@Example.com")
    assert current_viewer_email() == ALICE
    monkeypatch.setenv("HERMES_SESSION_KEY", "3f9a1c2b7d4e")  # a plain web session id
    assert current_viewer_email() is None
    monkeypatch.setenv("HERMES_SESSION_KEY", "whatsapp:31612345678")
    monkeypatch.setenv("HERMES_SESSION_USER_ID", ALICE)
    assert current_viewer_email() == ALICE, "an explicit user id wins over the key"


def test_whatsapp_partner_index_shows_own_private_skills(home, monkeypatch):
    (home / "users.json").write_text(json.dumps({"31612345678": BOB}))
    (home / "config.yaml").write_text("skills:\n  user_map_file: users.json\n")
    monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    monkeypatch.setenv("HERMES_SESSION_KEY", "whatsapp:31612345678")
    index = build_skills_system_prompt()
    assert "bob-notes" in index and "alice-notes" not in index and "org-guide" in index
