"""
Агент: один вызов step() = один ход цикла «наблюдение → решение → действие».
Backend ничего не исполняет: он возвращает ОДНО проверенное действие, Android показывает его
пользователю, исполняет после подтверждения и присылает результат со следующим наблюдением.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from config import Settings
from providers import NoProviderAvailable, ProviderError, ProviderRegistry, extract_json
from schemas import (
    TERMINAL_ACTIONS, Action, ActionKind, CreateSessionRequest, ModelDecision, SessionCreated,
    StepRequest, StepResponse, decision_json_schema,
)

from .policy import (
    DecisionRejected, action_key, describe, guard_message, prepare_image, resolve_action,
    sanitize_observation, screen_guard, screen_signature, tr,
)
from .prompt import SYSTEM_PROMPT, build_user_prompt
from .session import HistoryItem, Session, SessionNotFound, SessionStore
from .shortcuts import match_shortcut

log = logging.getLogger("skydive.agent")

LOOP_REPEATS = 3  # столько одинаковых действий подряд на неизменном экране = зацикливание


class AgentError(Exception):
    status_code = 500

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class StepConflict(AgentError):
    status_code = 409


class AgentUnavailable(AgentError):
    status_code = 503


class AgentFailed(AgentError):
    status_code = 502


@dataclass
class Decided:
    provider: str
    model: str | None
    decision: ModelDecision | None = None
    action: Action | None = None
    warnings: list[str] = field(default_factory=list)
    blocked_message: str | None = None


_WARNINGS = {
    "screenshot_dropped_sensitive": ("Скриншот не отправлен в ИИ: на экране есть защищённые данные.",
                                     "Screenshot was not sent to the AI: the screen holds protected data."),
    "screenshot_dropped_too_large": ("Скриншот слишком большой и не отправлен.", "Screenshot is too large and was not sent."),
    "screenshot_dropped_invalid": ("Скриншот повреждён и не отправлен.", "Screenshot is invalid and was not sent."),
}


class Agent:
    def __init__(self, settings: Settings, registry: ProviderRegistry, store: SessionStore | None = None) -> None:
        self.settings = settings
        self.registry = registry
        self.store = store or SessionStore(settings.session_ttl_s)

    # ------------------------------------------------------------ жизненный цикл
    def create_session(self, req: CreateSessionRequest) -> SessionCreated:
        try:
            chain = self.registry.chain(req.provider)  # fail fast: выбранный провайдер должен быть настроен
        except NoProviderAvailable as exc:
            raise AgentUnavailable(f"AI provider is not configured: {exc.requested}") from exc
        s = self.store.create(
            task=req.task.strip(), device=req.device, provider=req.provider, locale=req.locale, screen=req.screen
        )
        return SessionCreated(session_id=s.id, max_steps=self.settings.max_steps, provider=chain[0].name)

    def cancel(self, session_id: str) -> bool:
        return self.store.delete(session_id)

    async def step(self, session_id: str, req: StepRequest) -> StepResponse:
        session = self.store.get(session_id)  # SessionNotFound → 404 в app.py
        async with session.lock:
            if session.closed:
                raise StepConflict("session is finished")
            self._apply_result(session, req)
            session.step += 1
            started = time.monotonic()
            resp = await self._decide(session, req)
            self.store.touch(session)
            log.info(
                "step session=%s n=%d provider=%s status=%s kind=%s risk=%s ms=%d",
                session.id[:8], session.step, resp.provider, resp.status,
                resp.action.kind.value if resp.action else "-",
                resp.action.risk.value if resp.action else "-",
                int((time.monotonic() - started) * 1000),
            )
            return resp

    async def plan_once(self, task: str, device: str, provider: str) -> StepResponse:
        """Совместимость с /plan из v0.2: один ход без наблюдения экрана."""
        created = self.create_session(CreateSessionRequest(task=task, device=device, provider=provider))  # type: ignore[arg-type]
        try:
            return await self.step(created.session_id, StepRequest())
        finally:
            self.cancel(created.session_id)

    # ------------------------------------------------------------ шаги
    def _apply_result(self, session: Session, req: StepRequest) -> None:
        res = req.last_result
        if session.pending is None:
            if res is not None:
                raise StepConflict("no action is awaiting a result")
        else:
            if res is None:
                raise StepConflict("result of the previous action is required")
            if res.action_id != session.pending.id:
                raise StepConflict("action_id does not match the pending action")
            item = session.history[-1]
            item.status, item.detail = res.status, res.detail
            session.pending = None
        if req.user_reply:
            session.history.append(HistoryItem(session.step, "user_reply", "ok", req.user_reply[:300]))

    async def _decide(self, session: Session, req: StepRequest) -> StepResponse:
        cfg, loc = self.settings, session.locale

        if session.step > cfg.max_steps:
            return self._finish(session, "failed", "local", None, tr(
                loc, f"Достигнут лимит шагов ({cfg.max_steps}). Остановился — уточни задачу или начни заново.",
                f"Step limit reached ({cfg.max_steps}). Stopping — refine the task or start over."))

        # 1) Быстрая команда без ИИ
        if session.step == 1 and not req.user_reply:
            shortcut = match_shortcut(session.task)
            if shortcut is not None:
                action, warns = resolve_action(
                    shortcut, obs=None, screen=session.screen, confirm_mode=cfg.confirm_mode, locale=loc)
                session.shortcut_active = True
                return self._propose(session, action, warns, "local", None, shortcut.reason)
        if session.shortcut_active:
            session.shortcut_active = False
            if session.history and session.history[-1].status == "ok":
                return self._finish(session, "done", "local", None, tr(loc, "Готово.", "Done."))
            # быстрый путь не сработал — дальше решает модель, она видит это в истории

        # 2) Охрана экрана — до любых обращений к ИИ
        obs, image, warnings = req.observation, None, []
        if obs is not None:
            code = screen_guard(obs, cfg.sensitive_hints)
            if code:
                return StepResponse(
                    session_id=session.id, step=session.step, status="blocked", provider="local",
                    message=guard_message(code, loc, obs.package))
            obs = sanitize_observation(obs)
            image, codes = prepare_image(obs, cfg.max_screenshot_bytes)
            warnings = [tr(loc, *_WARNINGS[c]) for c in codes]

        # 3) Решение модели (с проверкой, повтором и fallback)
        decided = await self._ask_models(session, obs, image, req.user_reply)
        warnings += decided.warnings
        if decided.blocked_message:
            return StepResponse(
                session_id=session.id, step=session.step, status="blocked", provider=decided.provider,
                model=decided.model, message=decided.blocked_message, warnings=warnings)

        decision = decided.decision
        assert decision is not None
        kind = decision.action.kind
        note = (decision.message or decision.action.reason or "").strip()

        if kind == ActionKind.ask_user:
            question = (decision.action.text or note or tr(loc, "Что делать дальше?", "What should I do next?")).strip()
            session.history.append(HistoryItem(session.step, f'ask_user "{question[:150]}"', "ok"))
            return StepResponse(
                session_id=session.id, step=session.step, status="ask_user", provider=decided.provider,
                model=decided.model, message=question, warnings=warnings)

        if kind == ActionKind.finish:
            ok = decision.action.success is not False
            text = (decision.action.text or note or tr(loc, "Готово.", "Done.")).strip()
            return self._finish(session, "done" if ok else "failed", decided.provider, decided.model, text, warnings)

        # 4) Защита от зацикливания
        action = decided.action
        assert action is not None
        entry = (action_key(action), screen_signature(obs))
        if session.trace[-(LOOP_REPEATS - 1):] == [entry] * (LOOP_REPEATS - 1):
            return StepResponse(
                session_id=session.id, step=session.step, status="ask_user", provider=decided.provider,
                model=decided.model, warnings=warnings,
                message=tr(loc, "Я зациклился: одно и то же действие без изменений на экране. Подскажи, как действовать дальше.",
                           "I'm going in circles: the same action with no change on screen. How should I proceed?"))
        session.trace.append(entry)
        return self._propose(session, action, warnings, decided.provider, decided.model, note)

    async def _ask_models(self, session: Session, obs, image, user_reply: str | None) -> Decided:
        try:
            chain = self.registry.chain(session.provider)
        except NoProviderAvailable as exc:
            raise AgentUnavailable(f"AI provider is not configured: {exc.requested}") from exc

        cfg, schema = self.settings, decision_json_schema()
        failures: list[str] = []

        for provider in chain:
            feedback: str | None = None
            rejection: DecisionRejected | None = None
            for _attempt in range(2):  # 1 попытка + 1 повтор с объяснением ошибки
                prompt = build_user_prompt(
                    session, obs=obs, user_reply=user_reply, history_window=cfg.history_window,
                    max_steps=cfg.max_steps, has_image=image is not None, feedback=feedback)
                try:
                    raw = await provider.complete_json(system=SYSTEM_PROMPT, user_text=prompt, image=image, schema=schema)
                except ProviderError as exc:
                    self.registry.mark_failed(provider.name)
                    failures.append(f"{provider.name}: {exc.reason}")
                    rejection = None
                    break  # сбой сервиса → сразу следующий провайдер
                try:
                    decision = ModelDecision.model_validate(extract_json(raw))
                    if decision.action.kind in TERMINAL_ACTIONS:
                        return Decided(provider.name, provider.model, decision)
                    action, warns = resolve_action(
                        decision.action, obs=obs, screen=session.screen,
                        confirm_mode=cfg.confirm_mode, locale=session.locale)
                    return Decided(provider.name, provider.model, decision, action, warns)
                except DecisionRejected as rej:
                    feedback, rejection = rej.feedback, rej
                except ValueError as exc:  # битый JSON или несоответствие схеме
                    feedback, rejection = f"Invalid JSON or schema: {str(exc)[:200]}", None
            else:
                # обе попытки получили отказ политики (не сбой сервиса)
                if rejection is not None and rejection.hard:
                    # нарушение безопасности: другая модель предложит то же самое — останавливаемся
                    return Decided(provider.name, provider.model, blocked_message=rejection.user_message)
                failures.append(f"{provider.name}: invalid_decision")

        raise AgentFailed("AI providers failed: " + "; ".join(failures))

    # ------------------------------------------------------------ ответы
    def _propose(self, session: Session, action: Action, warnings: list[str], provider: str,
                 model: str | None, message: str) -> StepResponse:
        session.pending = action
        session.history.append(HistoryItem(session.step, describe(action)))
        return StepResponse(
            session_id=session.id, step=session.step, status="proposal", provider=provider, model=model,
            message=message or action.reason, action=action, warnings=warnings)

    def _finish(self, session: Session, status: str, provider: str, model: str | None, message: str,
                warnings: list[str] | None = None) -> StepResponse:
        session.closed = True
        return StepResponse(
            session_id=session.id, step=session.step, status=status, provider=provider,  # type: ignore[arg-type]
            model=model, message=message, warnings=warnings or [])


__all__ = ["Agent", "AgentError", "AgentFailed", "AgentUnavailable", "StepConflict", "SessionNotFound"]
