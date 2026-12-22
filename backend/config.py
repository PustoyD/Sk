"""Настройки backend. Всё читается из переменных окружения (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass

PROVIDER_NAMES = ("gemini", "claude", "openai")

# Подстроки package name приложений, экран которых агент не анализирует и не
# отправляет во внешние модели. Список можно заменить через SKYDIVE_SENSITIVE_PACKAGES.
DEFAULT_SENSITIVE_HINTS = (
    "bank", "sberbank", "tinkoff", "alfabank", "vtb", "wallet", "paypal",
    "authenticator", "keepass", "bitwarden", "1password", "lastpass",
    "passwordmanager", "crypto", "binance", "coinbase", "revolut",
)


def _csv(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None:
        return default
    return tuple(x.strip().lower() for x in raw.split(",") if x.strip())


def _opt(name: str, default: str | None, allowed: tuple[str, ...] | None = None) -> str | None:
    """Необязательная строковая настройка. Пусто / none → None (параметр не отправляется провайдеру)."""
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in ("", "none", "off"):
        return None
    if allowed is not None and value not in allowed:
        return default
    return value


def _int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(os.getenv(name, default))
    except ValueError:
        return default
    return max(lo, min(hi, value))


@dataclass(frozen=True)
class Settings:
    api_token: str | None
    provider_order: tuple[str, ...]
    gemini_api_key: str | None
    gemini_model: str
    openai_api_key: str | None
    openai_model: str
    anthropic_api_key: str | None
    claude_model: str
    max_steps: int
    session_ttl_s: int
    history_window: int
    request_timeout_s: int
    max_screenshot_bytes: int
    confirm_mode: str  # "all" — подтверждать каждое действие; "risky" — только не-low
    sensitive_hints: tuple[str, ...]
    # Необязательные настройки глубины рассуждений (None = параметр не отправляется).
    openai_reasoning_effort: str | None = None
    claude_effort: str | None = "medium"      # output_config.effort; для старых моделей Claude задайте CLAUDE_EFFORT=none
    claude_thinking: str | None = None        # adaptive | between_tools
    gemini_thinking_level: str | None = None  # low | medium | high


def load_settings() -> Settings:
    order = tuple(n for n in _csv("SKYDIVE_PROVIDER_ORDER", PROVIDER_NAMES) if n in PROVIDER_NAMES)
    mode = os.getenv("SKYDIVE_CONFIRM_MODE", "all").strip().lower()
    return Settings(
        api_token=os.getenv("SKYDIVE_API_TOKEN") or None,
        provider_order=order or PROVIDER_NAMES,
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
        openai_api_key=os.getenv("OPENAI_API_KEY") or None,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-6.2-sol"),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
        claude_model=os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"),
        max_steps=_int("SKYDIVE_MAX_STEPS", 25, 1, 100),
        session_ttl_s=_int("SKYDIVE_SESSION_TTL_S", 1800, 60, 86400),
        history_window=_int("SKYDIVE_HISTORY_WINDOW", 8, 2, 30),
        request_timeout_s=_int("SKYDIVE_REQUEST_TIMEOUT_S", 45, 5, 300),
        max_screenshot_bytes=_int("SKYDIVE_MAX_SCREENSHOT_BYTES", 2_500_000, 50_000, 10_000_000),
        confirm_mode=mode if mode in ("all", "risky") else "all",
        sensitive_hints=_csv("SKYDIVE_SENSITIVE_PACKAGES", DEFAULT_SENSITIVE_HINTS),
        openai_reasoning_effort=_opt("OPENAI_REASONING_EFFORT", None),
        claude_effort=_opt("CLAUDE_EFFORT", "medium", ("low", "medium", "high", "xhigh", "max")),
        claude_thinking=_opt("CLAUDE_THINKING", None, ("adaptive", "between_tools")),
        gemini_thinking_level=_opt("GEMINI_THINKING_LEVEL", None, ("low", "medium", "high")),
    )
