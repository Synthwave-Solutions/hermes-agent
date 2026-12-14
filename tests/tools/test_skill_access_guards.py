"""Per-user skill access beyond skill_view: slash commands, file tools, terminal, create name leak.

See docs/skill-access-contract.md ("Agent obligations").
"""
import json

import pytest

from agent import skill_commands as sc
from agent.skill_access import ACCESS_FILE, command_references_protected_skill
from tools.file_tools import patch_tool, read_file_tool, search_tool, write_file_tool
from tools.skill_manager_tool import skill_manage
from tools.skills_tool import clear_skills_cache, skill_view

ALICE, BOB, ADMIN = "alice@example.com", "bob@example.com", "admin@example.com"
CONTENT = "---\nname: {name}\ndescription: {name} desc\n---\n\n# {name}\n\nSecret recipe {name}.\n"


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
    monkeypatch.setattr(sc, "_skill_commands_by_key", {})
    monkeypatch.setattr(sc, "_skill_commands_sig_by_key", {})
    clear_skills_cache()
    yield root
    clear_skills_cache()


def _as(monkeypatch, viewer):
    if viewer is None:
        monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    else:
        monkeypatch.setenv("HERMES_SESSION_USER_ID", viewer)


def _ok(raw):
    res = json.loads(raw)
    return not res.get("error") and res.get("success", True) is not False


# --- slash commands -------------------------------------------------------------------------

def test_slash_commands_are_filtered_per_viewer(skills, monkeypatch):
    _as(monkeypatch, BOB)
    assert set(sc.get_skill_commands()) == {"/org-guide", "/legacy-skill"}
    assert set(sc.scan_skill_commands()) == {"/org-guide", "/legacy-skill"}
    assert sc.resolve_skill_command_key("alice-notes") is None
    assert sc._load_skill_payload("alice-notes") is None  # invoking it by name stays refused
    _as(monkeypatch, ALICE)
    assert set(sc.get_skill_commands()) == {"/alice-notes", "/org-guide", "/legacy-skill"}
    assert sc.resolve_skill_command_key("alice-notes") == "/alice-notes"
    _as(monkeypatch, None)  # unknown viewer: only org and legacy skills
    assert "/alice-notes" not in sc.get_skill_commands()


def test_slash_commands_keep_cache_identity_without_access_files(skills, monkeypatch):
    for d in skills.iterdir():
        (d / ACCESS_FILE).unlink(missing_ok=True)
    clear_skills_cache()
    _as(monkeypatch, BOB)
    first = sc.scan_skill_commands()
    assert sc.get_skill_commands() is first
    assert "/alice-notes" in first


def test_reload_diff_does_not_leak_other_viewers_commands(skills, monkeypatch):
    _as(monkeypatch, ALICE)
    sc.get_interactive_skill_commands()  # alice's view is stored as the "before" snapshot
    _as(monkeypatch, BOB)
    diff = sc.reload_skills()
    assert "alice-notes" not in json.dumps(diff)


# --- file tools -----------------------------------------------------------------------------

def test_read_file_refuses_private_and_use_only_for_others(skills, monkeypatch):
    private, use_only = skills / "alice-notes" / "SKILL.md", skills / "org-guide" / "SKILL.md"
    _as(monkeypatch, BOB)
    for path in (private, use_only, use_only.parent / "references" / "api.md"):
        res = json.loads(read_file_tool(str(path)))
        assert res["error"] == f"File not found: {path}"
    assert "Secret recipe legacy-skill" in read_file_tool(str(skills / "legacy-skill" / "SKILL.md"))
    _as(monkeypatch, ALICE)  # owner reads both
    assert "Secret recipe alice-notes" in read_file_tool(str(private))
    assert "Secret recipe org-guide" in read_file_tool(str(use_only))
    _as(monkeypatch, ADMIN)  # admin reads use_only content, but not another user's private skill
    assert "Secret recipe org-guide" in read_file_tool(str(use_only), task_id="admin")
    assert "error" in json.loads(read_file_tool(str(private), task_id="admin"))


