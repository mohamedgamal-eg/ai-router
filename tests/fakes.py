"""نقل وهمي: يحاكي ردود المزودين بدون إنترنت وبدون مفاتيح."""
from __future__ import annotations

import json
from typing import Any, Callable, Optional, Union

from app.providers import HttpResponse, Transport

DOMAIN_MAP = {
    "api.groq.com": "groq",
    "generativelanguage.googleapis.com": "gemini",
    "openrouter.ai": "openrouter",
    "api.mistral.ai": "mistral",
    "api.openai.com": "openai",
    "api.telegram.org": "telegram",
    "127.0.0.1:11434": "ollama",
    "localhost:11434": "ollama",
}

Scripted = Union[HttpResponse, Exception, Callable[[dict], HttpResponse]]


def ok_openai(text: str, tin: int = 10, tout: int = 5) -> HttpResponse:
    return HttpResponse(200, {}, {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": tin, "completion_tokens": tout},
    }, "")


def ok_gemini(text: str, tin: int = 12, tout: int = 6) -> HttpResponse:
    return HttpResponse(200, {}, {
        "candidates": [{"content": {"parts": [{"text": text}], "role": "model"}}],
        "usageMetadata": {"promptTokenCount": tin, "candidatesTokenCount": tout},
    }, "")


def err(status: int, message: str, headers: Optional[dict] = None,
        extra: Optional[dict] = None) -> HttpResponse:
    body: dict[str, Any] = {"error": {"message": message, "code": status}}
    if extra:
        body["error"].update(extra)
    return HttpResponse(status, headers or {}, body, json.dumps(body))


class FakeTransport(Transport):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.scripts: dict[str, list[Scripted]] = {}
        self.defaults: dict[str, Scripted] = {}

    def queue(self, provider: str, *responses: Scripted) -> "FakeTransport":
        self.scripts.setdefault(provider, []).extend(responses)
        return self

    def set_default(self, provider: str, response: Scripted) -> "FakeTransport":
        self.defaults[provider] = response
        return self

    @staticmethod
    def which(url: str) -> str:
        for domain, name in DOMAIN_MAP.items():
            if domain in url:
                return name
        return "unknown"

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any],
             timeout: float) -> HttpResponse:
        name = self.which(url)
        self.calls.append({"provider": name, "url": url, "payload": payload, "headers": headers})
        queue = self.scripts.get(name) or []
        item: Optional[Scripted] = queue.pop(0) if queue else self.defaults.get(name)
        if item is None:
            raise AssertionError(f"لا يوجد رد معد للمزود {name} (url={url})")
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(payload)
        return item

    def get(self, url: str, headers: dict[str, str], timeout: float) -> HttpResponse:  # pragma: no cover
        return HttpResponse(200, {}, {}, "")

    def calls_for(self, provider: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["provider"] == provider]

    def payloads(self, provider: str) -> list[dict[str, Any]]:
        return [c["payload"] for c in self.calls_for(provider)]
