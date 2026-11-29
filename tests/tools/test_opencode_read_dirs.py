"""Explicit external inputs retain the caller's read boundary and write isolation."""
from fnmatch import fnmatchcase
from types import SimpleNamespace
import pytest
from tools import opencode_tool as tool


def decision(config, action, resource):
    answer = None
    for rule in config['permissions']:
        if fnmatchcase(action, rule['action']) and fnmatchcase(resource, rule['resource']):
            answer = rule['effect']
    return answer


def test_scoped_external_sources_preserve_denies():
    cfg = tool.opencode_config(['/approved/private/*'], read_dirs=['/approved'])
    assert decision(cfg, 'external_directory', '/approved/logo.png') == 'allow'
    assert decision(cfg, 'external_directory', '/other/logo.png') == 'deny'
    assert decision(cfg, 'external_directory', '/approved-other/logo.png') == 'deny'
    assert decision(cfg, 'edit', '/approved/logo.png') == 'deny'
    assert decision(cfg, 'read', '/approved/private/secret') == 'deny'
    assert decision(cfg, 'read', '/approved/logo.png') == 'allow'


def test_default_still_denies_external():
    assert decision(tool.opencode_config([]), 'external_directory', '/approved/file') == 'deny'


@pytest.mark.parametrize('value', [['/'], ['relative'], ['/tmp/*'], 'not-list'])
def test_invalid_source_refused(value):
    with pytest.raises(ValueError):
        tool.validate_read_dirs(value, None)


def test_folderguard_refusal_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, 'check_folderguard', lambda path, mode: 'Denied')
    with pytest.raises(ValueError, match='Denied'):
        tool.validate_read_dirs([str(tmp_path)], None)


def test_governance_refusal_preserved(tmp_path, monkeypatch):
    from hermes_cli.dashboard_governance import tool_policy
    monkeypatch.setattr(tool, 'check_folderguard', lambda path, mode: None)
    monkeypatch.setattr(tool_policy, 'decide_tool_argument_access', lambda *a: SimpleNamespace(allowed=False))
    with pytest.raises(ValueError, match='outside'):
        tool.validate_read_dirs([str(tmp_path)], object())


def test_canonical_source_checked(tmp_path, monkeypatch):
    seen = []
    source = tmp_path / 'source'
    source.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(source)
    monkeypatch.setattr(tool, 'check_folderguard', lambda path, mode: seen.append((path, mode)))
    assert tool.validate_read_dirs([str(alias)], None) == [str(source)]
    assert seen == [(str(source), 'read')]


def test_nested_repo_worktree_stays_within_authorized_workdir():
    cfg = tool.opencode_config(['**/.ssh/**'], workdir='/clients/addcontract')
    for path in ['/clients/addcontract', '/clients/addcontract/wt-kanban/*',
                 '/clients/addcontract/leadgen-kanban/*']:
        assert decision(cfg, 'external_directory', path) == 'allow'
    for path in ['/clients/other/*', '/clients/addcontract-other/*',
                 '/clients/addcontract/.ssh/id_rsa']:
        assert decision(cfg, 'external_directory', path) == 'deny'
    assert decision(cfg, 'read', '/clients/addcontract/.ssh/id_rsa') == 'deny'
    assert decision(cfg, 'shell', 'cat /clients/addcontract/.ssh/id_rsa') == 'deny'
    assert decision(tool.opencode_config([], workdir='/'), 'external_directory', '/other/*') == 'deny'


def test_continuation_runner_scopes_legacy_config(tmp_path):
    import json
    from tools import opencode_task_runner as runner
    root = tmp_path / 'project'
    root.mkdir()
    legacy = tool.opencode_config(['**/.ssh/**'])
    job = {'home':str(tmp_path), 'workdir':str(root), 'opencode_config':legacy}
    config = json.loads(runner.sandbox_env(job, tmp_path / 'run', '')['OPENCODE_CONFIG_CONTENT'])
    assert decision(config, 'external_directory', str(root / 'wt-one') + '/*') == 'allow'
    assert decision(config, 'external_directory', str(tmp_path / 'other') + '/*') == 'deny'
    assert decision(config, 'external_directory', str(root / '.ssh/id_rsa')) == 'deny'
    assert decision(legacy, 'external_directory', str(root / 'wt-one') + '/*') == 'deny'
