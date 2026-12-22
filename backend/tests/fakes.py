"""A fake HTTP backend for all four AI providers, built on ``httpx.MockTransport``.

Responses mirror the real APIs' JSON shapes, so the real provider parsing code
is exercised. Tests queue per-provider outcomes (responses or exceptions) to
simulate rate limits, outages, timeouts and malformed output.

These are MOCKED results; live behaviour is covered by tests/integration.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from typing import Any

import httpx

HOSTS = {
    "generativelanguage.googleapis.com": "gemini",
    "api.groq.com": "groq",
    "openrouter.ai": "openrouter",
    "localhost": "ollama",
    "api.together.xyz": "together",
    "integrate.api.nvidia.com": "nvidia",
    "127.0.0.1": "localai",
}

GEMINI_MODELS = {
    "models": [
        {"name": "models/gemini-2.5-flash", "displayName": "Gemini 2.5 Flash", "inputTokenLimit": 1048576,
         "supportedGenerationMethods": ["generateContent", "countTokens", "streamGenerateContent"]},
        {"name": "models/gemini-2.0-flash-lite", "displayName": "Gemini 2.0 Flash-Lite", "inputTokenLimit": 1048576,
         "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-2.5-pro", "displayName": "Gemini 2.5 Pro",
         "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
    ]
}

GROQ_MODELS = {
    "object": "list",
    "data": [
        {"id": "llama-3.3-70b-versatile", "object": "model", "active": True, "context_window": 131072},
        {"id": "llama-3.1-8b-instant", "object": "model", "active": True, "context_window": 131072},
        {"id": "whisper-large-v3", "object": "model", "active": True},
        {"id": "meta-llama/llama-guard-4-12b", "object": "model", "active": True},
        {"id": "retired-model-70b", "object": "model", "active": False},
    ],
}

OPENROUTER_MODELS = {
    "data": [
        {"id": "meta-llama/llama-3.3-70b-instruct:free", "name": "Llama 3.3 70B (free)", "context_length": 65536,
         "pricing": {"prompt": "0", "completion": "0", "request": "0", "image": "0"},
         "architecture": {"output_modalities": ["text"]}, "supported_parameters": ["response_format"]},
        {"id": "openai/gpt-4o", "name": "GPT-4o", "context_length": 128000,
         "pricing": {"prompt": "0.0000025", "completion": "0.00001"}, "architecture": {"output_modalities": ["text"]}},
        {"id": "openrouter/auto", "name": "Auto Router", "pricing": {"prompt": "-1", "completion": "-1"}},
        {"id": "some/image-model:free", "pricing": {"prompt": "0", "completion": "0"},
         "architecture": {"output_modalities": ["image"]}},
    ]
}

TOGETHER_MODELS = [  # Together answers with a bare list
    {"id": "meta-llama/Llama-3.3-70B-Instruct-Turbo-Free", "type": "chat", "context_length": 131072,
     "pricing": {"hourly": 0, "input": 0, "output": 0, "base": 0, "finetune": 0}},
    {"id": "meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8", "type": "chat",
     "pricing": {"hourly": 0, "input": 0.27, "output": 0.85, "base": 0, "finetune": 0}},
    {"id": "deepseek-ai/DeepSeek-V4.1-Flash-1214", "type": "chat", "context_length": 1048576,
     "pricing": {"hourly": 0, "input": 0.24, "output": 0.96, "base": 0, "finetune": 0}},
    {"id": "black-forest-labs/FLUX.1-schnell-Free", "type": "image", "pricing": {"input": 0, "output": 0}},
    # listed at zero but with no per-request price at all (dedicated servers only): never "free"
    {"id": "meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP4", "type": "chat",
     "pricing": {"hourly": 0, "input": 0, "output": 0, "base": 0, "finetune": 0}},
]
NVIDIA_MODELS = {"object": "list", "data": [
    {"id": "meta/llama-3.3-70b-instruct"}, {"id": "meta/llama-4-maverick-17b-128e-instruct"},
    {"id": "nvidia/nv-embedqa-e5-v5"}, {"id": "meta/llama-guard-4-12b"}, {"id": "black-forest-labs/flux.1-dev"},
    {"id": "meta/llama-3.2-90b-vision-instruct"}]}
LOCALAI_MODELS = {"object": "list", "data": [{"id": "qwen2.5-coder-7b-instruct"}, {"id": "nomic-embed-text"}]}

OLLAMA_TAGS = {
    "models": [
        {"name": "qwen2.5-coder:1.5b", "model": "qwen2.5-coder:1.5b", "details": {"parameter_size": "1.5B"}},
        {"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest", "details": {"parameter_size": "137M"}},
    ]
}

Outcome = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


def error_response(status: int, message: str, headers: dict[str, str] | None = None, body: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=body or {"error": {"code": status, "message": message}}, headers=headers)


class FakeAI:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.text: dict[str, str] = {
            "gemini": "Hello from Gemini",
            "groq": "Hello from Groq",
            "openrouter": "Hello from OpenRouter",
            "ollama": "Hello from Ollama",
            "together": "Hello from Together",
            "nvidia": "Hello from NVIDIA",
            "localai": "Hello from LM Studio",
        }
        self.queues: dict[str, list[Outcome]] = defaultdict(list)
        # Optional: compute the answer text from the request body (provider, body) -> text.
        self.responder: Callable[[str, dict[str, Any]], str] | None = None
        self.models_outcome: dict[str, Outcome] = {}

    # -- configuration helpers ---------------------------------------------------------
    def queue(self, provider: str, *outcomes: Outcome) -> None:
        self.queues[provider].extend(outcomes)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def completion_requests(self, provider: str) -> list[httpx.Request]:
        return [r for r in self.requests if HOSTS.get(r.url.host) == provider and self._is_completion(r)]

    # -- routing ---------------------------------------------------------------------------
    @staticmethod
    def _is_completion(request: httpx.Request) -> bool:
        path = request.url.path
        return request.method == "POST" and (
            path.endswith("/chat/completions") or "generateContent" in path or "GenerateContent" in path or path == "/api/chat"
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        provider = HOSTS[request.url.host]
        if self._is_completion(request):
            if self.queues[provider]:
                outcome = self.queues[provider].pop(0)
                return self._resolve(outcome, request)
            return self._success(provider, request)
        if provider in self.models_outcome:
            return self._resolve(self.models_outcome[provider], request)
        return self._metadata(provider, request)

    @staticmethod
    def _resolve(outcome: Outcome, request: httpx.Request) -> httpx.Response:
        if isinstance(outcome, Exception):
            raise outcome
        if callable(outcome) and not isinstance(outcome, httpx.Response):
            return outcome(request)
        return outcome

    def _metadata(self, provider: str, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if provider == "gemini" and path.endswith("/models"):
            return httpx.Response(200, json=GEMINI_MODELS)
        if provider == "groq" and path.endswith("/models"):
            return httpx.Response(200, json=GROQ_MODELS)
        if provider == "openrouter" and path.endswith("/models"):
            return httpx.Response(200, json=OPENROUTER_MODELS)
        if provider == "openrouter" and path.endswith("/key"):
            return httpx.Response(200, json={"data": {"is_free_tier": True, "limit": None, "usage": 0}})
        if provider == "together" and path.endswith("/models"):
            return httpx.Response(200, json=TOGETHER_MODELS)
        if provider == "nvidia" and path.endswith("/models"):
            return httpx.Response(200, json=NVIDIA_MODELS)
        if provider == "localai" and path.endswith("/models"):
            return httpx.Response(200, json=LOCALAI_MODELS)
        if provider == "ollama" and path == "/api/tags":
            return httpx.Response(200, json=OLLAMA_TAGS)
        return httpx.Response(404, json={"error": {"message": f"unknown path {path}"}})

    def _success(self, provider: str, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        text = self.responder(provider, body) if self.responder else self.text[provider]
        streaming = body.get("stream") is True or "streamGenerateContent" in request.url.path
        if provider == "gemini":
            if streaming:
                half = len(text) // 2
                chunks = [
                    {"candidates": [{"content": {"parts": [{"text": text[:half]}], "role": "model"}}]},
                    {"candidates": [{"content": {"parts": [{"text": text[half:]}], "role": "model"}, "finishReason": "STOP"}],
                     "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5}},
                ]
                return sse(chunks)
            return httpx.Response(200, json=gemini_body(text))
        if provider in ("groq", "openrouter", "together", "nvidia", "localai"):
            if streaming:
                words = text.split(" ")
                chunks: list[dict[str, Any]] = [
                    {"choices": [{"index": 0, "delta": {"content": w + (" " if i < len(words) - 1 else "")}}]}
                    for i, w in enumerate(words)
                ]
                chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 4}})
                return sse(chunks, done=True, comment=provider == "openrouter")
            return httpx.Response(200, json=openai_body(text, body.get("model", "m")))
        # ollama
        if streaming:
            lines = [
                {"message": {"role": "assistant", "content": text[:5]}, "done": False},
                {"message": {"role": "assistant", "content": text[5:]}, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
                 "prompt_eval_count": 9, "eval_count": 3},
            ]
            return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())
        return httpx.Response(200, json=ollama_body(text, body.get("model", "m")))


def gemini_body(text: str) -> dict[str, Any]:
    return {
        "candidates": [{"content": {"parts": [{"text": text}], "role": "model"}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5, "totalTokenCount": 17},
    }


def openai_body(text: str, model: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
    }


def ollama_body(text: str, model: str) -> dict[str, Any]:
    return {"model": model, "message": {"role": "assistant", "content": text}, "done": True,
            "done_reason": "stop", "prompt_eval_count": 9, "eval_count": 3}


def sse(chunks: list[dict[str, Any]], *, done: bool = False, comment: bool = False) -> httpx.Response:
    lines = []
    if comment:
        lines.append(": OPENROUTER PROCESSING\n\n")
    lines += [f"data: {json.dumps(c)}\n\n" for c in chunks]
    if done:
        lines.append("data: [DONE]\n\n")
    return httpx.Response(200, content="".join(lines).encode(), headers={"content-type": "text/event-stream"})
