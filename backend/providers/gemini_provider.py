from __future__ import annotations

from typing import Any

from .base import AIProvider, ImageInput, ProviderError, ProviderNotConfigured


class GeminiProvider(AIProvider):
    """
    Gemini через официальный пакет `google-genai`. JSON-ответ запрашивается через
    `response_mime_type`; строгая проверка формата — на стороне агента (pydantic).
    Ключ читается только на backend и в Android-приложение не попадает.
    """

    name = "gemini"

    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout_s: float = 45,
        thinking_level: str | None = None,
    ) -> None:
        super().__init__(timeout_s)
        if not api_key:
            raise ProviderNotConfigured("GEMINI_API_KEY is not set")
        from google import genai

        self.model = model
        self.thinking_level = thinking_level  # None = параметр не отправляется
        self._client = genai.Client(api_key=api_key)

    async def complete_json(
        self, *, system: str, user_text: str, image: ImageInput | None, schema: dict[str, Any]
    ) -> str:
        from google.genai import types

        parts = []
        if image is not None:
            parts.append(types.Part.from_bytes(data=image.data, mime_type=image.mime_type))
        parts.append(types.Part.from_text(text=user_text))

        config_kwargs: dict[str, Any] = dict(
            system_instruction=system,
            response_mime_type="application/json",
            # temperature/top_p/top_k намеренно не передаются: Google просит убрать параметры сэмплинга
            # для Gemini 3.8+/4 (они игнорируются или объявлены устаревшими).
        )
        if self.thinking_level:
            config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking_level.upper())

        response = await self._guard(
            self._client.aio.models.generate_content(
                model=self.model,
                contents=[types.Content(role="user", parts=parts)],
                config=types.GenerateContentConfig(**config_kwargs),
            )
        )
        text = response.text
        if not text or not text.strip():
            raise ProviderError(self.name, "empty_output")
        return text
