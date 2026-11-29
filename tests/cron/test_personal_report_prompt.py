import pytest

from cron.scheduler_prompt import _build_job_prompt


@pytest.mark.parametrize("fields,brief,prepare", [
    ({"origin": {"platform": "webui"}}, True, False),
    ({"owner_email": "owner@example.test", "notify": {"delivery": "all"}}, True, False),
    ({"managed_by": "scout"}, True, True),
    ({"origin": {"platform": "telegram"}}, False, False),
])
def test_personal_report_guidance_preserves_job_contract(fields, brief, prepare):
    instruction = 'Return exactly {"count": 2} when successful.'
    prompt = _build_job_prompt({**fields, "id": "fixture", "prompt": instruction})
    assert prompt.endswith(instruction)
    assert "[SILENT]" in prompt
    assert ("short executive brief" in prompt) == brief
    assert ("Include the actual draft" in prompt) == prepare
