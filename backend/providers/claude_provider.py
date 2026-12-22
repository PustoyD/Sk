from __future__ import annotations

import base64
from typing import Any

from .base import AIProvider, ImageInput, ProviderError, ProviderNotConfigured, strict_schema


class ClaudeProvider(AIProvider):
    """
    Claude через Messages API. JSON-ответ — через structured outputs (`output_config.format`).

    Принудительный tool_choice ({"type": "tool"} / {"type": "any"}) здесь НЕ используется:
    Claude Sonnet 5.5 отвечает на него ошибкой 400 (поддерживаются только auto и none).
    """

    name = "claude"

    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout_s: float = 45,
        effort: str | None = "medium",
        thinking: str | None = None,
        max_tokens: int = 4096,
    ) -> None:
        super().__init__(timeout_s)
        if not api_key:
            raise ProviderNotConfigured("ANTHROPIC_API_KEY is not set")
        from anthropic import AsyncAnthropic

        self.model = model
        self.effort = effort
        self.thinking = thinking  # None = параметр не отправляется (поведение модели по умолчанию)
        self.max_tokens = max_tokens  # включает токены размышлений
        self._client = AsyncAnthropic(api_key=api_key, timeout=timeout_s, max_retries=0)

    async def complete_json(
        self, *, system: str, user_text: str, image: ImageInput | None, schema: dict[str, Any]
    ) -> str:
        content: list[dict[str, Any]] = []
        if image is not None:
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.mime_type,
                    "data": base64.b64encode(image.data).decode("ascii"),
                },
            })
        content.append({"type": "text", "text": user_text})

        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": strict_schema(schema)}}
        if self.effort:
            output_config["effort"] = self.effort
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config=output_config,
        )
        if self.thinking:
            kwargs["thinking"] = {"type": self.thinking}

        response = await self._guard(self._client.messages.create(**kwargs))
        if response.stop_reason in ("refusal", "max_tokens"):
            raise ProviderError(self.name, response.stop_reason)
        # В ответе могут быть блоки thinking — берём только текст.
        text = "".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", None) == "text")
        if not text.strip():
            raise ProviderError(self.name, "empty_output")
        return text
