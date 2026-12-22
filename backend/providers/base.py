"""Единый интерфейс ИИ-провайдеров. Агент знает только про AIProvider."""
from __future__ import annotations

import asyncio
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Awaitable


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    mime_type: str = "image/jpeg"


class ProviderError(Exception):
    """Сбой провайдера (сеть, квота, таймаут). Текст ошибки не содержит ключей и данных пользователя."""

    def __init__(self, provider: str, reason: str) -> None:
        super().__init__(f"{provider}: {reason}")
        self.provider = provider
        self.reason = reason


class ProviderNotConfigured(Exception):
    """Для провайдера не задан API-ключ (или SDK не установлен)."""


class AIProvider(ABC):
    name: str
    model: str

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s

    @abstractmethod
    async def complete_json(
        self,
        *,
        system: str,
        user_text: str,
        image: ImageInput | None,
        schema: dict[str, Any],
    ) -> str:
        """Вернуть сырой JSON-текст ответа модели. Валидация — на стороне агента."""

    async def _guard(self, call: Awaitable[Any]) -> Any:
        """Единый таймаут и единая обёртка ошибок для всех SDK."""
        try:
            return await asyncio.wait_for(call, timeout=self.timeout_s)
        except asyncio.TimeoutError as exc:
            raise ProviderError(self.name, "timeout") from exc
        except ProviderError:
            raise
        except Exception as exc:  # SDK-ошибки: в текст идёт только имя класса
            raise ProviderError(self.name, type(exc).__name__) from exc


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def extract_json(raw: str) -> dict[str, Any]:
    """Достать JSON-объект из ответа: допускает ```json-обёртку и текст вокруг."""
    text = _FENCE.sub("", (raw or "").strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("response is not a JSON object")
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("response is not a JSON object")
    return data


# Ключевые слова, которые strict structured outputs у OpenAI/Anthropic не принимают
# (диапазоны и длины проверяет pydantic уже после ответа модели).
_UNSUPPORTED_KEYWORDS = frozenset({
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
    "minItems", "maxItems", "pattern", "format", "default", "examples",
})


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """
    Привести обычную JSON-схему к «strict»-виду, который принимают OpenAI (`text.format`)
    и Anthropic (`output_config.format`): у каждого объекта additionalProperties=false,
    все поля перечислены в required (необязательные становятся nullable), без ключевых слов
    диапазонов/длин. Исходная схема не меняется.
    """

    def walk(node: Any) -> Any:
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in _UNSUPPORTED_KEYWORDS:
                continue
            if key == "properties" and isinstance(value, dict):
                out[key] = {name: walk(sub) for name, sub in value.items()}  # имена полей не фильтруем
            elif key == "items":
                out[key] = walk(value)
            elif key in ("anyOf", "oneOf", "allOf") and isinstance(value, list):
                out[key] = [walk(v) for v in value]
            else:
                out[key] = value
        if out.get("type") == "object" and isinstance(out.get("properties"), dict):
            required = set(out.get("required", []))
            for name, sub in list(out["properties"].items()):
                if name not in required:
                    out["properties"][name] = {"anyOf": [sub, {"type": "null"}]}
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(schema)
