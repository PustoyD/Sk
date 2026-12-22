# Backend: агент Skydive AI (FastAPI)

Python 3.12 (на нём прогнаны тесты). Установка и запуск — в корневом `README.md`.

## API
| Метод | Путь | Назначение |
|---|---|---|
| GET | `/health` | Публичный. Версия, режим подтверждений, какие провайдеры настроены (без секретов) |
| POST | `/v1/sessions` | Создать сессию: `{task, device, provider, screen, locale}` → `{session_id, max_steps, provider}` |
| POST | `/v1/sessions/{id}/step` | Один ход: `{last_result?, user_reply?, observation?}` → `StepResponse` |
| DELETE | `/v1/sessions/{id}` | Закрыть сессию |
| POST | `/plan` | Совместимость с v0.2: один ход без экрана |
| WS | `/ws` | Задел под будущий транспорт; только с токеном, задачи по нему не исполняются |

Все, кроме `/health`, требуют `Authorization: Bearer <SKYDIVE_API_TOKEN>`.

`StepResponse.status`: `proposal` (одно действие на подтверждение), `ask_user` (вопрос пользователю),
`blocked` (экран нельзя анализировать — шаг делает пользователь), `done`, `failed`.

Коды ошибок: 401 неверный токен, 404 сессия не найдена/истекла, 409 нарушен порядок
(после `proposal` обязателен `last_result`), 413 слишком большое тело, 422 неверный формат,
502 все провайдеры не ответили, 503 не настроен токен или выбранный провайдер.

## Устройство
```
app.py              FastAPI: маршруты, токен, лимит тела
schemas.py          протокол Android ↔ backend и формат решения модели
config.py           настройки из .env
agent/core.py       цикл хода: быстрые команды → охрана экрана → ИИ → проверка → действие
agent/policy.py     детерминированная безопасность (экраны, привязка к дереву UI, риск)
agent/prompt.py     общий промпт для всех провайдеров
agent/shortcuts.py  команды без ИИ
agent/session.py    сессии в памяти
providers/          AIProvider + Gemini / Claude / OpenAI + реестр с fallback
tests/              81 тест; сеть не нужна
```

## Добавить ещё одного провайдера
1. Класс-наследник `AIProvider` в `providers/` с методом `complete_json(...)`, возвращающим JSON-текст.
2. Фабрика в `ProviderRegistry._default_factories` и имя в `config.PROVIDER_NAMES`.
3. Поля ключа/модели в `Settings` и `.env.example`; тест формы запроса по образцу `tests/test_providers.py`.

Агент знает только интерфейс `AIProvider`; валидацию и безопасность ответа делает `agent/`, а не провайдер.
