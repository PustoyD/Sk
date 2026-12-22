"""
Детерминированный слой безопасности. Модель только ПРЕДЛАГАЕТ; решает этот код:
  1. screen_guard   — какие экраны агент вообще не анализирует (до обращения к ИИ);
  2. resolve_action — проверка и «привязка» действия к реальному экрану;
  3. риск и подтверждение — модель может поднять риск, но не понизить его.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
import uuid

from providers.base import ImageInput
from schemas import (
    SCREEN_ACTIONS, Action, ActionKind, ModelAction, Observation, Risk, ScreenInfo, UiNode,
)

SYSTEM_DIALOG_PACKAGES = frozenset({
    "com.android.permissioncontroller", "com.google.android.permissioncontroller",
    "com.android.packageinstaller", "com.google.android.packageinstaller",
})
CAPTCHA_RE = re.compile(r"captcha|recaptcha|hcaptcha|я не робот|не робот|i'?m not a robot|are you human", re.I)

HIGH_RE = re.compile(
    r"оплат|купи|покуп|заказ|оформи|перевед|перевод|отправ|удал|очист|стер|сброс|формат|установ|публик|подпис"
    r"|разреш|предостав|\b(?:pay|payment|buy|purchase|order|checkout|transfer|send|delete|remove|erase|wipe"
    r"|reset|install|uninstall|publish|post|subscribe|allow|grant)\b|clear data|sign ?out|log ?out",
    re.I,
)
MEDIUM_RE = re.compile(
    r"подтверд|принять|соглас|продолж|далее|сохран|войти|выйти|отключ|включ"
    r"|\b(?:accept|agree|confirm|continue|next|submit|save|sign in|login|log in|disable|enable)\b",
    re.I,
)
_CARD_CANDIDATE = re.compile(r"(?:\d[ -]?){13,19}")
_APP_NAME_RE = re.compile(r"^[\w.\-+&'’() ]{1,100}$")


def tr(locale: str, ru: str, en: str) -> str:
    return ru if (locale or "ru").lower().startswith("ru") else en


class DecisionRejected(Exception):
    """
    Решение модели не принято. feedback — подсказка модели для повторной попытки.
    hard=True — нарушение правил безопасности: если и повтор нарушает их, сессия получает status=blocked.
    """

    def __init__(self, feedback: str, *, user_message: str | None = None, hard: bool = False) -> None:
        super().__init__(feedback)
        self.feedback = feedback
        self.user_message = user_message or feedback
        self.hard = hard


# ------------------------------------------------------------------ экран
def package_is_sensitive(package: str | None, hints: tuple[str, ...]) -> bool:
    pkg = (package or "").lower()
    return bool(pkg) and any(h in pkg for h in hints)


def screen_guard(obs: Observation, hints: tuple[str, ...]) -> str | None:
    """Код причины, по которой экран нельзя отдавать ИИ, либо None."""
    if obs.secure_screen:
        return "secure_screen"
    if package_is_sensitive(obs.package, hints):
        return "sensitive_app"
    if (obs.package or "") in SYSTEM_DIALOG_PACKAGES:
        return "system_dialog"
    for node in obs.nodes:
        if CAPTCHA_RE.search(f"{node.text or ''} {node.desc or ''}"):
            return "captcha"
    return None


def guard_message(code: str, locale: str, package: str | None) -> str:
    msgs = {
        "secure_screen": (
            "Это защищённый экран — я его не анализирую. Выполни шаг сам и нажми «Продолжить».",
            "This is a protected screen, so I don't analyse it. Do this step yourself, then press Continue.",
        ),
        "sensitive_app": (
            f"Экран приложения {package} может содержать платёжные или секретные данные — я его не читаю "
            "и не отправляю в ИИ. Выполни шаг сам и нажми «Продолжить».",
            f"The {package} screen may contain payment or secret data, so I don't read it or send it to an AI. "
            "Do this step yourself, then press Continue.",
        ),
        "system_dialog": (
            "Это системный диалог безопасности (разрешения/установка). Выбор должен сделать ты сам.",
            "This is a system security dialog (permissions/installation). You need to choose yourself.",
        ),
        "captcha": (
            "На экране проверка «я не робот». Я её не прохожу — сделай это сам и нажми «Продолжить».",
            "There is a human-verification check. I don't solve those — do it yourself, then press Continue.",
        ),
    }
    ru, en = msgs[code]
    return tr(locale, ru, en)


def sanitize_observation(obs: Observation) -> Observation:
    """Копия наблюдения без содержимого паролей и без символов, ломающих разметку промпта."""
    clean = obs.model_copy(deep=True)
    for node in clean.nodes:
        if node.password:
            node.text = node.desc = None
        else:
            node.text = _strip(node.text)
            node.desc = _strip(node.desc)
    return clean


def _strip(value: str | None) -> str | None:
    return value.replace("<", "‹").replace(">", "›") if value else value


def prepare_image(obs: Observation, max_bytes: int) -> tuple[ImageInput | None, list[str]]:
    """Скриншот уходит во внешнюю модель только если на экране нет полей пароля и он не слишком большой."""
    if not obs.screenshot_b64:
        return None, []
    if obs.secure_screen or any(n.password for n in obs.nodes):
        return None, ["screenshot_dropped_sensitive"]
    if len(obs.screenshot_b64) > max_bytes * 4 // 3 + 16:
        return None, ["screenshot_dropped_too_large"]
    try:
        data = base64.b64decode(obs.screenshot_b64, validate=True)
    except (binascii.Error, ValueError):
        return None, ["screenshot_dropped_invalid"]
    if len(data) > max_bytes:
        return None, ["screenshot_dropped_too_large"]
    return ImageInput(data=data, mime_type=obs.screenshot_mime), []


def screen_signature(obs: Observation | None) -> str:
    if obs is None:
        return "none"
    h = hashlib.sha1((obs.package or "").encode())
    for n in obs.nodes[:150]:
        h.update(f"{n.cls}|{n.text}|{n.desc}|{n.bounds}".encode())
    if not obs.nodes and obs.screenshot_b64:
        h.update(obs.screenshot_b64[:20000].encode())
    return h.hexdigest()[:12]


# ------------------------------------------------------------------ вспомогательное
def node_label(node: UiNode) -> str:
    return (node.text or node.desc or (node.res_id or "").split("/")[-1] or node.cls or f"#{node.id}").strip()[:80]


def _center(node: UiNode) -> tuple[int, int]:
    left, top, right, bottom = node.bounds
    return (left + right) // 2, (top + bottom) // 2


def _node_at(nodes: list[UiNode], x: int, y: int) -> UiNode | None:
    best, best_area = None, None
    for n in nodes:
        left, top, right, bottom = n.bounds
        if left <= x <= right and top <= y <= bottom:
            area = max(1, (right - left) * (bottom - top))
            if best_area is None or area < best_area:
                best, best_area = n, area
    return best


def _check_point(x: int | None, y: int | None, screen: ScreenInfo | None, what: str) -> None:
    if x is None or y is None:
        raise DecisionRejected(f"{what} needs both x and y.")
    if screen and (x >= screen.width or y >= screen.height):
        raise DecisionRejected(f"{what} ({x},{y}) is outside the screen {screen.width}x{screen.height}.")


def luhn_ok(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        flip = not flip
    return total % 10 == 0


def looks_like_card_number(text: str) -> bool:
    for match in _CARD_CANDIDATE.findall(text):
        digits = re.sub(r"\D", "", match)
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            return True
    return False


def action_key(a: Action) -> str:
    return "|".join(str(v) for v in (a.kind.value, a.node_id, a.x, a.y, a.x2, a.y2, a.direction, a.text, a.app, a.setting))


def describe(a: Action) -> str:
    """Краткая запись действия для истории в промпте."""
    parts = [a.kind.value]
    if a.target_label:
        parts.append(f'"{a.target_label}"')
    if a.node_id is not None:
        parts.append(f"[{a.node_id}]")
    if a.kind == ActionKind.type_text and a.text is not None:
        parts.append(f"text_len={len(a.text)}")  # сам введённый текст в историю не кладём
    for v in (a.direction, a.app, a.setting):
        if v:
            parts.append(getattr(v, "value", v))
    return " ".join(parts)


# ------------------------------------------------------------------ главная проверка
def resolve_action(
    ma: ModelAction,
    *,
    obs: Observation | None,
    screen: ScreenInfo | None,
    confirm_mode: str,
    locale: str,
) -> tuple[Action, list[str]]:
    """Проверить действие модели, привязать к реальному экрану, назначить риск и подтверждение."""
    kind = ma.kind
    if kind in (ActionKind.ask_user, ActionKind.finish):
        raise ValueError("terminal actions are handled by the agent, not resolved here")

    if kind in SCREEN_ACTIONS and obs is None:
        raise DecisionRejected(
            "This action needs the current screen, but no screen observation was provided. "
            "Use ask_user, or an action that does not need a screen (open_app, open_settings, back, home, wait)."
        )

    nodes = obs.nodes if obs else []
    by_id = {n.id: n for n in nodes}
    scr = (obs.screen if obs and obs.screen else None) or screen
    x, y, x2, y2 = ma.x, ma.y, ma.x2, ma.y2
    label: str | None = None
    target: UiNode | None = None

    if kind == ActionKind.tap:
        if ma.node_id is not None:
            target = by_id.get(ma.node_id)
            if target is None:
                raise DecisionRejected(f"node_id {ma.node_id} is not in the current UI tree.")
            if target.bounds[2] <= target.bounds[0] or target.bounds[3] <= target.bounds[1]:
                raise DecisionRejected(f"node {ma.node_id} has empty bounds and cannot be tapped.")
            x, y = _center(target)
        else:
            _check_point(x, y, scr, "tap")
            target = _node_at(nodes, x, y)  # type: ignore[arg-type]
        label = node_label(target) if target else f"({x},{y})"

    elif kind == ActionKind.swipe:
        _check_point(x, y, scr, "swipe start")
        _check_point(x2, y2, scr, "swipe end")
        label = f"({x},{y})→({x2},{y2})"

    elif kind == ActionKind.scroll:
        if ma.direction is None:
            raise DecisionRejected("scroll needs a direction (up/down/left/right).")
        if ma.node_id is not None:
            target = by_id.get(ma.node_id)
            if target is None:
                raise DecisionRejected(f"node_id {ma.node_id} is not in the current UI tree.")
            x, y = _center(target)
        label = ma.direction.value

    elif kind == ActionKind.type_text:
        if not ma.text:
            raise DecisionRejected("type_text needs non-empty text.")
        focused = next((n for n in nodes if n.focused and n.editable), None)
        if ma.node_id is not None:
            target = by_id.get(ma.node_id)
            if target is None:
                raise DecisionRejected(f"node_id {ma.node_id} is not in the current UI tree.")
            x, y = _center(target)
        else:
            target = focused
            if target is None:
                raise DecisionRejected("No input field is focused. Tap the field first (or pass its node_id).")
        # Пароли и платёжные реквизиты агент не вводит никогда.
        if target.password or any(n.password and n.focused for n in nodes):
            raise DecisionRejected(
                "Typing into a password field is forbidden. Use ask_user and let the user enter it.",
                user_message=tr(locale, "Пароль нужно ввести самому — я это не делаю.",
                                "You need to enter the password yourself — I don't do that."),
                hard=True,
            )
        if looks_like_card_number(ma.text):
            raise DecisionRejected(
                "Typing payment card numbers is forbidden. Use ask_user and let the user enter them.",
                user_message=tr(locale, "Номер банковской карты нужно ввести самому — я это не делаю.",
                                "You need to enter card numbers yourself — I don't do that."),
                hard=True,
            )
        label = node_label(target)

    elif kind == ActionKind.open_app:
        app = (ma.app or "").strip()
        if not app or not _APP_NAME_RE.match(app):
            raise DecisionRejected("open_app needs an app label or package name (letters, digits, . - + only).")
        ma.app = app
        label = app

    elif kind == ActionKind.open_settings:
        if ma.setting is None:
            raise DecisionRejected("open_settings needs a `setting` value from the allowed list.")
        label = ma.setting

    elif kind == ActionKind.wait:
        ma.duration_ms = ma.duration_ms or 1500

    # --------- риск: модель может только повысить
    risk = ma.risk
    base = {ActionKind.type_text: Risk.medium}.get(kind, Risk.low)
    risk = _max_risk(risk, base)
    probe = f"{label or ''} {(target.desc or '') if target else ''} {ma.reason}"
    if kind in (ActionKind.tap, ActionKind.type_text):
        if HIGH_RE.search(probe):
            risk = Risk.high
        elif MEDIUM_RE.search(probe):
            risk = _max_risk(risk, Risk.medium)

    warnings: list[str] = []
    if risk == Risk.high:
        warnings.append(tr(locale,
                           f"Действие может быть необратимым или затрагивать деньги/сообщения/данные: «{label}».",
                           f"This may be irreversible or affect money, messages or data: “{label}”."))

    requires = True if (confirm_mode == "all" or risk == Risk.high) else risk != Risk.low

    action = Action(
        id=uuid.uuid4().hex[:12], kind=kind, node_id=ma.node_id, x=x, y=y, x2=x2, y2=y2,
        text=ma.text if kind == ActionKind.type_text else None,
        direction=ma.direction, app=ma.app, setting=ma.setting, duration_ms=ma.duration_ms,
        target_label=label, reason=ma.reason, risk=risk, requires_confirmation=requires,
    )
    return action, warnings


_ORDER = {Risk.low: 0, Risk.medium: 1, Risk.high: 2}


def _max_risk(a: Risk, b: Risk) -> Risk:
    return a if _ORDER[a] >= _ORDER[b] else b
