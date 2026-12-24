# -*- coding: utf-8 -*-
"""Сервер для e2e-сценария: настоящее приложение с фейковым движком.

Движка (KoboldCpp) и сети нет — вызовы модели подменены теми же фейками, что и в
stack/test_interrupted.py: стрим мастера, судья проверок, экстрактор состояния.
Сценарий управляет рассказом через служебный маршрут /_e2e/script: что мастер
скажет и на каком слове оборвётся.

Изоляция: партии, бэкапы, герои и достижения живут во временном каталоге,
config.json не пишется, движок сразу отвечает «недоступен» — без тайм-аутов.

Запуск: python stack/e2e/server.py [--port 8470]  (обычно его поднимает run.py)
"""
from __future__ import annotations

import argparse
import asyncio
import atexit
import os
import shutil
import sys
import tempfile
from collections import deque
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SKAZITEL_RECONCILE", "0")   # фоновая сверка моделей движка не нужна

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app import config as cfgmod  # noqa: E402
from app import models_detect  # noqa: E402
import app.engine as engine_mod  # noqa: E402
import app.games as games_mod  # noqa: E402
import app.main as m  # noqa: E402
import app.mp as mp_mod  # noqa: E402
import app.settings as settings_mod  # noqa: E402
import app.turn as t  # noqa: E402
from app.llm import LLMError  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="skazitel_e2e_"))
atexit.register(lambda: shutil.rmtree(WORK, ignore_errors=True))
cfg = cfgmod.config
cfg.saves_dir = WORK                       # реальные saves/ не затрагиваются
cfg.auto_npc_portraits = False             # фоновые портреты сценарию не нужны
cfg.llm_provider = cfg.image_provider = "local"


def _no_config_write(_cfg=None) -> None:
    return None


# Стенд не касается ни одного пользовательского файла — не только сейвов. 24.12.2026 «Применить»
# моделей и настройки со стенда перезаписали НАСТОЯЩИЕ config.json (saves_dir -> временный
# каталог) и stack/models_pick.json (другой мастер): app.engine, app.settings и app.games держат
# собственные ссылки на запись (from .config import save_config), а пути pick и kcpps брались
# из app.models_detect. Подменяем каждую ссылку и уводим каждый путь во временный каталог.
cfgmod.save_config = _no_config_write
for _mod in (engine_mod, settings_mod, games_mod):
    _mod.save_config = _no_config_write
cfgmod.CONFIG_PATH = WORK / "config.json"
models_detect.PICK_PATH = WORK / "stack" / "models_pick.json"
models_detect.MODELS_DIR = WORK / "stack" / "models"   # пусто: стенду нечего применять

EMPTY_STATE = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
               "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}
SCRIPT: deque[dict] = deque()   # что скажет мастер: по одному шагу на вызов стрима
CALLS: list[dict] = []          # журнал: какие шаги реально исполнены


async def narrator(history, **kw) -> str:
    """Стрим мастера по сценарию; fail_after — после скольких слов оборвать ответ."""
    step = SCRIPT.popleft() if SCRIPT else {"text": "Мастер молча смотрит на тебя.", "fail_after": 0}
    CALLS.append(dict(step))
    fail_after = int(step.get("fail_after") or 0)
    for i, word in enumerate(str(step["text"]).split(" ")):
        yield word + " "
        await asyncio.sleep(0.02)            # похоже на настоящий стрим, а не на мгновенный ответ
        if fail_after and i + 1 >= fail_after:
            raise LLMError("e2e: обрыв ответа посреди генерации")


async def no_json(*args, **kw):
    raise LLMError("e2e: неожиданный вызов chat_json — сценарий его не ждёт")


async def judge(history, action):
    return {"needs_check": False, "stat": "dex", "dc": 10, "reason": ""}


async def extract(narrative):
    return dict(EMPTY_STATE)


async def companion(recent, companion_dict):
    return ""


async def choices(*args, **kw):
    return []


# судья и экстрактор подменяются в обоих доменах конвейера: turn и mp держат свои ссылки
m.llm.chat_stream, m.llm.chat_json = narrator, no_json
t.decide_check, t.extract_state, t.companion_action, t.generate_choices = judge, extract, companion, choices
mp_mod.decide_check, mp_mod.extract_state = judge, extract


class _DeadEngine:
    """Движка нет — и не надо ждать тайм-аута: соединение «отказано» сразу."""

    def __init__(self, *args, **kw) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, *args, **kw):
        raise httpx.ConnectError("e2e: движка нет")


engine_mod.httpx = SimpleNamespace(AsyncClient=_DeadEngine, Timeout=httpx.Timeout, HTTPError=httpx.HTTPError)


class ScriptStep(BaseModel):
    text: str
    fail_after: int = 0


class ScriptReq(BaseModel):
    steps: list[ScriptStep]


async def e2e_script(req: ScriptReq) -> dict:
    """Задать сценарий рассказа: по шагу на каждый вызов стрима мастера."""
    SCRIPT.clear()
    CALLS.clear()
    SCRIPT.extend(step.model_dump() for step in req.steps)
    return {"queued": len(SCRIPT)}


async def e2e_calls() -> list[dict]:
    return list(CALLS)


# служебные маршруты — до StaticFiles-монтажа, иначе их перехватит статика
routes = m.app.router.routes
pos = len(routes) - 1
routes.insert(pos, APIRoute("/_e2e/script", e2e_script, methods=["POST"]))
routes.insert(pos, APIRoute("/_e2e/calls", e2e_calls, methods=["GET"]))


def main() -> int:
    ap = argparse.ArgumentParser(description="Сказитель: сервер для e2e-сценария (фейковый движок)")
    ap.add_argument("--port", type=int, default=8470)
    args = ap.parse_args()
    uvicorn.run(m.app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
