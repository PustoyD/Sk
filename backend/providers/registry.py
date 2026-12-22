"""Реестр провайдеров: выбор по запросу, порядок fallback, временный «карантин» упавших."""
from __future__ import annotations

import logging
import time
from typing import Callable

from config import Settings
from .base import AIProvider, ProviderNotConfigured

log = logging.getLogger("skydive.providers")

COOLDOWN_S = 30.0


class NoProviderAvailable(Exception):
    def __init__(self, requested: str) -> None:
        super().__init__(requested)
        self.requested = requested


class ProviderRegistry:
    """
    auto            → порядок из SKYDIVE_PROVIDER_ORDER, при сбое — следующий провайдер.
    gemini/claude/… → строго выбранный провайдер, БЕЗ тихого переключения на другой:
                      данные пользователя не должны уйти туда, куда он не выбирал.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        factories: dict[str, Callable[[], AIProvider]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._cache: dict[str, AIProvider | None] = {}
        self._cooldown_until: dict[str, float] = {}
        self._factories = factories if factories is not None else self._default_factories(settings)

    @staticmethod
    def _default_factories(s: Settings) -> dict[str, Callable[[], AIProvider]]:
        timeout = float(s.request_timeout_s)

        def gemini() -> AIProvider:
            from .gemini_provider import GeminiProvider
            return GeminiProvider(s.gemini_api_key, s.gemini_model, timeout, thinking_level=s.gemini_thinking_level)

        def claude() -> AIProvider:
            from .claude_provider import ClaudeProvider
            return ClaudeProvider(
                s.anthropic_api_key, s.claude_model, timeout, effort=s.claude_effort, thinking=s.claude_thinking)

        def openai() -> AIProvider:
            from .openai_provider import OpenAIProvider
            return OpenAIProvider(
                s.openai_api_key, s.openai_model, timeout, reasoning_effort=s.openai_reasoning_effort)

        return {"gemini": gemini, "claude": claude, "openai": openai}

    def get(self, name: str) -> AIProvider | None:
        if name not in self._cache:
            factory = self._factories.get(name)
            try:
                self._cache[name] = factory() if factory else None
            except (ProviderNotConfigured, ImportError) as exc:
                log.info("provider %s unavailable: %s", name, type(exc).__name__)
                self._cache[name] = None
        return self._cache[name]

    def mark_failed(self, name: str) -> None:
        self._cooldown_until[name] = self._clock() + COOLDOWN_S

    def chain(self, requested: str = "auto") -> list[AIProvider]:
        if requested != "auto":
            provider = self.get(requested)
            if provider is None:
                raise NoProviderAvailable(requested)
            return [provider]

        now = self._clock()
        ready, cooling = [], []
        for name in self._settings.provider_order:
            provider = self.get(name)
            if provider is None:
                continue
            (cooling if self._cooldown_until.get(name, 0) > now else ready).append(provider)
        chain = ready + cooling  # «остывающие» — в конец, но не исключаем совсем
        if not chain:
            raise NoProviderAvailable("auto")
        return chain

    def status(self) -> dict[str, dict]:
        out = {}
        for name in ("gemini", "claude", "openai"):
            provider = self.get(name)
            out[name] = {"configured": provider is not None, "model": getattr(provider, "model", None)}
        return out
