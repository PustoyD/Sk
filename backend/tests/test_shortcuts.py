import pytest

from agent.shortcuts import match_shortcut


@pytest.mark.parametrize("task,kind,extra", [
    ("Открой настройки", "open_settings", ("setting", "main")),
    ("открой настройки Wi-Fi", "open_settings", ("setting", "wifi")),
    ("Пожалуйста, открой настройки bluetooth.", "open_settings", ("setting", "bluetooth")),
    ("open settings battery", "open_settings", ("setting", "battery")),
    ("домой", "home", None),
    ("вернись назад", "back", None),
    ("Открой Telegram", "open_app", ("app", "Telegram")),
    ("запусти приложение Камера", "open_app", ("app", "Камера")),
])
def test_simple_commands_are_handled_locally(task, kind, extra):
    action = match_shortcut(task)
    assert action is not None and action.kind.value == kind
    if extra:
        assert getattr(action, extra[0]) == extra[1]


@pytest.mark.parametrize("task", [
    "Открой почту и напиши письмо маме",          # составная задача
    "открой настройки и включи тёмную тему",      # составная задача
    "открой настройки принтера",                  # неизвестный раздел → пусть решает модель
    "Открой Chrome, найди погоду в Москве",
    "Найди в настройках режим экономии",
    "",
])
def test_compound_or_unknown_goes_to_model(task):
    assert match_shortcut(task) is None
