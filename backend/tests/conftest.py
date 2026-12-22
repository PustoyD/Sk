from __future__ import annotations

import dataclasses
import json

import pytest

from config import Settings, load_settings
from providers import ProviderError, ProviderRegistry
from providers.base import AIProvider


class FakeProvider(AIProvider):
    """Отдаёт заранее заданные ответы по очереди. Exception в списке = сбой провайдера."""

    def __init__(self, name: str, replies: list, model: str = "fake-1") -> None:
        super().__init__(timeout_s=5)
        self.name, self.model = name, model
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def complete_json(self, *, system, user_text, image, schema):
        self.calls.append({"system": system, "user_text": user_text, "image": image, "schema": schema})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


def decision(kind: str, message: str = "ok", **fields) -> dict:
    return {"message": message, "action": {"kind": kind, "reason": "test", **fields}}


def node(i, text="", *, bounds=(100, 200, 300, 260), **kw) -> dict:
    return {"id": i, "cls": "android.widget.Button", "text": text, "bounds": list(bounds), **kw}


def observation(nodes, package="com.android.settings", **kw) -> dict:
    return {"package": package, "screen": {"width": 1080, "height": 2400}, "nodes": nodes, **kw}


@pytest.fixture
def settings() -> Settings:
    return dataclasses.replace(load_settings(), api_token="secret-token", provider_order=("gemini", "claude", "openai"))


def make_registry(settings: Settings, *providers: FakeProvider) -> ProviderRegistry:
    factories = {p.name: (lambda p=p: p) for p in providers}
    return ProviderRegistry(settings, factories=factories)


@pytest.fixture
def provider_error():
    return lambda name="gemini": ProviderError(name, "timeout")
