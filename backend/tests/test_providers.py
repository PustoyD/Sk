"""Реальные SDK, но вместо сети — httpx.MockTransport: проверяем форму запроса и разбор ответа."""
import base64
import json

import httpx
import pytest

from providers.base import ImageInput, ProviderError, ProviderNotConfigured, extract_json, strict_schema
from providers.claude_provider import ClaudeProvider
from providers.gemini_provider import GeminiProvider
from providers.openai_provider import OpenAIProvider
from schemas import decision_json_schema

PLAN = {"message": "m", "action": {"kind": "home", "reason": "r"}}
IMG = ImageInput(b"\xff\xd8jpegbytes", "image/jpeg")
B64 = base64.b64encode(IMG.data).decode()


def mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


try:  # новые версии anthropic SDK используют пакет httpx2 вместо httpx
    import httpx2 as ahttpx
except ImportError:  # более старые работают на обычном httpx
    ahttpx = httpx


def mock_client_for_anthropic(handler):
    return ahttpx.AsyncClient(transport=ahttpx.MockTransport(handler))


# ------------------------------------------------------------------ OpenAI
def openai_response(*, text: str | None = None, status: str = "completed", incomplete_reason: str | None = None):
    content = [{"type": "output_text", "text": text, "annotations": []}] if text is not None else []
    return {
        "id": "resp_1", "object": "response", "created_at": 0, "status": status, "model": "m",
        "incomplete_details": {"reason": incomplete_reason} if incomplete_reason else None,
        "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant", "content": content}],
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
    }


def make_openai(handler, **kw):
    from openai import AsyncOpenAI
    p = OpenAIProvider("sk-test", "gpt-test", **kw)
    p._client = AsyncOpenAI(api_key="sk-test", http_client=mock_client(handler), max_retries=0)
    return p


async def test_openai_request_and_response():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["auth"], seen["body"] = str(request.url), request.headers["authorization"], json.loads(request.content)
        return httpx.Response(200, json=openai_response(text=json.dumps(PLAN)))

    p = make_openai(handler)
    raw = await p.complete_json(system="SYS", user_text="USER", image=IMG, schema=decision_json_schema())

    assert extract_json(raw) == PLAN
    body = seen["body"]
    assert seen["url"].endswith("/responses") and seen["auth"] == "Bearer sk-test"
    assert body["model"] == "gpt-test" and body["store"] is False
    # системный промпт — developer-сообщение первым элементом input, а не `instructions`
    assert body["input"][0] == {"role": "developer", "content": "SYS"} and "instructions" not in body
    # GPT-6 не принимает temperature/top_p; reasoning не отправляется, пока не задан в настройках
    assert "temperature" not in body and "top_p" not in body and "reasoning" not in body
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["name"] == "skydive_decision"
    parts = body["input"][1]["content"]
    assert parts[0] == {"type": "input_text", "text": "USER"}
    assert parts[1]["type"] == "input_image" and parts[1]["image_url"] == f"data:image/jpeg;base64,{B64}"


async def test_openai_sends_reasoning_effort_only_when_configured():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=openai_response(text=json.dumps(PLAN)))

    p = make_openai(handler, reasoning_effort="low")
    await p.complete_json(system="s", user_text="u", image=None, schema={})
    assert seen["body"]["reasoning"] == {"effort": "low"}


@pytest.mark.parametrize("response, reason", [
    (openai_response(text="{}", status="incomplete", incomplete_reason="max_output_tokens"), "incomplete"),
    (openai_response(text=None), "empty_output"),  # отказ модели / пустой ответ
])
async def test_openai_incomplete_and_empty_are_provider_errors(response, reason):
    p = make_openai(lambda request: httpx.Response(200, json=response))
    with pytest.raises(ProviderError) as e:
        await p.complete_json(system="s", user_text="u", image=None, schema={})
    assert e.value.reason == reason


# ------------------------------------------------------------------ Claude
def claude_response(content: list, stop_reason: str = "end_turn"):
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-test", "content": content,
        "stop_reason": stop_reason, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def make_claude(handler, **kw):
    from anthropic import AsyncAnthropic
    p = ClaudeProvider("sk-ant-test", "claude-test", **kw)
    p._client = AsyncAnthropic(api_key="sk-ant-test", http_client=mock_client_for_anthropic(handler), max_retries=0)
    return p


