"""A cron run binds its owner (not its origin) as HERMES_SESSION_USER_ID."""
import contextvars

import pytest


def _bound_user(job):
    from cron.scheduler import _CronRunScope
    from gateway.session_context import get_session_env

    def run():
        scope = _CronRunScope(job, job.get("id", "job1"), "exec1")
        try:
            return get_session_env("HERMES_SESSION_USER_ID", "<unset>")
        finally:
            scope.exit()

    return contextvars.copy_context().run(run)


def test_owner_email_is_the_session_user(monkeypatch):
    monkeypatch.delenv("HERMES_SESSION_USER_ID", raising=False)
    job = {"id": "job1", "owner_email": " Alice@Example.TEST ",
           "origin": {"platform": "telegram", "chat_id": "42", "user_id": "tg-999"}}
    assert _bound_user(job) == "alice@example.test"


@pytest.mark.parametrize("owner", [None, "", "   "])
def test_ownerless_job_binds_no_user_and_ignores_the_origin(monkeypatch, owner):
    monkeypatch.setenv("HERMES_SESSION_USER_ID", "ambient@example.test")
    job = {"id": "job1", "owner_email": owner,
           "origin": {"platform": "telegram", "chat_id": "42", "user_id": "tg-999"}}
    # The ContextVar is bound (to ""), so neither the origin nor the ambient env leaks in.
    assert _bound_user(job) == ""
