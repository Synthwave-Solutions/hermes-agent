"""The cron preamble only promises automatic delivery when the job has a delivery target."""
import pytest

from cron.scheduler_prompt import _build_job_prompt, _cron_hint_for, _CRON_HINT

AUTO = "will be automatically delivered"
LOCAL = "NOT pushed to a messaging channel"


@pytest.mark.parametrize("deliver", [None, "", "local", ["local"]])
def test_local_jobs_are_told_to_send_it_themselves_when_asked(deliver):
    job = {"id": "j", "prompt": "Send the summary with whatsapp-self."}
    if deliver is not None:
        job["deliver"] = deliver
    prompt = _build_job_prompt(job)
    assert LOCAL in prompt and "MUST call that tool yourself" in prompt
    assert AUTO not in prompt and "do NOT use send_message" not in prompt
    assert "[SILENT]" in prompt and "RECURSION:" in prompt


@pytest.mark.parametrize("deliver", ["origin", "telegram", "telegram:123", "local,telegram"])
def test_delivering_jobs_keep_the_automatic_delivery_hint(deliver):
    hint = _cron_hint_for({"id": "j", "deliver": deliver})
    assert hint == _CRON_HINT
    assert AUTO in hint and LOCAL not in hint
