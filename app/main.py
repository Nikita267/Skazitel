"""«Сказитель» — сборка приложения: домены подключаются к app до статики.

Маршруты по доменам: engine (модели движка/выгрузка/голос), turn (конвейер
хода), mp (мультиплеер), settings (провайдеры/диагностика), prompts_routes
(редактор промптов), games (партии/правки/экспорты), archive (архив партии в
одном файле), stcard (карточки персонажей SillyTavern), campaign (кампания —
мир из нескольких партий). Правило #1: новый
маршрут объявляется в доменном роутере, а не здесь; StaticFiles-монтаж
всегда последний (см. stack/test_routes.py)."""
from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    from .engine import _engine_reconciler
    task = asyncio.create_task(_engine_reconciler())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Сказитель", lifespan=_lifespan)

# домены подключаются до статики; реэкспорт объектов состояния — для тестов
from . import engine as engine_domain  # noqa: E402
from .gm import build_system_prompt, generate_character  # noqa: E402,F401 — тесты и домены
from .llm import llm  # noqa: E402,F401 — синглтон для тестов/диагностики
from .engine import (_engine_load_plan, _engine_models_pending,  # noqa: E402,F401
                     _engine_reconcile_once, _engine_reload_at, _engine_reload_lock,
                     _sync_engine_load)
app.include_router(engine_domain.router)

from . import turn as turn_domain  # noqa: E402
from .turn import (CHRONICLE_KEEP, LENGTH_TOKENS, _achv_public, _apply_codex,  # noqa: E402,F401
                   _apply_npc_lore, _apply_state_changes, _bg, _ch_id,
                   _check_achievements, _ctx_usage, _ensure_chapters, _equip_bonus,
                   _equip_slots, _history, _int, _inventory_cap, _level_for_xp,
                   _lore_keywords, _merge_messages, _maybe_new_chapter,
                   _name_chapter, _norm_hero_sheet, _now, _now_ts, _npc_portrait,
                   _public_state, _rollback_state, _roll_d20, _sse,
                   _split_npc_title, _state_snapshot, maybe_summarize)
app.include_router(turn_domain.router)

from . import mp as mp_domain  # noqa: E402
app.include_router(mp_domain.router)

from . import games as games_domain, prompts_routes, settings as settings_domain  # noqa: E402
app.include_router(settings_domain.router)
app.include_router(prompts_routes.router)
from .access import shared_edit  # noqa: E402
app.include_router(games_domain.router, dependencies=[Depends(shared_edit)])

from . import archive as archive_domain  # noqa: E402
from . import campaign as campaign_domain  # noqa: E402
from . import stcard as stcard_domain  # noqa: E402
app.include_router(archive_domain.router)
app.include_router(campaign_domain.router)
app.include_router(stcard_domain.router, dependencies=[Depends(shared_edit)])

# ссылка-приглашение отдаёт тот же SPA — он сам покажет экран входа;
# ДО app.mount, иначе статика перекроет (правило #1).
# Маска токена: страница /join/<token> резолвит ОТНОСИТЕЛЬНЫЕ ссылки в
# /join/style.css и т.п. — без маски сюда же прилетают запросы активов,
# и вместо css/js возвращается HTML (гость видел голую страницу без стилей).
# Активы подключены абсолютными путями, но маска страхует от рецидива.
@app.get("/join/{invite_token}")
async def join_page(invite_token: str) -> FileResponse:
    """Ссылка-приглашение отдаёт тот же SPA — он сам покажет экран входа."""
    if not re.fullmatch(r"[0-9a-fA-F]{8,64}", invite_token):
        raise HTTPException(404, "нет такой страницы приглашения")
    return FileResponse("app/static/index.html")


from . import pace as pace_domain  # noqa: E402
app.include_router(pace_domain.router)

from . import journal as journal_domain  # noqa: E402
app.include_router(journal_domain.router)

from . import realm as realm_domain  # noqa: E402
app.include_router(realm_domain.router)

from . import world as world_domain  # noqa: E402
app.include_router(world_domain.router)

from . import atlas as atlas_domain  # noqa: E402
app.include_router(atlas_domain.router)

from . import fates as fates_domain  # noqa: E402
app.include_router(fates_domain.router)

from . import team as team_domain  # noqa: E402
app.include_router(team_domain.router)

from . import workshop as workshop_domain  # noqa: E402
app.include_router(workshop_domain.router)

app.mount("/", StaticFiles(directory="app/static", html=True), name="static")
