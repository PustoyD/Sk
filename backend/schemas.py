"""Схемы протокола Android ↔ backend и формат решения модели."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ActionKind(str, Enum):
    tap = "tap"
    swipe = "swipe"
    scroll = "scroll"
    type_text = "type_text"
    open_app = "open_app"
    open_settings = "open_settings"
    back = "back"
    home = "home"
    wait = "wait"
    ask_user = "ask_user"
    finish = "finish"


# Действия, которым нужен свежий снимок экрана (координаты/узлы/фокус).
SCREEN_ACTIONS = frozenset({ActionKind.tap, ActionKind.swipe, ActionKind.scroll, ActionKind.type_text})
# Действия, которые завершают ход без команды устройству.
TERMINAL_ACTIONS = frozenset({ActionKind.ask_user, ActionKind.finish})


class Risk(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class Direction(str, Enum):
    up = "up"
    down = "down"
    left = "left"
    right = "right"


SettingKey = Literal[
    "main", "wifi", "bluetooth", "display", "sound", "battery", "apps",
    "location", "network", "date", "language", "storage", "accessibility",
]
ProviderChoice = Literal["auto", "gemini", "claude", "openai"]


# ---------------------------------------------------------------- решение модели
class ModelAction(BaseModel):
    """Что модель вправе предложить. Лишние поля игнорируются, значения валидируются."""

    model_config = ConfigDict(extra="ignore")

    kind: ActionKind
    node_id: int | None = Field(default=None, ge=0, le=100_000)
    x: int | None = Field(default=None, ge=0, le=20_000)
    y: int | None = Field(default=None, ge=0, le=20_000)
    x2: int | None = Field(default=None, ge=0, le=20_000)
    y2: int | None = Field(default=None, ge=0, le=20_000)
    text: str | None = Field(default=None, max_length=2000)
    direction: Direction | None = None
    app: str | None = Field(default=None, max_length=100)
    setting: SettingKey | None = None
    duration_ms: int | None = Field(default=None, ge=100, le=5000)
    success: bool | None = None
    risk: Risk = Risk.low
    reason: str = Field(default="", max_length=500)


class ModelDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(default="", max_length=1000)
    action: ModelAction


def decision_json_schema() -> dict:
    """Плоская JSON-схема без $ref — подходит и для tool input_schema у Claude."""
    int_field = {"type": "integer"}
    return {
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "Short note for the user, in the user's language."},
            "action": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": [k.value for k in ActionKind]},
                    "node_id": {**int_field, "description": "id of a node from the current UI tree"},
                    "x": int_field, "y": int_field, "x2": int_field, "y2": int_field,
                    "text": {"type": "string", "description": "type_text: text to type; ask_user: the question; finish: summary"},
                    "direction": {"type": "string", "enum": [d.value for d in Direction]},
                    "app": {"type": "string", "description": "open_app: app label or package name"},
                    "setting": {"type": "string", "enum": list(SettingKey.__args__)},
                    "duration_ms": {"type": "integer", "minimum": 100, "maximum": 5000},
                    "success": {"type": "boolean", "description": "finish only"},
                    "risk": {"type": "string", "enum": [r.value for r in Risk]},
                    "reason": {"type": "string"},
                },
                "required": ["kind", "risk", "reason"],
            },
        },
        "required": ["message", "action"],
    }


# ---------------------------------------------------------------- вход от Android
class ScreenInfo(BaseModel):
    width: int = Field(ge=1, le=20_000)
    height: int = Field(ge=1, le=20_000)


class UiNode(BaseModel):
    id: int = Field(ge=0, le=100_000)
    cls: str | None = Field(default=None, max_length=120)
    text: str | None = Field(default=None, max_length=300)
    desc: str | None = Field(default=None, max_length=300)
    res_id: str | None = Field(default=None, max_length=160)
    bounds: tuple[int, int, int, int]  # left, top, right, bottom
    clickable: bool = False
    editable: bool = False
    scrollable: bool = False
    checked: bool | None = None
    password: bool = False
    focused: bool = False


class Observation(BaseModel):
    package: str | None = Field(default=None, max_length=200)
    screen: ScreenInfo | None = None
    nodes: list[UiNode] = Field(default_factory=list, max_length=300)
    screenshot_b64: str | None = None
    screenshot_mime: Literal["image/jpeg", "image/png", "image/webp"] = "image/jpeg"
    secure_screen: bool = False  # окно с FLAG_SECURE


class LastResult(BaseModel):
    action_id: str = Field(max_length=64)
    status: Literal["ok", "failed", "denied", "cancelled"]
    detail: str | None = Field(default=None, max_length=300)


class CreateSessionRequest(BaseModel):
    task: str = Field(min_length=1, max_length=4000)
    device: Literal["android", "windows"] = "android"
    provider: ProviderChoice = "auto"
    screen: ScreenInfo | None = None
    locale: str = Field(default="ru", max_length=10)


class StepRequest(BaseModel):
    last_result: LastResult | None = None
    user_reply: str | None = Field(default=None, max_length=2000)
    observation: Observation | None = None


# ---------------------------------------------------------------- ответ клиенту
class Action(BaseModel):
    """Проверенное сервером действие, которое Android исполняет после подтверждения."""

    id: str
    kind: ActionKind
    node_id: int | None = None
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    text: str | None = None
    direction: Direction | None = None
    app: str | None = None
    setting: SettingKey | None = None
    duration_ms: int | None = None
    target_label: str | None = None  # человекочитаемая цель — для диалога подтверждения
    reason: str = ""
    risk: Risk = Risk.low
    requires_confirmation: bool = True


StepStatus = Literal["proposal", "ask_user", "blocked", "done", "failed"]


class StepResponse(BaseModel):
    session_id: str
    step: int
    status: StepStatus
    provider: str
    model: str | None = None
    message: str
    action: Action | None = None
    warnings: list[str] = Field(default_factory=list)


class SessionCreated(BaseModel):
    session_id: str
    max_steps: int
    provider: str


# ---------------------------------------------------------------- совместимость с v0.2
class TaskRequest(BaseModel):
    task: str = Field(min_length=1, max_length=4000)
    device: Literal["android", "windows"] = "android"
    provider: ProviderChoice = "auto"


class PlanResponse(BaseModel):
    status: str
    provider: str
    message: str
    actions: list[Action]
