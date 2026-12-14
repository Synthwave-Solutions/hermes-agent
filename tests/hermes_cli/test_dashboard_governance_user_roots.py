"""{user}/{user_local} placeholders in governance roots.

One role serves every partner on a shared profile; a root such as
``/workspace/partners/{user}`` gives each of them their own folder. Mirrors
the hermes-webui tests (tests/test_governance_user_roots.py): the expansion
contract is identical in both apps (docs/governance-user-roots.md).
"""
from __future__ import annotations

from hermes_cli.dashboard_governance.loader import parse_governance_policy
from hermes_cli.dashboard_governance.models import (
    UNRESOLVED_USER_ROOT,
    GovernanceSubject,
    GrantSet,
    expand_user_placeholders,
    user_placeholder_values,
)
from hermes_cli.dashboard_governance.resolver import resolve_effective_access
from hermes_cli.dashboard_governance.tool_policy import decide_tool_argument_access


def _policy(root, *, user_entry=None):
    return parse_governance_policy({
        "version": 1,
        "mode": "enforce",
        "default_effect": "deny",
        "bootstrap_admins": ["owner@example.com"],
        "roles": {
            "consultant": {"grants": {
                "permissions": ["chat:use"],
                "files": {
                    "read_roots": [f"{root}/partners/{{user}}", f"{root}/shared"],
                    "write_roots": [f"{root}/partners/{{user}}"],
                    "denied_globs": [f"{root}/partners/{{user_local}}-private/**"],
                },
                "cli": {"workdir_roots": [f"{root}/partners/{{user}}"]},
                "workspaces": [f"{root}/partners/{{user}}"],
            }},
        },
        "users": {"Ann@Example.com": user_entry or {"roles": ["consultant"]},
                  "bob@example.com": {"roles": ["consultant"]}},
    })


def _access(policy, email, roles=()):
    return resolve_effective_access(policy, GovernanceSubject(email=email, roles=tuple(roles)))


def test_placeholder_values_are_lowercase_and_reject_unsafe_subjects():
    assert user_placeholder_values(" Ann@Example.COM ") == {"{user}": "ann@example.com", "{user_local}": "ann"}
    for bad in ("", "ann", "../x@example.com", "..@example.com", "a/b@example.com", "ann@..", "a b@x.nl"):
        assert user_placeholder_values(bad) == {}, bad


def test_each_subject_gets_its_own_folder(tmp_path):
    policy = _policy(tmp_path)
    ann, bob = _access(policy, "ann@example.com"), _access(policy, "bob@example.com")
    assert ann.grants.file_write_roots == frozenset({f"{tmp_path}/partners/ann@example.com"})
    assert f"{tmp_path}/shared" in ann.grants.file_read_roots
    assert bob.grants.file_read_roots == frozenset({f"{tmp_path}/partners/bob@example.com", f"{tmp_path}/shared"})
    assert ann.grants.cli_workdir_roots == frozenset({f"{tmp_path}/partners/ann@example.com"})
    assert ann.grants.workspaces == frozenset({f"{tmp_path}/partners/ann@example.com"})
    assert f"{tmp_path}/partners/ann-private/**" in ann.grants.file_denied_globs


def test_file_tools_keep_partners_out_of_each_others_folder(tmp_path):
    policy = _policy(tmp_path)
    ann = _access(policy, "ann@example.com")
    own = f"{tmp_path}/partners/ann@example.com/notes.md"
    other = f"{tmp_path}/partners/bob@example.com/notes.md"
    assert decide_tool_argument_access(ann, "write_file", {"path": own}).allowed
    assert decide_tool_argument_access(ann, "read_file", {"path": own}).allowed
    assert not decide_tool_argument_access(ann, "read_file", {"path": other}).allowed
    assert not decide_tool_argument_access(ann, "write_file", {"path": other}).allowed
    assert not decide_tool_argument_access(ann, "read_file", {"path": f"{tmp_path}/partners/ann@example.com/../bob@example.com/x"}).allowed
    assert decide_tool_argument_access(ann, "read_file", {"path": f"{tmp_path}/shared/a.md"}).allowed


def test_unknown_subject_fails_closed(tmp_path):
    # Role granted through the subject (SSO), no usable e-mail: the folder
    # root disappears and the emptied write dimension does not turn into
    # "unrestricted"; deny globs widen instead of vanishing.
    policy = _policy(tmp_path)
    nobody = _access(policy, "", roles=["consultant"])
    assert nobody.grants.file_write_roots == frozenset({UNRESOLVED_USER_ROOT})
    assert nobody.grants.file_read_roots == frozenset({f"{tmp_path}/shared", UNRESOLVED_USER_ROOT})
    assert f"{tmp_path}/partners/*-private/**" in nobody.grants.file_denied_globs
    for path in (f"{tmp_path}/partners/ann@example.com/a", f"{tmp_path}/partners/{{user}}/a", f"{tmp_path}/elsewhere"):
        assert not decide_tool_argument_access(nobody, "write_file", {"path": path}).allowed, path
    assert not decide_tool_argument_access(nobody, "read_file", {"path": f"{tmp_path}/partners/bob@example.com/a"}).allowed


def test_whitelist_user_grants_and_deny_are_expanded_before_intersection(tmp_path):
    policy = _policy(tmp_path, user_entry={
        "roles": ["consultant"], "access_mode": "whitelist", "access_level": "user",
        "grants": {"permissions": ["chat:use"], "files": {"read_roots": [f"{tmp_path}/partners/{{user}}/projects"],
                                                          "write_roots": [f"{tmp_path}/partners/{{user}}/projects"]}},
        "deny": {"files": {"write_roots": [f"{tmp_path}/partners/{{user}}/projects/archive"]}},
    })
    ann = _access(policy, "ann@example.com")
    base = f"{tmp_path}/partners/ann@example.com/projects"
    assert ann.grants.file_write_roots == frozenset({base})
    assert ann.deny.file_write_roots == frozenset({f"{base}/archive"})
    assert decide_tool_argument_access(ann, "write_file", {"path": f"{base}/a.md"}).allowed
    assert not decide_tool_argument_access(ann, "write_file", {"path": f"{base}/archive/a.md"}).allowed
    assert not decide_tool_argument_access(ann, "write_file", {"path": f"{tmp_path}/partners/bob@example.com/projects/a.md"}).allowed


def test_deny_set_widens_for_unknown_subject_and_plain_sets_are_untouched():
    deny = GrantSet(file_read_roots=frozenset({"/w/{user}/x"}))
    assert expand_user_placeholders(deny, "", deny=True).file_read_roots == frozenset({"/w/*/x"})
    plain = GrantSet(file_read_roots=frozenset({"/w"}))
    assert expand_user_placeholders(plain, "ann@example.com") is plain
