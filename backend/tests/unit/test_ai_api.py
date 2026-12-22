"""AI HTTP endpoints (MOCKED providers)."""

from __future__ import annotations

import json

from tests.conftest import FAKE_GEMINI_KEY, FAKE_GROQ_KEY, FAKE_OPENROUTER_KEY, register_and_login
from tests.fakes import error_response

SECRETS = (FAKE_GEMINI_KEY, FAKE_GROQ_KEY, FAKE_OPENROUTER_KEY)


def assert_no_secrets(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def test_providers_listing_has_no_credentials(client):
    response = client.get("/api/ai/providers")
    assert response.status_code == 200
    # listed in priority order, then the rest (switched off or unkeyed ones too, so Settings can say why)
    assert [p["name"] for p in response.json()] == ["gemini", "groq", "ollama", "openrouter", "nvidia", "together",
                                                    "localai", "browser"]
    assert_no_secrets(response.text)


def test_status(client):
    body = client.get("/api/ai/status?refresh=true").json()
    assert body["any_available"] is True
    assert body["preferred_order"] == ["gemini", "groq", "ollama", "openrouter"]
    assert {p["name"]: p["available"] for p in body["providers"]} == {
        "gemini": True, "groq": True, "ollama": True, "openrouter": True,
        "nvidia": False, "together": False,  # no key in the tests
        "localai": False, "browser": False}  # switched off in the tests (the browser link: only on a server)


def test_models(client):
    body = client.get("/api/ai/models").json()
    by_provider = {p["provider"]: p for p in body["providers"]}
    assert by_provider["gemini"]["default_model"] == "gemini-2.5-flash"
    assert [m["id"] for m in by_provider["openrouter"]["models"]] == ["meta-llama/llama-3.3-70b-instruct:free"]
    single = client.get("/api/ai/models?provider=groq").json()["providers"]
    assert [p["provider"] for p in single] == ["groq"]
    assert client.get("/api/ai/models?provider=nope").status_code == 400


def test_select_model_and_use_it(client, auth_headers, fake_ai):
    assert client.get("/api/ai/selection", headers=auth_headers).json()["provider"] is None
    bad = client.post("/api/ai/models/select", headers=auth_headers,
                      json={"provider": "openrouter", "model": "openai/gpt-4o"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "model_not_available"

    ok = client.post("/api/ai/models/select", headers=auth_headers,
                     json={"provider": "groq", "model": "llama-3.1-8b-instant"})
    assert ok.status_code == 200
    assert client.get("/api/ai/selection", headers=auth_headers).json()["model"] == "llama-3.1-8b-instant"

    result = client.post("/api/ai/test", headers=auth_headers, json={"prompt": "hello"}).json()
    assert (result["provider"], result["model"], result["text"]) == ("groq", "llama-3.1-8b-instant", "Hello from Groq")


def test_selection_is_per_user(client, auth_headers):
    client.post("/api/ai/models/select", headers=auth_headers, json={"provider": "groq", "model": "llama-3.1-8b-instant"})
    other = register_and_login(client, "other@example.com", "0ther-passw0rd")
    assert client.get("/api/ai/selection", headers=other).json()["provider"] is None
    assert client.post("/api/ai/test", headers=other, json={"prompt": "hi"}).json()["provider"] == "gemini"


def test_withdrawing_external_consent_forces_local(client, auth_headers, fake_ai):
    client.post("/api/ai/models/select", headers=auth_headers,
                json={"provider": "ollama", "model": "qwen2.5-coder:1.5b", "allow_external_providers": False})
    fake_ai.requests.clear()
    result = client.post("/api/ai/test", headers=auth_headers, json={"prompt": "secret code", "provider": "gemini"})
    assert result.json()["provider"] == "ollama"
    assert all(r.url.host == "localhost" for r in fake_ai.requests)


def test_ai_test_tracks_usage(client, auth_headers):
    client.post("/api/ai/test", headers=auth_headers, json={"prompt": "hello"})
    usage = client.get("/api/users/usage", headers=auth_headers).json()
    assert usage["total_requests"] == 1
    assert usage["by_provider"][0]["provider"] == "gemini"
    assert usage["by_provider"][0]["input_tokens"] == 12


def test_ai_test_json_mode(client, auth_headers, fake_ai):
    fake_ai.text["gemini"] = '{"ok": true}'
    result = client.post("/api/ai/test", headers=auth_headers, json={"prompt": "status", "json_mode": True}).json()
    assert result["parsed_json"] == {"ok": True}
    sent = json.loads(fake_ai.completion_requests("gemini")[-1].content)
    assert "JSON" in sent["contents"][0]["parts"][0]["text"]


def test_all_providers_down_returns_503_without_secrets(client, auth_headers, fake_ai):
    for name in ("gemini", "groq", "ollama", "openrouter"):
        fake_ai.queue(name, *[error_response(401, f"Invalid key {FAKE_GROQ_KEY} {FAKE_GEMINI_KEY}")] * 3)
    response = client.post("/api/ai/test", headers=auth_headers, json={"prompt": "hello"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ai_unavailable"
    assert len(response.json()["error"]["details"]["attempts"]) == 4
    assert_no_secrets(response.text)
    # non-AI features still work
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/users/me", headers=auth_headers).status_code == 200


def test_stream_endpoint(client, auth_headers):
    with client.stream("POST", "/api/ai/test/stream", headers=auth_headers, json={"prompt": "hello"}) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "start"
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "Hello from Gemini"
    assert events[-1]["type"] == "end"


def test_prompt_validation(client, auth_headers):
    assert client.post("/api/ai/test", headers=auth_headers, json={"prompt": ""}).status_code == 422
    assert client.post("/api/ai/test", headers=auth_headers, json={"prompt": "x" * 5000}).status_code == 422
    assert client.post("/api/ai/test", headers=auth_headers,
                       json={"prompt": "hi", "max_output_tokens": 999999}).status_code == 422


def test_put_selection_automatic_specific_and_privacy(client, auth_headers):
    url = "/api/ai/selection"
    put = lambda body: client.put(url, headers=auth_headers, json=body)  # noqa: E731
    assert put({"provider": "groq"}).status_code == 400  # provider without a model
    assert put({"provider": "openrouter", "model": "openai/gpt-4o"}).status_code == 400  # not a free model
    ok = put({"provider": "groq", "model": "llama-3.1-8b-instant", "allow_external_providers": True})
    assert ok.status_code == 200 and ok.json()["model"] == "llama-3.1-8b-instant"
    auto = put({"provider": None, "model": None, "allow_external_providers": False}).json()
    assert (auto["provider"], auto["model"], auto["allow_external_providers"]) == (None, None, False)
    assert client.get(url, headers=auth_headers).json()["allow_external_providers"] is False
    assert client.post("/api/ai/test", headers=auth_headers, json={"prompt": "hi"}).json()["provider"] == "ollama"
