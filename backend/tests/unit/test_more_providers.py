"""Together AI, another AI on this computer (LM Studio etc.), Llama 4 first, and where the local AI lives.

MOCKED: the AI services' HTTP answers (tests/fakes.py). Real: routing, filtering, the API and its checks.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.exceptions import BadRequestError
from app.main import create_app
from app.services.llm import local_settings
from app.services.llm.base_provider import ChatMessage, CompletionRequest
from app.services.llm.model_registry import is_preferred
from app.services.llm.provider_manager import AIContext
from tests.conftest import build_manager, make_settings, register_and_login
from tests.fakes import TOGETHER_MODELS, FakeAI, error_response

REQ = CompletionRequest(messages=[ChatMessage(role="user", content="say hi")], max_output_tokens=32)
TOGETHER_KEY = "tg-test-key-" + "z" * 30
NVIDIA_KEY = "nvapi-test-" + "q" * 40


@pytest.mark.anyio
async def test_together_offers_only_its_named_free_chat_models(tmp_path, db, fake_ai):
    manager = build_manager(make_settings(tmp_path, together_api_key=TOGETHER_KEY,
                                          ai_provider_priority="together,groq"), db, fake_ai)
    models = await manager.registry.get_models("together")
    assert [m.id for m in models] == ["meta-llama/Llama-3.3-70B-Instruct-Turbo-Free"]  # the priced Llama 4: never
    result = await manager.complete(REQ)
    assert (result.provider, result.text) == ("together", "Hello from Together")
    sent = fake_ai.completion_requests("together")[0]
    assert sent.headers["authorization"] == f"Bearer {TOGETHER_KEY}"


@pytest.mark.anyio
async def test_together_asking_for_payment_moves_on_to_the_next_free_service(tmp_path, db, fake_ai):
    manager = build_manager(make_settings(tmp_path, together_api_key=TOGETHER_KEY,
                                          ai_provider_priority="together,groq"), db, fake_ai)
    fake_ai.queue("together", error_response(402, "credit limit exceeded"))
    result = await manager.complete(REQ)
    assert result.provider == "groq"
    assert len(fake_ai.completion_requests("together")) == 1  # not retried


@pytest.mark.anyio
async def test_together_paid_models_are_used_only_when_named_by_the_owner(tmp_path, db, fake_ai):
    paid = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    fp4 = "meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP4"  # rented-server only: no per-request price
    manager = build_manager(make_settings(tmp_path, together_api_key=TOGETHER_KEY, ai_provider_priority="together",
                                          together_paid_models=f"{paid},{fp4}"), db, fake_ai)
    models = await manager.registry.get_models("together")
    assert [(m.id, m.is_free) for m in models] == [  # free first, the paid one after; the FP4 one never
        ("meta-llama/Llama-3.3-70B-Instruct-Turbo-Free", True), (paid, False)]
    result = await manager.complete(REQ, AIContext(provider="together", model=paid))
    assert result.model == paid
    assert json.loads(fake_ai.completion_requests("together")[0].content)["model"] == paid


def test_deepseek_on_together_is_allowed_by_default_and_can_be_turned_off(tmp_path):
    assert Settings(_env_file=None).together_paid_models == ["deepseek-ai/DeepSeek-V4.1-Flash-1214"]
    assert make_settings(tmp_path, together_paid_models="").together_paid_models == []


@pytest.mark.anyio
async def test_a_free_service_is_used_before_an_allowed_paid_model(tmp_path, db, fake_ai):
    paid = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    fake_ai.models_outcome["together"] = httpx.Response(200, json=[m for m in TOGETHER_MODELS if m["id"] == paid])
    manager = build_manager(make_settings(tmp_path, together_api_key=TOGETHER_KEY, together_paid_models=paid,
                                          ai_provider_priority="together,groq"), db, fake_ai)
    assert (await manager.complete(REQ)).provider == "groq"  # Together comes first, but has no free model
    assert fake_ai.completion_requests("together") == []


@pytest.mark.anyio
async def test_an_allowed_paid_model_is_the_last_resort(tmp_path, db, fake_ai):
    paid = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    fake_ai.models_outcome["together"] = httpx.Response(200, json=[m for m in TOGETHER_MODELS if m["id"] == paid])
    manager = build_manager(make_settings(tmp_path, together_api_key=TOGETHER_KEY, together_paid_models=paid,
                                          ai_provider_priority="together,groq"), db, fake_ai)
    fake_ai.queue("groq", error_response(402, "quota"), error_response(402, "quota"), error_response(402, "quota"))
    result = await manager.complete(REQ)
    assert (result.provider, result.model) == ("together", paid)
    groq_first = fake_ai.requests.index(fake_ai.completion_requests("groq")[0])
    assert groq_first < fake_ai.requests.index(fake_ai.completion_requests("together")[0])


@pytest.mark.anyio
async def test_together_without_a_key_is_skipped(tmp_path, db, fake_ai):
    manager = build_manager(make_settings(tmp_path, ai_provider_priority="together,groq"), db, fake_ai)
    assert (await manager.complete(REQ)).provider == "groq"
    assert fake_ai.completion_requests("together") == []


@pytest.mark.anyio
async def test_llama_4_goes_first_wherever_it_is_free(tmp_path, db, fake_ai):
    fake_ai.models_outcome["groq"] = httpx.Response(200, json={"data": [
        {"id": "openai/gpt-oss-120b", "active": True}, {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "active": True}]})
    manager = build_manager(make_settings(tmp_path, ai_provider_priority="groq"), db, fake_ai)
    assert (await manager.complete(REQ)).model == "meta-llama/llama-4-scout-17b-16e-instruct"
    assert is_preferred("llama4:scout", ["*llama4*"]) and not is_preferred("llama3.3", ["*llama-4*", "*llama4*"])


@pytest.mark.anyio
async def test_llama_4_preference_can_be_switched_off(tmp_path, db, fake_ai):
    fake_ai.models_outcome["groq"] = httpx.Response(200, json={"data": [
        {"id": "openai/gpt-oss-120b", "active": True}, {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "active": True}]})
    manager = build_manager(make_settings(tmp_path, ai_provider_priority="groq", ai_preferred_model_patterns=""),
                            db, fake_ai)
    assert (await manager.complete(REQ)).model == "openai/gpt-oss-120b"


@pytest.mark.anyio
async def test_another_local_ai_serves_private_work(tmp_path, db, fake_ai):
    settings = make_settings(tmp_path, localai_enabled=True, localai_base_url="http://127.0.0.1:1234/v1",
                             ollama_enabled=False)
    manager = build_manager(settings, db, fake_ai)
    assert [m.id for m in await manager.registry.get_models("localai")] == ["qwen2.5-coder-7b-instruct"]
    result = await manager.complete(REQ, AIContext(local_only=True))
    assert (result.provider, result.text) == ("localai", "Hello from LM Studio")
    assert fake_ai.completion_requests("gemini") == []  # nothing went online


@pytest.mark.parametrize("url", ["http://localhost:11434", "http://127.0.0.1:1234/v1", "http://192.168.1.20:1234/v1",
                                 "http://10.0.0.5:8080/v1", "http://my-pc.local:11434", "http://host.docker.internal:11434"])
def test_local_addresses_are_accepted(url):
    assert local_settings.check_local_url(url + "/") == url


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "http://169.254.169.254/latest", "ftp://localhost/x",
                                 "http://user:pw@localhost:11434", "http://localhost:11434/?x=1", "localhost:11434",
                                 "http://8.8.8.8:1234", "http://example.com"])
def test_internet_and_odd_addresses_are_refused(url):
    with pytest.raises(BadRequestError):
        local_settings.check_local_url(url)


@pytest.fixture
def api(tmp_path, fake_ai: FakeAI):
    settings = make_settings(tmp_path, localai_enabled=True, localai_base_url="http://127.0.0.1:1234/v1")
    app = create_app(settings, ai_transport=fake_ai.transport())
    with TestClient(app) as client:
        yield client, register_and_login(client), settings, tmp_path


def test_local_ai_addresses_can_be_changed_and_are_kept(api, fake_ai):
    client, headers, settings, tmp_path = api
    info = client.get("/api/ai/local", headers=headers).json()
    assert info["editable"] and info["localai_url"] == "http://127.0.0.1:1234/v1"
    r = client.put("/api/ai/local", json={"ollama_url": "http://evil.example.com"}, headers=headers)
    assert r.status_code == 400
    r = client.put("/api/ai/local", json={"localai_url": "http://127.0.0.1:8080/v1/"}, headers=headers)
    assert r.status_code == 200 and r.json()["localai_url"] == "http://127.0.0.1:8080/v1"
    fresh = make_settings(tmp_path, localai_enabled=True)
    local_settings.load(fresh)
    assert fresh.localai_base_url == "http://127.0.0.1:8080/v1"  # kept for the next start
    assert client.post("/api/ai/test", json={"prompt": "hi", "provider": "localai"}, headers=headers).json()["provider"] == "localai"


def test_a_hosted_server_never_lets_users_point_it_anywhere(tmp_path, fake_ai):
    settings = make_settings(tmp_path, allow_local_ai_settings=False)
    app = create_app(settings, ai_transport=fake_ai.transport())
    with TestClient(app) as client:
        headers = register_and_login(client)
        info = client.get("/api/ai/local", headers=headers).json()
        assert not info["editable"] and "server on the internet" in info["reason"] and info["ollama_url"] is None
        r = client.put("/api/ai/local", json={"ollama_url": "http://localhost:11434"}, headers=headers)
        assert r.status_code == 400


def test_choosing_your_computer_requires_an_ai_on_your_computer(api):
    client, headers, _, _ = api
    r = client.put("/api/ai/selection", json={"provider": "groq", "model": "llama-3.1-8b-instant",
                                               "allow_external_providers": False}, headers=headers)
    assert r.status_code == 400 and "your computer" in r.json()["error"]["message"]
    r = client.put("/api/ai/selection", json={"provider": "localai", "model": "qwen2.5-coder-7b-instruct",
                                               "allow_external_providers": False}, headers=headers)
    assert r.status_code == 200, r.text
    answer = client.post("/api/ai/test", json={"prompt": "hi"}, headers=headers).json()
    assert answer["provider"] == "localai"


@pytest.mark.anyio
async def test_nvidia_offers_only_listed_chat_models_with_llama_4_first(tmp_path, db, fake_ai):
    manager = build_manager(make_settings(tmp_path, nvidia_api_key=NVIDIA_KEY, ai_provider_priority="nvidia,groq"),
                            db, fake_ai)
    ids = [m.id for m in await manager.registry.get_models("nvidia")]
    assert ids == ["meta/llama-4-maverick-17b-128e-instruct", "meta/llama-3.3-70b-instruct"]  # no embed/guard/image/vision
    result = await manager.complete(REQ)
    assert (result.provider, result.model, result.text) == (
        "nvidia", "meta/llama-4-maverick-17b-128e-instruct", "Hello from NVIDIA")
    assert fake_ai.completion_requests("nvidia")[0].headers["authorization"] == f"Bearer {NVIDIA_KEY}"


@pytest.mark.anyio
async def test_nvidia_asking_for_payment_moves_on(tmp_path, db, fake_ai):
    manager = build_manager(make_settings(tmp_path, nvidia_api_key=NVIDIA_KEY, ai_provider_priority="nvidia,groq"),
                            db, fake_ai)
    fake_ai.queue("nvidia", error_response(402, "Payment required"))
    assert (await manager.complete(REQ)).provider == "groq"
    assert len(fake_ai.completion_requests("nvidia")) == 1


def test_nvidia_key_is_kept_out_of_logs_and_answers(tmp_path):
    settings = make_settings(tmp_path, nvidia_api_key=NVIDIA_KEY)
    assert NVIDIA_KEY in settings.secret_values()
    assert NVIDIA_KEY not in repr(settings)


@pytest.mark.anyio
async def test_writing_code_goes_to_the_allowed_paid_model_first_with_free_fallback(tmp_path, db, fake_ai):
    from app.services.llm.provider_manager import AIContext

    paid = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    fake_ai.models_outcome["together"] = httpx.Response(200, json=[m for m in TOGETHER_MODELS if m["id"] == paid])
    settings = make_settings(tmp_path, together_api_key=TOGETHER_KEY, together_paid_models=paid,
                             ai_provider_priority="groq,together")
    manager = build_manager(settings, db, fake_ai)
    code = AIContext(purpose="generation.code", prefer_paid=True)
    result = await manager.complete(REQ, code)
    assert (result.provider, result.model) == ("together", paid)
    assert fake_ai.completion_requests("groq") == []
    assert (await manager.complete(REQ, AIContext(purpose="generation.requirements"))).provider == "groq"  # planning: free
    # a model picked in Settings still comes first
    assert (await manager.complete(REQ, AIContext(purpose="generation.code", prefer_paid=True, provider="groq"))).provider == "groq"
    # if DeepSeek fails, the free models take over
    fake_ai.queue("together", error_response(402, "no credit"), error_response(402, "no credit"), error_response(402, "no credit"))
    assert (await manager.complete(REQ, code)).provider == "groq"
    settings.ai_paid_first_for_code = False
    before = len(fake_ai.completion_requests("together"))
    assert (await manager.complete(REQ, code)).provider == "groq"
    assert len(fake_ai.completion_requests("together")) == before
