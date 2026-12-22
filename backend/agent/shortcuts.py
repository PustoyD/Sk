"""
Быстрые команды: простые однозначные просьбы выполняются без ИИ — дешевле, быстрее
и предсказуемее. Совпадение только по ВСЕЙ фразе; всё составное («открой почту и напиши…»)
уходит модели.
"""
from __future__ import annotations

import re

from schemas import ActionKind, ModelAction

_PREFIX = r"^(?:(?:пожалуйста|please)[\s,]+)?"
_OPEN = r"(?:открой|открыть|запусти|запустить|зайди\s+в|open|launch|start)"
_SETTINGS_WORD = r"(?:настройки|настройки\s+телефона|settings)"

_SETTINGS_MAP: tuple[tuple[str, str], ...] = (
    (r"wi-?fi|вай-?фай", "wifi"),
    (r"bluetooth|блютуз|блютус", "bluetooth"),
    (r"экран\w*|дисплей\w*|яркост\w*|display|screen", "display"),
    (r"звук\w*|громкост\w*|sound|volume", "sound"),
    (r"батаре\w*|заряд\w*|battery", "battery"),
    (r"приложени\w*|apps?", "apps"),
    (r"геолокаци\w*|местоположени\w*|location", "location"),
    (r"сет[ьи]|интернет|network", "network"),
    (r"язык\w*|language", "language"),
    (r"дат[аы]\s+и\s+время|время|date|time", "date"),
    (r"памят\w*|хранилищ\w*|storage", "storage"),
    (r"специальн\w+\s+возможност\w+|accessibility", "accessibility"),
)

_RE_SETTINGS = re.compile(rf"{_PREFIX}{_OPEN}\s+{_SETTINGS_WORD}(?:\s+(?P<what>[\w\- ]{{1,40}}?))?\s*[.!]?$", re.I)
_RE_HOME = re.compile(rf"{_PREFIX}(?:(?:перейди|вернись|иди)\s+)?(?:на\s+главный\s+экран|домой|на\s+рабочий\s+стол|go\s+home|home)\s*[.!]?$", re.I)
_RE_BACK = re.compile(rf"{_PREFIX}(?:вернись\s+)?назад\s*[.!]?$|{_PREFIX}go\s+back\s*[.!]?$", re.I)
_RE_APP = re.compile(rf"{_PREFIX}{_OPEN}\s+(?:приложение\s+|app\s+)?(?P<app>[\w.+\- ]{{1,40}}?)\s*[.!]?$", re.I)

# Слова, которые означают составную задачу — тогда это не «просто открыть приложение».
_COMPOUND = re.compile(r"(?:\s|,)(?:и|а|потом|затем|после|then|and|чтобы|для|с\s+помощью|в\s+котором)(?:\s|,)|[,;:]", re.I)


def _settings_key(what: str | None) -> str | None:
    if not what or not what.strip():
        return "main"
    what = what.strip()
    for pattern, key in _SETTINGS_MAP:
        if re.fullmatch(pattern, what, re.I):
            return key
    return None


def match_shortcut(task: str) -> ModelAction | None:
    text = " ".join(task.strip().split())
    if not text or len(text) > 80:
        return None

    if _RE_HOME.match(text):
        return ModelAction(kind=ActionKind.home, reason="Команда пользователя: домой")
    if _RE_BACK.match(text):
        return ModelAction(kind=ActionKind.back, reason="Команда пользователя: назад")

    m = _RE_SETTINGS.match(text)
    if m:
        key = _settings_key(m.group("what"))
        if key:
            return ModelAction(kind=ActionKind.open_settings, setting=key, reason="Открыть системные настройки")
        return None  # «открой настройки чего-то сложного» — пусть решает модель

    m = _RE_APP.match(text)
    if m:
        app = m.group("app").strip()
        if _COMPOUND.search(f" {app} ") or len(app.split()) > 3:
            return None
        if re.fullmatch(_SETTINGS_WORD, app, re.I):
            return ModelAction(kind=ActionKind.open_settings, setting="main", reason="Открыть системные настройки")
        return ModelAction(kind=ActionKind.open_app, app=app, reason=f"Открыть приложение «{app}»")
    return None
