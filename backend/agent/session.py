"""Состояние сессии агента. In-memory: подходит для одного процесса uvicorn."""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from schemas import Action, ScreenInfo

MAX_SESSIONS = 200


class SessionNotFound(Exception):
    pass


@dataclass
class HistoryItem:
    step: int
    summary: str  # «tap [12] "Wi-Fi"»
    status: str = "pending"  # pending | ok | failed | denied | cancelled
    detail: str | None = None


@dataclass
class Session:
    id: str
    task: str
    device: str
    provider: str  # запрошенный клиентом: auto | gemini | claude | openai
    locale: str
    screen: ScreenInfo | None
    created_at: float
    updated_at: float
    step: int = 0
    closed: bool = False
    pending: Action | None = None  # действие, результат которого ждём
    shortcut_active: bool = False  # первый шаг выполнен локально, без ИИ
    history: list[HistoryItem] = field(default_factory=list)
    # (ключ действия, подпись экрана) — для обнаружения зацикливания
    trace: list[tuple[str, str]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SessionStore:
    def __init__(self, ttl_s: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_s
        self._clock = clock
        self._items: dict[str, Session] = {}

    def create(self, *, task: str, device: str, provider: str, locale: str, screen: ScreenInfo | None) -> Session:
        self._purge()
        if len(self._items) >= MAX_SESSIONS:  # вытесняем самую старую
            oldest = min(self._items.values(), key=lambda s: s.updated_at)
            self._items.pop(oldest.id, None)
        now = self._clock()
        session = Session(
            id=uuid.uuid4().hex, task=task, device=device, provider=provider,
            locale=locale, screen=screen, created_at=now, updated_at=now,
        )
        self._items[session.id] = session
        return session

    def get(self, session_id: str) -> Session:
        self._purge()
        session = self._items.get(session_id)
        if session is None:
            raise SessionNotFound(session_id)
        return session

    def touch(self, session: Session) -> None:
        session.updated_at = self._clock()

    def delete(self, session_id: str) -> bool:
        return self._items.pop(session_id, None) is not None

    def _purge(self) -> None:
        now = self._clock()
        for sid in [k for k, s in self._items.items() if now - s.updated_at > self._ttl]:
            self._items.pop(sid, None)
