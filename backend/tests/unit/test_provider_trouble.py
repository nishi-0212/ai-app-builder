"""A failing AI service is skipped quickly: whole-service pauses, pauses that survive a restart, and clear reasons."""

from __future__ import annotations

import json

import pytest

from app.services.llm.base_provider import ChatMessage, CompletionRequest
from app.services.llm.gemini_provider import _quota_detail
from tests.conftest import build_manager, make_settings
from tests.fakes import error_response

REQ = CompletionRequest(messages=[ChatMessage(role="user", content="hi")], max_output_tokens=50)
DAILY = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                   "message": "You exceeded your current quota, please check your plan and billing details. "
                              "For more information on this error, head to: https://ai.google.dev/rate-limits.",
                   "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                                                "quotaValue": "20"}]},
                               {"retryDelay": "71634s"}]}}


@pytest.mark.anyio
async def test_a_service_whose_models_keep_failing_is_skipped_as_a_whole(tmp_path, db, fake_ai) -> None:
    # (the fake Gemini offers two models, so the pause comes after two of them fail)
    manager = build_manager(make_settings(tmp_path, ai_provider_priority="gemini,groq", ai_max_retries=0,
                                          ai_provider_failures_before_pause=2), db, fake_ai)
    busy = error_response(503, "The model is overloaded")
    fake_ai.queue("gemini", busy, busy)
    assert (await manager.complete(REQ)).provider == "groq"
    tried = len(fake_ai.completion_requests("gemini"))
    assert tried == 2
    assert manager.cooldown_remaining("gemini") > 500  # the whole service, not only those models
    assert (await manager.complete(REQ)).provider == "groq"
    assert len(fake_ai.completion_requests("gemini")) == tried  # not asked again


@pytest.mark.anyio
async def test_a_used_up_daily_quota_is_remembered_after_a_restart_and_explained(tmp_path, db, fake_ai) -> None:
    settings = make_settings(tmp_path, ai_provider_priority="gemini,groq", gemini_default_model="gemini-2.5-flash")
    manager = build_manager(settings, db, fake_ai)
    fake_ai.queue("gemini", error_response(429, "", body=DAILY))
    await manager.complete(REQ)
    assert manager.cooldown_remaining("gemini", "gemini-2.5-flash") > 70_000
    saved = json.loads((settings.data_dir / "ai_cooldowns.json").read_text(encoding="utf-8"))
    assert "gemini::gemini-2.5-flash" in saved

    restarted = build_manager(settings, db, fake_ai)
    assert restarted.cooldown_remaining("gemini", "gemini-2.5-flash") > 70_000

    with db.session() as session:
        from app.models.usage import UsageRecord

        failed = session.query(UsageRecord).filter_by(provider="gemini").first()
        assert failed.error_message.startswith("HTTP 429: You exceeded your current quota")
        assert "daily free limit: 20 requests per day for this model; it resets in about 20 h" in failed.error_message
        assert "For more information" not in failed.error_message


def test_quota_details_are_read_from_geminis_answer() -> None:
    assert _quota_detail(json.dumps(DAILY)) == ("(daily free limit: 20 requests per day for this model; "
                                                "it resets in about 20 h)")
    minute = {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
                                                     "quotaValue": "10"}]}, {"retryDelay": "31s"}]}}
    assert _quota_detail(json.dumps(minute)) == "(per-minute free limit: 10 requests per minute for this model; try again in 31 s)"
    assert _quota_detail("not json") == ""


class _Answer(__import__("pydantic").BaseModel):
    value: int


@pytest.mark.anyio
async def test_invalid_json_is_repaired_then_tried_on_another_model(tmp_path, db, fake_ai) -> None:
    import httpx

    from tests.fakes import gemini_body

    manager = build_manager(make_settings(tmp_path, ai_provider_priority="gemini,groq", ai_max_retries=0,
                                          ai_json_repair_attempts=1), db, fake_ai)
    bad = httpx.Response(200, json=gemini_body("Sure! Here is the plan: value is two"))
    fake_ai.queue("gemini", bad, bad)  # the first model's answer and its repair are both unusable
    fake_ai.text["gemini"] = '{"value": 2}'
    out = await manager.complete_json(REQ, _Answer)
    assert out.data.value == 2 and out.attempts == 3
    first_try = fake_ai.completion_requests("gemini")[0].url.path  # .../models/<model>:generateContent
    assert f"/models/{out.result.model}:" not in first_try  # the third try went to a different model
    assert any("gave invalid structured output" in reason for reason in manager._cooldown_reason.values())


@pytest.mark.anyio
async def test_a_request_stops_trying_after_its_time_limit(tmp_path, db, fake_ai) -> None:
    from app.core.exceptions import AIUnavailableError

    manager = build_manager(make_settings(tmp_path, ai_provider_priority="gemini,groq", ai_max_retries=0,
                                          ai_request_deadline_seconds=0.000001), db, fake_ai)
    fake_ai.queue("gemini", error_response(500, "boom"))
    with pytest.raises(AIUnavailableError) as caught:
        await manager.complete(REQ)
    assert "within" in caught.value.message and "try again in a few minutes" in caught.value.message
    assert fake_ai.completion_requests("groq") == []  # no new try after the limit
    assert "/api/" not in json.dumps(caught.value.details)  # no developer paths for people to read


@pytest.mark.anyio
async def test_a_model_that_hangs_is_set_aside_for_ten_minutes(tmp_path, db, fake_ai) -> None:
    import httpx

    manager = build_manager(make_settings(tmp_path, ai_provider_priority="gemini,groq", ai_max_retries=0), db, fake_ai)
    fake_ai.queue("gemini", httpx.ReadTimeout("no answer"))
    assert (await manager.complete(REQ)).provider in ("gemini", "groq")
    waits = [manager.cooldown_remaining("gemini", m) for m in ("gemini-2.5-flash", "gemini-2.5-flash-lite")]
    assert max(waits) > 500
