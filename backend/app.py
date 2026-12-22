"""
Skydive AI backend (FastAPI).

Android передаёт задачу и состояние экрана, backend выбирает ИИ (Gemini / Claude / ChatGPT),
проверяет решение детерминированной политикой и возвращает ОДНО действие. Backend сам ничего
не исполняет: действие выполняет Android после подтверждения пользователя.
"""
from __future__ import annotations

import logging
import secrets

from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from agent.core import Agent, AgentError
from agent.session import SessionNotFound
from config import Settings, load_settings
from providers import ProviderRegistry
from schemas import CreateSessionRequest, PlanResponse, SessionCreated, StepRequest, StepResponse, TaskRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

VERSION = "0.3.0"
# Скриншот приходит в base64 (+33%) внутри JSON вместе с деревом узлов — запас под остальное тело.
BODY_OVERHEAD_BYTES = 256_000


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Отсекает слишком большие тела запросов (по Content-Length и по фактически принятым байтам)."""

    def __init__(self, app, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.max_bytes:
            await self._reject(scope, receive, send)
            return

        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:  # если ответ уже пошёл, поздно менять статус
                await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope, receive, send) -> None:
        response = JSONResponse({"detail": "Request body is too large"}, status_code=413)
        await response(scope, receive, send)


def _bearer_ok(authorization: str | None, expected: str) -> bool:
    if not authorization or not authorization.startswith("Bearer "):
        return False
    return secrets.compare_digest(authorization[7:].encode(), expected.encode())


def create_app(settings: Settings | None = None, registry: ProviderRegistry | None = None) -> FastAPI:
    settings = settings or load_settings()
    registry = registry or ProviderRegistry(settings)
    agent = Agent(settings, registry)

    app = FastAPI(title="Skydive AI Backend", version=VERSION)
    app.add_middleware(
        BodyLimitMiddleware, max_bytes=settings.max_screenshot_bytes * 4 // 3 + BODY_OVERHEAD_BYTES)
    app.state.agent = agent

    def require_token(authorization: str | None = Header(default=None)) -> None:
        if not settings.api_token:
            raise HTTPException(status_code=503, detail="Backend authentication is not configured")
        if not _bearer_ok(authorization, settings.api_token):
            raise HTTPException(status_code=401, detail="Invalid or missing device token")

    @app.exception_handler(AgentError)
    async def agent_error(_: Request, exc: AgentError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(SessionNotFound)
    async def session_not_found(_: Request, __: SessionNotFound):
        return JSONResponse({"detail": "Session not found or expired"}, status_code=404)

    @app.get("/health")
    async def health():
        """Без секретов: только факт, настроен ли провайдер, и его модель."""
        return {
            "status": "ok",
            "version": VERSION,
            "authentication_configured": bool(settings.api_token),
            "confirm_mode": settings.confirm_mode,
            "provider_order": list(settings.provider_order),
            "providers": registry.status(),
        }

    @app.post("/v1/sessions", response_model=SessionCreated, dependencies=[Depends(require_token)])
    async def create_session(req: CreateSessionRequest):
        return agent.create_session(req)

    @app.post("/v1/sessions/{session_id}/step", response_model=StepResponse, dependencies=[Depends(require_token)])
    async def step(session_id: str, req: StepRequest | None = Body(default=None)):
        return await agent.step(session_id, req or StepRequest())

    @app.delete("/v1/sessions/{session_id}", dependencies=[Depends(require_token)])
    async def cancel(session_id: str):
        return {"cancelled": agent.cancel(session_id)}

    @app.post("/plan", response_model=PlanResponse, dependencies=[Depends(require_token)])
    async def plan(req: TaskRequest):
        """Один ход без экрана. Ничего не исполняется; действие всегда требует подтверждения."""
        resp = await agent.plan_once(req.task, req.device, req.provider)
        return PlanResponse(
            status=resp.status, provider=resp.provider, message=resp.message,
            actions=[resp.action] if resp.action else [],
        )

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        """Задел под будущий транспорт. Только с токеном; задачи по нему пока не исполняются."""
        if not settings.api_token or not _bearer_ok(ws.headers.get("authorization"), settings.api_token):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while True:
                message = await ws.receive_json()
                if isinstance(message, dict) and message.get("type") == "ping":
                    await ws.send_json({"type": "pong"})
                else:
                    await ws.send_json({"type": "error", "message": "Use the HTTP /v1/sessions API."})
        except WebSocketDisconnect:
            return

    return app


load_dotenv()
app = create_app()
