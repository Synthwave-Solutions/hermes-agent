"""skill_view / skills_list / skill_manage honor per-user .access.json (docs/skill-access-contract.md)."""
import json

import pytest

from agent.skill_access import ACCESS_FILE, CONFIDENTIAL_NOTICE, read_access
from tools.skill_manager_tool import skill_manage
from tools.skills_tool import clear_skills_cache, skill_view, skills_list

ALICE, BOB, ADMIN = "alice@example.com", "bob@example.com", "admin@example.com"
CONTENT = "---\nname: {name}\ndescription: {name} desc\n---\n\n# {name}\n\nDo the thing.\n"


def _skill(root, name, access=None):
    d = root / name
    (d / "references").mkdir(parents=True)
    (d / "SKILL.md").write_text(CONTENT.format(name=name))
    (d / "references" / "api.md").write_text(f"Reference for {name}.\n")
    if access is not None:
        (d / ACCESS_FILE).write_text(json.dumps({"version": 1, **access}))
    return d


@pytest.fixture
def skills(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "dashboard-governance.yaml").write_text(f"mode: enforce\nbootstrap_admins: [{ADMIN}]\n")
    root = tmp_path / "skills"
    _skill(root, "alice-notes", {"owner_email": ALICE, "visibility": "private"})
    _skill(root, "org-guide", {"owner_email": ALICE, "visibility": "org", "content": "use_only"})
    _skill(root, "legacy-skill")
    clear_skills_cache()
    yield root
    clear_skills_cache()


def _as(monkeypatch, viewer):
    monkeypatch.setenv("HERMES_SESSION_USER_ID", viewer)


def _view(name, **kw):
    return json.loads(skill_view(name, **kw))


def test_private_skill_is_not_found_for_others(skills, monkeypatch):
    _as(monkeypatch, BOB)
    hidden, missing = _view("alice-notes"), _view("no-such-skill")
    assert hidden["success"] is False and hidden["error"] == "Skill 'alice-notes' not found."
    assert hidden["error"].replace("alice-notes", "x") == missing["error"].replace("no-such-skill", "x")
    assert "alice-notes" not in missing["available_skills"]
    names = {s["name"] for s in json.loads(skills_list())["skills"]}
    assert names == {"org-guide", "legacy-skill"}
    _as(monkeypatch, ALICE)
    assert _view("alice-notes")["success"] is True
    assert {s["name"] for s in json.loads(skills_list())["skills"]} == {"alice-notes", "org-guide", "legacy-skill"}


def test_use_only_skill_gets_notice_for_non_owner(skills, monkeypatch):
    _as(monkeypatch, BOB)
    res = _view("org-guide")
    assert res["success"] is True and res["content"].startswith(CONFIDENTIAL_NOTICE)
    assert "Do the thing." in res["content"]  # still usable
    ref = _view("org-guide", file_path="references/api.md")
    assert ref["content"].startswith(CONFIDENTIAL_NOTICE)
    for viewer in (ALICE, ADMIN):  # owner and admin read it raw
        _as(monkeypatch, viewer)
        assert _view("org-guide")["content"].startswith("---\nname: org-guide")
        assert _view("org-guide", file_path="references/api.md")["content"] == "Reference for org-guide.\n"
    assert not _view("legacy-skill")["content"].startswith(CONFIDENTIAL_NOTICE)


def test_create_writes_owner_access_file(skills, monkeypatch):
    _as(monkeypatch, BOB)
    res = json.loads(skill_manage(action="create", name="bob-new", content=CONTENT.format(name="bob-new")))
    assert res["success"] is True, res
    access = read_access(skills / "bob-new")
    assert (access["owner_email"], access["visibility"], access["content"]) == (BOB, "private", "visible")


def test_create_without_viewer_writes_no_access_file(skills, monkeypatch):
    monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    res = json.loads(skill_manage(action="create", name="anon-new", content=CONTENT.format(name="anon-new")))
    assert res["success"] is True and read_access(skills / "anon-new") is None


def test_only_owner_or_admin_may_modify(skills, monkeypatch):
    _as(monkeypatch, BOB)
    patch = dict(action="patch", old_string="Do the thing.", new_string="Do another thing.")
    for name in ("alice-notes", "org-guide"):
        assert json.loads(skill_manage(name=name, **patch))["success"] is False
        deleted = json.loads(skill_manage(action="delete", name=name))
        assert deleted["success"] is False and ("not found" in deleted["error"] or "owner" in deleted["error"])
        assert json.loads(skill_manage(action="write_file", name=name, file_path="references/x.md",
                                       file_content="x"))["success"] is False
    assert (skills / "alice-notes" / "SKILL.md").read_text() == CONTENT.format(name="alice-notes")
    assert not (skills / "org-guide" / "references" / "x.md").exists()
    assert json.loads(skill_manage(name="legacy-skill", **patch))["success"] is True  # no file: unchanged
    _as(monkeypatch, ALICE)
    assert json.loads(skill_manage(name="alice-notes", **patch))["success"] is True
    _as(monkeypatch, ADMIN)
    assert json.loads(skill_manage(name="org-guide", **patch))["success"] is True
