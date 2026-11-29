"""Classifier is skipped for scripted runs and never blocks a continuing chat."""

import time

from tests.agent.test_model_tiering import call, decision, setup


def _next_turn(messages, text):
    messages += [
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": text},
    ]


def test_scripted_platforms_skip_the_classifier():
    a = setup([decision()], platform="cron")
    assert call(a)["model"] == "synthwave-auto"
    assert a.client.calls == []


def test_reuse_takes_fast_refresh_and_skips_tool_reassessment():
    a = setup([decision(), decision("large", "high")])
    a._semantic_routing_config.update(reuse_previous=True, reuse_wait=1)
    m = [{"role": "user", "content": "one"}]
    assert call(a, messages=m)["model"] == "small-model"
    _next_turn(m, "two")
    assert call(a, messages=m)["model"] == "large-model"
    m.append({"role": "tool", "content": "x"})
    assert call(a, messages=m)["model"] == "large-model"
    assert len(a.client.calls) == 2


def test_slow_classifier_does_not_block_and_late_result_is_used():
    a = setup([decision("large", "high"), decision("large", "xhigh")])
    a._semantic_routing_config.update(reuse_previous=True, reuse_wait=0.1)
    m = [{"role": "user", "content": "one"}]
    assert call(a, messages=m)["extra_body"]["reasoning"]["effort"] == "high"
    inner = a.client.create

    def slow(**kw):
        time.sleep(0.5)
        return inner(**kw)

    a.client.chat.completions = type("C", (), {"create": staticmethod(slow)})()
    _next_turn(m, "two")
    start = time.monotonic()
    assert call(a, messages=m)["extra_body"]["reasoning"]["effort"] == "high"
    assert time.monotonic() - start < 0.4
    time.sleep(0.6)
    m.append({"role": "tool", "content": "x"})
    assert call(a, messages=m)["extra_body"]["reasoning"]["effort"] == "xhigh"


def test_failed_refresh_keeps_previous_route():
    a = setup([decision("large", "high"), TimeoutError()])
    a._semantic_routing_config.update(reuse_previous=True, reuse_wait=1)
    m = [{"role": "user", "content": "one"}]
    assert call(a, messages=m)["model"] == "large-model"
    _next_turn(m, "two")
    assert call(a, messages=m)["model"] == "large-model"


def test_lightest_route_is_not_carried_over_blind():
    a = setup([decision(), TimeoutError()])
    a._semantic_routing_config.update(reuse_previous=True, reuse_wait=1)
    m = [{"role": "user", "content": "one"}]
    assert call(a, messages=m)["model"] == "small-model"
    _next_turn(m, "a hard question")
    assert call(a, messages=m)["model"] == "synthwave-auto"
    m.append({"role": "tool", "content": "x"})
    assert call(a, messages=m)["model"] == "synthwave-auto"


def test_explicit_model_request_skips_reuse():
    from agent.semantic_model_routing import _names_a_model

    assert _names_a_model([], "Doe dit met Gemini graag", {})
    assert _names_a_model([], "gebruik opus voor deze analyse", {})
    assert _names_a_model([{"role": "user", "content": "kan Astra 6.2 dit bewijzen?"}], None, {})
    assert not _names_a_model([], "maak een design voor de landingspagina", {"design": {}})
    assert not _names_a_model([], "wat is de algemene stand van zaken", {"general": {}})


def test_route_that_cannot_hold_the_conversation_is_dropped(monkeypatch):
    import agent.semantic_model_routing as r

    monkeypatch.setattr(r, "_candidate_context_length", lambda agent, model: 272000)
    small = {"model": "synthpulse-haiku", "candidate": "haiku", "effort": "low"}
    assert r._fitting(object(), dict(small), {"context_tokens_estimate": 100000}) == small
    assert r._fitting(object(), dict(small), {"context_tokens_estimate": 400000}) is None
    monkeypatch.setattr(r, "_candidate_context_length", lambda agent, model: None)
    assert r._fitting(object(), dict(small), {"context_tokens_estimate": 900000}) == small