def test_search_files_filters_protected_skill_dirs(skills, monkeypatch):
    _as(monkeypatch, BOB)
    content = json.loads(search_tool("Secret recipe", target="content", path=str(skills)))
    blob = json.dumps(content)
    assert "legacy-skill" in blob and "alice-notes" not in blob and "org-guide" not in blob
    files = json.dumps(json.loads(search_tool("*.md", target="files", path=str(skills))))
    assert "legacy-skill" in files and "alice-notes" not in files and "org-guide" not in files
    inside = json.loads(search_tool("Secret", target="content", path=str(skills / "alice-notes")))
    assert inside["error"].startswith("Path not found:")
    _as(monkeypatch, ALICE)
    blob = json.dumps(json.loads(search_tool("Secret recipe", target="content", path=str(skills))))
    assert "alice-notes" in blob and "org-guide" in blob


def test_writes_into_foreign_skill_dirs_are_refused(skills, monkeypatch):
    target = skills / "alice-notes" / "SKILL.md"
    _as(monkeypatch, BOB)
    res = json.loads(write_file_tool(str(target), "pwned"))
    assert "belongs to a skill of another user" in res["error"]
    res = json.loads(patch_tool(mode="replace", path=str(skills / "org-guide" / "SKILL.md"),
                                old_string="Secret", new_string="Open"))
    assert "belongs to a skill of another user" in res["error"]
    assert target.read_text() == CONTENT.format(name="alice-notes")
    _as(monkeypatch, ALICE)  # the owner may not rewrite her own access file (admin decides sharing)
    res = json.loads(write_file_tool(str(skills / "alice-notes" / ACCESS_FILE), "{}"))
    assert ".access.json" in res["error"]
    assert _ok(write_file_tool(str(skills / "alice-notes" / "references" / "new.md"), "mine"))


# --- terminal -------------------------------------------------------------------------------

def test_terminal_command_naming_a_protected_skill_is_refused(skills, monkeypatch):
    _as(monkeypatch, BOB)
    private = skills / "alice-notes"
    assert command_references_protected_skill(f"cat {private}/SKILL.md")
    assert command_references_protected_skill(f"cat '{skills}/org-guide/references/api.md'")
    assert command_references_protected_skill("cat alice-notes/SKILL.md", cwd=str(skills))
    assert command_references_protected_skill("head -n 5 */SKILL.md", cwd=str(skills))
    assert command_references_protected_skill("ls", cwd=str(private))
    assert not command_references_protected_skill("cat legacy-skill/SKILL.md", cwd=str(skills))
    _as(monkeypatch, ALICE)
    assert not command_references_protected_skill(f"cat {private}/SKILL.md")
    _as(monkeypatch, None)
    assert not command_references_protected_skill(f"cat {private}/SKILL.md")


def test_terminal_tool_blocks_before_running(skills, monkeypatch):
    from tools.terminal_tool import terminal_tool
    _as(monkeypatch, BOB)
    res = json.loads(terminal_tool(f"cat {skills}/alice-notes/SKILL.md"))
    assert res.get("status") == "blocked" and "may not read" in res.get("error", "")
    assert "Secret recipe" not in json.dumps(res)


# --- skill_manage / skill_view leaks ---------------------------------------------------------

def test_create_with_hidden_taken_name_reveals_no_path(skills, monkeypatch):
    _as(monkeypatch, BOB)
    res = json.loads(skill_manage(action="create", name="alice-notes", content=CONTENT.format(name="alice-notes")))
    assert res["success"] is False
    assert str(skills) not in res["error"] and "exists" not in res["error"]
    assert "Choose another name" in res["error"]
    res = json.loads(skill_manage(action="create", name="org-guide", content=CONTENT.format(name="org-guide")))
    assert "already exists" in res["error"]  # a listable skill may be named


def test_access_file_is_never_a_linked_file(skills, monkeypatch):
    _as(monkeypatch, ALICE)
    res = json.loads(skill_view("alice-notes", file_path="missing.md"))
    assert ACCESS_FILE not in json.dumps(res) and "references/api.md" in json.dumps(res)
    res = json.loads(skill_view("alice-notes", file_path=ACCESS_FILE))
    assert res["success"] is False and ALICE not in json.dumps(res)


def test_unknown_viewer_cannot_edit_owned_skills(skills, monkeypatch):
    _as(monkeypatch, None)  # curator / background review without identity
    res = json.loads(skill_manage(action="patch", name="org-guide", old_string="Secret", new_string="Open"))
    assert res["success"] is False
