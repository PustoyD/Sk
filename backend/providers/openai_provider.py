from __future__ import annotations

import base64
from typing import Any

from .base import AIProvider, ImageInput, ProviderError, ProviderNotConfigured, strict_schema


class OpenAIProvider(AIProvider):
    """
    ChatGPT-модели (семейство GPT-6) через Responses API.

    * Системный промпт — `developer`-сообщение первым элементом input, а не `instructions`:
      начиная с GPT-6.2 `instructions` добавляется ПОСЛЕ input и ломает кэш префикса.
    * temperature / top_p не передаются: модели GPT-6 их не поддерживают.
    * store=False: OpenAI не сохраняет запрос на своей стороне.
    """

    name = "openai"

    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout_s: float = 45,
        reasoning_effort: str | None = None,
        max_output_tokens: int = 4096,
    ) -> None:
        super().__init__(timeout_s)
        if not api_key:
            raise ProviderNotConfigured("OPENAI_API_KEY is not set")
        from openai import AsyncOpenAI

        self.model = model
        self.reasoning_effort = reasoning_effort  # None = значение модели по умолчанию
        self.max_output_tokens = max_output_tokens  # включает токены рассуждений
        self._client = AsyncOpenAI(api_key=api_key, timeout=timeout_s, max_retries=0)

    async def complete_json(
        self, *, system: str, user_text: str, image: ImageInput | None, schema: dict[str, Any]
    ) -> str:
        content: list[dict[str, Any]] = [{"type": "input_text", "text": user_text}]
        if image is not None:
            b64 = base64.b64encode(image.data).decode("ascii")
            content.append({"type": "input_image", "image_url": f"data:{image.mime_type};base64,{b64}"})

        kwargs: dict[str, Any] = dict(
            model=self.model,
            input=[
                {"role": "developer", "content": system},
                {"role": "user", "content": content},
            ],
            text={"format": {"type": "json_schema", "name": "skydive_decision",
                             "schema": strict_schema(schema), "strict": True}},
            max_output_tokens=self.max_output_tokens,
            store=False,
        )
        if self.reasoning_effort:
            kwargs["reasoning"] = {"effort": self.reasoning_effort}

        response = await self._guard(self._client.responses.create(**kwargs))
        if getattr(response, "status", None) == "incomplete":
            raise ProviderError(self.name, "incomplete")
        text = response.output_text
        if not text:  # отказ модели (refusal) или пустой ответ
            raise ProviderError(self.name, "empty_output")
        return text
