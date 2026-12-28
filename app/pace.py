"""Локальные замеры и настройки рассказчика. Текст в замеры не попадает."""
from collections import deque
from functools import lru_cache
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import storage
from .access import require_editor
from .config import config
from .llm import estimate_tokens, llm, provider_chain

router = APIRouter()


@lru_cache(maxsize=64)
def _history(game_id: str) -> deque:
    return deque(maxlen=30)


class Clock:
    def __init__(self, game: dict, kind: str):
        self.game_id = game["id"]
        self.started = self.at = time.perf_counter()
        self.phase = ""
        self.finished = False
        self.row = {"kind": kind, "phases": {}, "first_ms": None}

    def event(self, event: str, data: dict) -> None:
        if self.finished:
            return
        if event in ("token", "hero") and self.row["first_ms"] is None:
            self.row["first_ms"] = round((time.perf_counter() - self.started) * 1000)
        elif event == "phase":
            self.step(data["phase"])
        elif event in ("error", "done"):
            self.finish("ok" if event == "done" else "interrupted" if self.row["first_ms"] is not None else "failed")

    def step(self, phase: str) -> None:
        now = time.perf_counter()
        phases = self.row["phases"]
        if self.phase:
            phases[self.phase] = phases.get(self.phase, 0) + round((now - self.at) * 1000)
        self.at, self.phase = now, phase

    def finish(self, outcome: str = "interrupted") -> None:
        if self.finished:
            return
        self.step("")
        self.row.update(outcome=outcome, total_ms=round((self.at - self.started) * 1000))
        _history(self.game_id).appendleft(self.row)
        self.finished = True


def model() -> str:
    return (config.external_model if provider_chain("text")[0] == "external" else llm.local_model)[:180]


class ProfileReq(BaseModel):
    context: int = Field(default=8192, ge=2048, le=262144)
    tokens: int = Field(default=650, ge=150, le=2000)
    temperature: float = Field(default=0.85, ge=0, le=2)
    top_p: float = Field(default=0.95, ge=0.01, le=1)
    reset: bool = False


def settings(game: dict) -> dict:
    profiles = game.get("profiles") or {}
    if not isinstance(profiles, dict) or not profiles:
        return {}
    raw = profiles.get(model())
    if not raw:
        return {}
    try:
        return ProfileReq.model_validate(raw).model_dump(exclude={"reset"})
    except ValueError:
        return {}


def generation(game: dict, tokens: int) -> tuple[int, dict]:
    selected = settings(game)
    return selected.get("tokens", tokens), selected or game.get("sampler") or {}


def window(game: dict) -> int:
    return min(config.llm_max_context, settings(game).get("context", config.llm_max_context))


def fit(game: dict, history: list[dict]) -> list[dict]:
    """Сохраняем системное сообщение с фактами и заметкой, а также последние две реплики."""
    if len(history) <= 3:
        return history
    reserve = settings(game).get("tokens", {"short": 350, "long": 1000}.get(game.get("length"), 650))
    remaining = window(game) - reserve - 512 - estimate_tokens(history[0]["content"])
    start = len(history)
    for i in range(len(history) - 1, 0, -1):
        remaining -= estimate_tokens(history[i]["content"]) + 6
        if remaining < 0 and i < len(history) - 2:
            break
        start = i
    return history[:1] + history[start:]


def _game(game_id: str) -> dict:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "Партия не найдена")
    return game


@router.get("/api/games/{game_id}/pace")
def pace_info(game_id: str) -> dict:
    game = _game(game_id)
    return {"turns": list(_history(game_id)), "profile": settings(game), "model": model(),
            "limit": config.llm_max_context, "helper": bool(config.service_port)}


@router.put("/api/games/{game_id}/pace")
async def set_profile(game_id: str, req: ProfileReq, request: Request) -> dict:
    game = _game(game_id)
    require_editor(game, request)
    profiles = dict(game.get("profiles") or {})
    key = model()
    if req.reset:
        profiles.pop(key, None)
    else:
        profiles[key] = req.model_dump(exclude={"reset"})
    game["profiles"] = profiles
    storage.save(game)
    return pace_info(game_id)