async def test_claude_structured_output_request_and_response():
    seen = {}

    def handler(request: ahttpx.Request):
        seen["url"], seen["body"] = str(request.url), json.loads(request.content)
        # заголовок аутентификации зависит от версии SDK: x-api-key или Authorization
        seen["key"] = request.headers.get("x-api-key") or request.headers.get("authorization", "").removeprefix("Bearer ")
        # перед текстом может идти блок размышлений — он не должен попасть в результат
        return ahttpx.Response(200, json=claude_response([
            {"type": "thinking", "thinking": "hmm", "signature": "sig"},
            {"type": "text", "text": json.dumps(PLAN)},
        ]))

    p = make_claude(handler)
    raw = await p.complete_json(system="SYS", user_text="USER", image=IMG, schema=decision_json_schema())

    assert json.loads(raw) == PLAN
    body = seen["body"]
    assert seen["url"].endswith("/v1/messages") and seen["key"] == "sk-ant-test"
    assert body["system"] == "SYS" and body["model"] == "claude-test"
    # принудительный tool_choice на Sonnet 5.5 даёт 400 → используем structured outputs
    assert "tool_choice" not in body and "tools" not in body
    out = body["output_config"]
    assert out["format"]["type"] == "json_schema" and out["effort"] == "medium"
    assert out["format"]["schema"]["additionalProperties"] is False
    assert "thinking" not in body  # параметр не отправляется, пока не задан в настройках
    content = body["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["data"] == B64 and content[1]["text"] == "USER"


async def test_claude_effort_none_and_thinking_are_configurable():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return ahttpx.Response(200, json=claude_response([{"type": "text", "text": json.dumps(PLAN)}]))

    p = make_claude(handler, effort=None, thinking="adaptive")
    await p.complete_json(system="s", user_text="u", image=None, schema={})
    assert "effort" not in seen["body"]["output_config"]
    assert seen["body"]["thinking"] == {"type": "adaptive"}


@pytest.mark.parametrize("content, stop_reason, reason", [
    ([{"type": "text", "text": "I can't help with that."}], "refusal", "refusal"),
    ([{"type": "text", "text": "{\"mess"}], "max_tokens", "max_tokens"),
    ([{"type": "text", "text": "   "}], "end_turn", "empty_output"),
])
async def test_claude_unusable_answers_are_provider_errors(content, stop_reason, reason):
    p = make_claude(lambda request: ahttpx.Response(200, json=claude_response(content, stop_reason)))
    with pytest.raises(ProviderError) as e:
        await p.complete_json(system="s", user_text="u", image=None, schema={})
    assert e.value.reason == reason


# ------------------------------------------------------------------ Gemini
def make_gemini(handler, **kw):
    from google import genai
    from google.genai import types
    p = GeminiProvider("g-test", "gemini-test", **kw)
    p._client = genai.Client(api_key="g-test", http_options=types.HttpOptions(httpx_async_client=mock_client(handler)))
    return p


def gemini_response(text: str | None):
    parts = [{"text": text}] if text is not None else []
    return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}]}


async def test_gemini_request_and_response():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["body"] = str(request.url), json.loads(request.content)
        return httpx.Response(200, json=gemini_response(json.dumps(PLAN)))

    p = make_gemini(handler)
    raw = await p.complete_json(system="SYS", user_text="USER", image=IMG, schema=decision_json_schema())

    assert extract_json(raw) == PLAN
    body = seen["body"]
    assert "gemini-test:generateContent" in seen["url"]
    assert body["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "thinkingConfig" not in body["generationConfig"]
    parts = body["contents"][0]["parts"]
    # Gemini SDK кодирует вложения в URL-safe base64
    assert base64.urlsafe_b64decode(parts[0]["inlineData"]["data"]) == IMG.data and parts[1]["text"] == "USER"


async def test_gemini_thinking_level_is_passed_when_configured():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=gemini_response(json.dumps(PLAN)))

    p = make_gemini(handler, thinking_level="low")
    await p.complete_json(system="s", user_text="u", image=None, schema={})
    cfg = seen["body"]["generationConfig"]["thinkingConfig"]
    # google-genai кладёт вложенный ThinkingConfig в запрос как есть (snake_case), в других версиях — camelCase.
    # Gemini API (proto3 JSON) принимает оба написания, поэтому проверяем сам уровень, а не регистр ключа.
    assert (cfg.get("thinkingLevel") or cfg.get("thinking_level")) == "LOW"


async def test_gemini_empty_answer_is_provider_error():
    p = make_gemini(lambda request: httpx.Response(200, json=gemini_response(None)))
    with pytest.raises(ProviderError) as e:
        await p.complete_json(system="s", user_text="u", image=None, schema={})
    assert e.value.reason == "empty_output"


# ------------------------------------------------------------------ общее
async def test_http_errors_become_provider_error_without_leaking_details():
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "quota for key sk-SECRET"}})

    from openai import AsyncOpenAI
    p = OpenAIProvider("sk-SECRET", "m")
    p._client = AsyncOpenAI(api_key="sk-SECRET", http_client=mock_client(handler), max_retries=0)
    with pytest.raises(ProviderError) as e:
        await p.complete_json(system="s", user_text="u", image=None, schema={})
    assert "SECRET" not in str(e.value) and e.value.reason == "RateLimitError"


@pytest.mark.parametrize("cls", [GeminiProvider, OpenAIProvider, ClaudeProvider])
def test_missing_key_means_not_configured(cls):
    with pytest.raises(ProviderNotConfigured):
        cls(None, "m")


def test_strict_schema_is_valid_for_structured_outputs():
    original = decision_json_schema()
    strict = strict_schema(original)

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                yield node
            for v in node.values():
                yield from objects(v)
        elif isinstance(node, list):
            for v in node:
                yield from objects(v)

    found = list(objects(strict))
    assert len(found) == 2  # корень и action
    for obj in found:
        assert obj["additionalProperties"] is False
        assert obj["required"] == list(obj["properties"])  # необязательные поля стали nullable
    assert "maximum" not in json.dumps(strict) and "minimum" not in json.dumps(strict)
    assert "maximum" in json.dumps(original)  # исходная схема не изменилась


def test_extract_json_tolerates_fences_and_chatter():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Вот ответ: {"a": 1} Готово.') == {"a": 1}
    with pytest.raises(ValueError):
        extract_json("[1,2]")
