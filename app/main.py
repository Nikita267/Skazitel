"""Локальный StoryForge — FastAPI-сервер игры."""
from __future__ import annotations

import asyncio
import base64
import html as html_esc
import json
import os
import re
import uuid
from contextlib import asynccontextmanager

import httpx
import random
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import images, storage
from .achievements import ACHIEVEMENTS, evaluate as evaluate_achievements
from .config import APP_VERSION, config, save_config
from .gm import (MODES, STAT_RU, build_system_prompt, chapter_title as gm_chapter_title,
                 companion_action, ai_player_action, decide_check, extract_state,
                 generate_character, generate_choices, generate_loot, match_lore,
                 modifier, pc_reply, summarize_chunk, translate_scene)
from .llm import (LLMError, attribution_headers, estimate_tokens, llm, provider_chain,
                  set_image_provider, set_text_provider)
from .templates import TEMPLATES, template_by_id



@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    from .engine import _engine_reconciler
    task = asyncio.create_task(_engine_reconciler())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Сказитель", lifespan=_lifespan)

# домены: движок (модели/выгрузка/сверка/голос) подключается до статики
from . import engine as engine_domain
from .engine import _sync_engine_load  # noqa: F401 — настройки провайдеров зовут выгрузку
from .engine import (_engine_reload_at, _engine_reload_lock,  # noqa: F401 — общие объекты состояния
                     _engine_models_pending, _engine_load_plan, _engine_reconcile_once)
app.include_router(engine_domain.router)

# конвейер хода: импорт живого модуля + реэкспорт хелперов для остальных доменов
from . import turn as turn_domain
from .turn import (CHRONICLE_KEEP, LENGTH_TOKENS, _achv_public, _apply_codex, _apply_npc_lore,
                     _apply_state_changes,
                     _bg, _ch_id, _ctx_usage, _ensure_chapters, _equip_bonus, _equip_slots,
                     _history, _inventory_cap, _level_for_xp, _merge_messages, _maybe_new_chapter,
                     _name_chapter, _now, _now_ts, _npc_portrait, _public_state, _rollback_state,
                     _check_achievements, _int, _lore_keywords, _norm_hero_sheet, _roll_d20, _sse,
                     _split_npc_title, _state_snapshot, maybe_summarize)  # noqa: F401
app.include_router(turn_domain.router)

# сетевой мультиплеер: раунды и вещание
from . import mp as mp_domain
app.include_router(mp_domain.router)


# ---------- модели запросов ----------
class NewGameReq(BaseModel):
    title: str = ""
    setting_key: str = "dark_fantasy"
    custom_desc: str = ""
    mode: str = ""              # classic | novel | hardcore; пусто — режим шаблона или classic
    length: str = "normal"      # short | normal | long
    template_id: str = ""       # готовый мир из библиотеки шаблонов
    master: str = "ai"          # ai | human — кто ведёт партию (human: ИИ играет героя)


class SheetPatchReq(BaseModel):
    hp_delta: int = 0
    gold_delta: int = 0
    inventory_add: list[str] = []
    inventory_remove: list[str] = []


class CharacterReq(BaseModel):
    character: dict[str, Any] | None = None   # вручную заполненный лист
    answers: str = ""                          # или ответы для ИИ-генерации


class ImageReq(BaseModel):
    mode: str = "scene"        # scene | portrait | custom
    prompt: str = ""


class DiceReq(BaseModel):
    expr: str = "1d20"


class HeroReq(BaseModel):
    character: dict[str, Any]      # лист героя из текущей партии


class CardReq(BaseModel):
    card: dict[str, Any]           # импортируемая карточка мира (JSON)


class SpendStatReq(BaseModel):
    stat: str                      # str|dex|con|int|wis|cha


class QuestsReq(BaseModel):
    quests: list[dict[str, Any]]


class InventoryReq(BaseModel):
    items: list[Any]               # приводим к строкам сами — числа и прочее не роняет


class SettingsReq(BaseModel):
    image_style: str | None = None
    image_width: int | None = None
    image_height: int | None = None
    llm_temperature: float | None = None


class FavoriteReq(BaseModel):
    favorite: bool = False


class FinishReq(BaseModel):
    finished: bool = False


class LootReq(BaseModel):
    hint: str = ""


class CompanionReq(BaseModel):
    companion: dict[str, Any] | None = None   # {name, appearance?, personality?} или null


class PromptVariantReq(BaseModel):
    """Создание/обновление именованного варианта промпта."""
    name: str
    parts: dict[str, str] = {}
    activate: bool = True


class PromptActiveReq(BaseModel):
    name: str = ""


class PromptImportReq(BaseModel):
    data: dict[str, Any] = {}


# ---------- игры ----------
@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"app_version": APP_VERSION,
            "image_style": config.image_style, "image_width": config.image_width,
            "image_height": config.image_height, "llm_temperature": config.llm_temperature,
            "auto_npc_portraits": config.auto_npc_portraits,
            # мастер (текст)
            "llm_provider": config.llm_provider, "llm_chain": provider_chain("text"),
            "hybrid_text_primary": config.hybrid_text_primary,
            "external_base_url": config.external_base_url,
            "external_model": config.external_model,
            "external_kind": config.external_kind,
            "has_api_key": bool(os.environ.get(config.api_key_env)),
            # художник (картинки)
            "image_provider": config.image_provider, "image_chain": provider_chain("image"),
            "hybrid_image_primary": config.hybrid_image_primary,
            "image_ext_base_url": config.image_ext_base_url,
            "image_ext_model": config.image_ext_model,
            "image_ext_kind": config.image_ext_kind,
            "image_ext_size": config.image_ext_size,
            "has_image_key": bool(os.environ.get(config.image_ext_key_env)),
            "llm_max_context": config.llm_max_context}


@app.put("/api/settings")
async def put_settings(req: SettingsReq) -> dict[str, str]:
    if req.image_style in images.STYLES:
        config.image_style = req.image_style
    if req.image_width:
        config.image_width = min(1536, max(512, req.image_width))
    if req.image_height:
        config.image_height = min(1536, max(512, req.image_height))
    if req.llm_temperature is not None:
        config.llm_temperature = min(1.5, max(0.1, req.llm_temperature))
    save_config(config)
    return {"ok": "saved"}


class AppFlagReq(BaseModel):
    auto_npc_portraits: bool | None = None


@app.put("/api/settings/flags")
async def put_flags(req: AppFlagReq) -> dict[str, Any]:
    if req.auto_npc_portraits is not None:
        config.auto_npc_portraits = req.auto_npc_portraits
        save_config(config)
    return {"auto_npc_portraits": config.auto_npc_portraits}


@app.get("/api/status")
async def status() -> dict[str, Any]:
    return await llm.health_text("local")


@app.get("/api/settings-list")
async def settings_list() -> dict[str, Any]:
    from .gm import SETTINGS
    return SETTINGS


# ---------- редактор промптов ----------
@app.get("/api/prompts")
async def get_prompts() -> dict[str, Any]:
    """Реестр промптов одним запросом: роли, пользовательские варианты, активные, текущие тексты."""
    from . import prompts
    ov = prompts.load_overrides()
    roles = [{"id": rid, "name": e["name"], "hint": e["hint"],
              "vars": e["vars"], "parts_default": e["parts"]}
             for rid, e in prompts.ROLES.items()]
    return {"standard": prompts.STANDARD, "roles": roles,
            "variants": {r: sorted(v) for r, v in (ov.get("variants") or {}).items()},
            "active": {r: (ov.get("active") or {}).get(r, prompts.STANDARD) for r in prompts.ROLES},
            "current": {r: prompts.get_parts(r) for r in prompts.ROLES}}


def _check_variant_name(name: str) -> str:
    from . import prompts
    name = (name or "").strip()
    if not name or len(name) > 60 or name == prompts.STANDARD or "/" in name:
        raise HTTPException(400, f"имя варианта: 1–60 символов, не «{prompts.STANDARD}», без слэшей")
    return name


@app.put("/api/prompts/{role}/variant")
async def put_prompt_variant(role: str, req: PromptVariantReq) -> dict[str, Any]:
    """Создать/перезаписать именованный вариант промпта (и сделать активным)."""
    from . import prompts
    entry = prompts.ROLES.get(role)
    if not entry:
        raise HTTPException(404, "неизвестная роль промпта")
    name = _check_variant_name(req.name)
    clean: dict[str, str] = {}
    unknown: list[str] = []
    for part, text in (req.parts or {}).items():
        if part not in entry["parts"]:
            raise HTTPException(400, f"у роли нет части «{part}» (есть: {', '.join(entry['parts'])})")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, f"часть «{part}» пуста")
        bad = prompts.validate_template(role, part, text)
        if bad:
            unknown.append(f"{part}: {', '.join(bad)}")
        clean[part] = text
    if unknown:
        raise HTTPException(400, "неизвестные переменные — " + "; ".join(unknown))
    ov = prompts.load_overrides()
    variants = ov.setdefault("variants", {}).setdefault(role, {})
    updated = name in variants
    variants[name] = clean if clean else dict(entry["parts"])  # пустые parts = копия стандарта
    if req.activate:
        ov.setdefault("active", {})[role] = name
    prompts.save_overrides(ov)
    return {"ok": True, "updated": updated, "active": req.activate}


@app.delete("/api/prompts/{role}/variant/{name}")
async def delete_prompt_variant(role: str, name: str) -> dict[str, Any]:
    """Удалить пользовательский вариант; активный — сброс на стандартный."""
    from . import prompts
    if role not in prompts.ROLES:
        raise HTTPException(404, "неизвестная роль промпта")
    if name == prompts.STANDARD:
        raise HTTPException(400, "стандартный вариант удалить нельзя")
    ov = prompts.load_overrides()
    variants = (ov.get("variants") or {}).get(role) or {}
    if name not in variants:
        raise HTTPException(404, "нет такого варианта")
    del variants[name]
    if not variants:
        ov["variants"].pop(role, None)
    if (ov.get("active") or {}).get(role) == name:
        ov["active"].pop(role, None)   # вернётся стандартный
    prompts.save_overrides(ov)
    return {"ok": True}


@app.put("/api/prompts/{role}/active")
async def put_prompt_active(role: str, req: PromptActiveReq) -> dict[str, Any]:
    """Переключить активный вариант роли («стандартный» — вернуть встроенный)."""
    from . import prompts
    if role not in prompts.ROLES:
        raise HTTPException(404, "неизвестная роль промпта")
    ov = prompts.load_overrides()
    if req.name and req.name != prompts.STANDARD:
        if req.name not in ((ov.get("variants") or {}).get(role) or {}):
            raise HTTPException(404, "нет такого варианта")
        ov.setdefault("active", {})[role] = req.name
    else:
        (ov.get("active") or {}).pop(role, None)
    prompts.save_overrides(ov)
    return {"ok": True, "active": req.name or prompts.STANDARD}


@app.get("/api/prompts/export")
async def export_prompts():
    """Скачать пользовательские промпты файлом (варианты + активные, без стандартных текстов)."""
    from . import prompts
    body = json.dumps(prompts.snapshot_export(), ensure_ascii=False, indent=1)
    return Response(content=body, media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=skazitel-prompts.json"})


@app.post("/api/prompts/import")
async def import_prompts(req: PromptImportReq) -> dict[str, Any]:
    """Влить экспорт промптов: совпадающие (роль, имя) перезаписываются."""
    from . import prompts
    data = req.data if isinstance(req.data, dict) else {}
    variants_in = data.get("variants")
    if not isinstance(variants_in, dict):
        raise HTTPException(400, "файл не похож на экспорт промптов: нужен объект с полем variants")
    problems: list[str] = []
    to_merge: dict[str, dict[str, dict[str, str]]] = {}
    for role, variants in variants_in.items():
        if role not in prompts.ROLES:
            problems.append(f"неизвестная роль «{role}»")
            continue
        entry = prompts.ROLES[role]
        for name, parts in (variants or {}).items():
            if name == prompts.STANDARD or not isinstance(parts, dict):
                problems.append(f"{role}: имя «{prompts.STANDARD}» зарезервировано" if name == prompts.STANDARD
                                else f"{role}/{name}: части должны быть объектом")
                continue
            bad_parts = []
            for part, text in parts.items():
                if part not in entry["parts"]:
                    bad_parts.append(part)
                    continue
                bad = prompts.validate_template(role, part, str(text))
                if bad:
                    problems.append(f"{role}/{name}: неизвестные переменные {', '.join(bad)}")
            if bad_parts:
                problems.append(f"{role}/{name}: нет частей {', '.join(bad_parts)}")
            to_merge.setdefault(role, {})[name] = {p: t for p, t in parts.items() if p in entry["parts"]}
    if problems:
        raise HTTPException(400, "; ".join(problems[:8]))
    ov = prompts.load_overrides()
    added = updated = 0
    for role, variants in to_merge.items():
        bucket = ov.setdefault("variants", {}).setdefault(role, {})
        for name, parts in variants.items():
            if name in bucket:
                updated += 1
            else:
                added += 1
            bucket[name] = parts
    activated = 0
    for role, name in (data.get("active") or {}).items():
        if role in prompts.ROLES and name in ((ov.get("variants") or {}).get(role) or {}) \
                and name != prompts.STANDARD:
            ov.setdefault("active", {})[role] = name
            activated += 1
    prompts.save_overrides(ov)
    return {"added": added, "updated": updated, "activated": activated}


@app.post("/api/games")
async def create_game(req: NewGameReq) -> dict[str, Any]:
    template = None
    if req.template_id:
        template = template_by_id(req.template_id)
        if not template:
            raise HTTPException(400, "неизвестный шаблон мира")
    # явный режим важнее; не указан — берём из шаблона (или классика)
    mode = req.mode if req.mode in ("classic", "novel", "hardcore") else (
        template["mode"] if template else "classic")
    game = storage.new_game(req.title, req.setting_key, req.custom_desc, mode, req.length)
    # кто ведёт: нейросеть (по умолчанию) или сам игрок — тогда ИИ отыгрывает героя
    game["master_mode"] = "human" if req.master == "human" else "ai"
    if template:
        # готовый мир: сеттинг и лор из шаблона, название партии — по умолчанию имя мира
        game["setting"] = {"name": template["title"], "description": template["description"]}
        game["lore"] = _clean_card_lore(template.get("lore"))
        game["taboos"] = _clean_taboos(template.get("taboos"))
        if not req.title.strip():
            game["title"] = template["title"]
    storage.save(game)
    return game


@app.get("/api/templates")
async def templates_list() -> list[dict[str, Any]]:
    """Готовые миры: стартовые сценарии с лором для партии в один клик."""
    return [{"id": t["id"], "title": t["title"], "description": t["description"],
             "mode": t["mode"], "lore_count": len(t.get("lore", []))} for t in TEMPLATES]


@app.get("/api/modes")
async def modes() -> dict[str, Any]:
    return MODES


@app.get("/api/games")
async def list_games() -> list[dict[str, Any]]:
    return storage.list_games()


@app.get("/api/games/{game_id}")
async def get_game(game_id: str) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if _backfill_lore_keywords(game):
        storage.save(game)  # старые записи получил недостающие ключи — сохраняем один раз
    # секреты участников не покидают сервер: свой секрет клиент получает один раз при входе
    for p in (game.get("mp") or {}).get("players", []):
        p.pop("secret", None)
    game["ctx"] = _ctx_usage(game)
    return game


def _backfill_lore_keywords(game: dict[str, Any]) -> bool:
    """Дополнить ключи записей знаний, созданных до появления разбора по словам.

    Было: «Лариса, старшая инженер» -> ключ ["лариса, старшая инженер"] (в тексте не найдётся).
    Стало: ["лариса", "инженер", ...]. Портреты и прочие поля не трогаются.
    """
    changed = False
    for e in game.get("lore") or []:
        title = e.get("title", "")
        keys = _lore_keywords(title, list(e.get("keywords") or []))
        # добавляем только новые ключи, существующие не теряем
        merged = list(e.get("keywords") or [])
        for k in keys:
            if k not in merged:
                merged.append(k)
        if merged != e.get("keywords"):
            e["keywords"] = merged[:14]
            changed = True
    return changed


@app.delete("/api/games/{game_id}")
async def delete_game(game_id: str) -> dict[str, bool]:
    if not storage.delete(game_id):
        raise HTTPException(404, "партия не найдена")
    return {"ok": True}


@app.post("/api/games/{game_id}/character")
async def set_character(game_id: str, req: CharacterReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.character:
        try:
            char = _norm_hero_sheet(req.character)
        except (TypeError, ValueError, AttributeError):
            raise HTTPException(400, "некорректный лист героя: характеристики должны быть числами")
    else:
        char = await generate_character(req.answers, game["setting"])
    game["character"] = char
    storage.save(game)
    return char


# ---------- кубики (ручной бросок) ----------
@app.post("/api/games/{game_id}/dice")
async def dice(game_id: str, req: DiceReq) -> dict[str, Any]:
    import re
    m = re.fullmatch(r"\s*(\d{1,3})d(4|6|8|10|12|20|100)([+-]\d{1,3})?\s*", req.expr)
    if not m:
        raise HTTPException(400, "формат: NdM+K, например 1d20+3")
    n, sides, mod = int(m[1]), int(m[2]), int(m[3] or 0)
    n = min(n, 20)
    rolls = [random.randint(1, sides) for _ in range(n)]
    return {"expr": req.expr.strip(), "rolls": rolls, "mod": mod,
            "total": sum(rolls) + mod}


# ---------- изображения ----------
@app.post("/api/games/{game_id}/image")
async def image(game_id: str, req: ImageReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.mode == "custom":
        prompt_en = await translate_scene(req.prompt)
    else:
        # берём последнюю сцену от экстрактора или просим перевести последний абзац мастера
        last_scene = ""
        if req.mode == "portrait" and game.get("character"):
            ch = game["character"]
            last_scene = (f"{ch.get('appearance', '')}, {ch.get('race')}, {ch.get('class')}, "
                          f"fantasy character portrait, {game['setting'].get('name', '')}")
        else:
            for m in reversed(game["messages"]):
                if m["role"] == "assistant":
                    last_scene = m["content"][-700:]
                    break
        prompt_en = await translate_scene(last_scene)
    try:
        meta = await images.generate(game_id, prompt_en, req.mode)
    except images.ImageGenError as exc:
        raise HTTPException(502, str(exc))  # сводка «ни одна ветка не нарисовала — …»
    # рисунок готовился минуты: перечитываем сейв и дописываем ТОЛЬКО картинку —
    # параллельные ходы/правки, случившиеся за это время, не затираем (правило #11);
    # партию за это время удалили — не воскрешаем её фантомной записью
    fresh = storage.load(game_id)
    if fresh is None:
        return {**meta, "deleted": True}
    fresh.setdefault("images", []).append(meta)
    storage.save(fresh)
    return {**meta, "achievements": _achv_public(await _check_achievements())}


@app.get("/api/games/{game_id}/images")
async def list_images(game_id: str) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    return game.get("images", [])


# ---------- подсказки действий ----------
@app.post("/api/games/{game_id}/choices")
async def choices_hint(game_id: str) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    last = next((m["content"] for m in reversed(game["messages"]) if m["role"] == "assistant"), "")
    if not last:
        raise HTTPException(400, "мастер ещё ничего не рассказал")
    if game.get("master_mode") == "human":
        # партию ведёт человек: подсказываем, что может сделать ГЕРОЙ в ответ
        last = ("Сцену описал человек-мастер, герой должен отреагировать.\n" + last)
    ch = await generate_choices(last, game.get("mode", "classic"), game["setting"].get("name", ""))
    return {"choices": ch}


# ---------- правка листа персонажа ----------
@app.patch("/api/games/{game_id}/character")
async def patch_character(game_id: str, req: SheetPatchReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game or not game.get("character"):
        raise HTTPException(404, "партия или герой не найдены")
    char = game["character"]
    char["hp"] = max(0, min(char["max_hp"], char["hp"] + req.hp_delta))
    char["gold"] = max(0, char["gold"] + req.gold_delta)
    for item in req.inventory_remove:
        if item in char.get("inventory", []):
            char["inventory"].remove(item)
    for item in [str(i).strip()[:60] for i in req.inventory_add if str(i).strip()][:30]:
        if item not in char.get("inventory", []):
            char["inventory"].append(item)
    storage.save(game)
    return char


# ---------- экспорт истории в Markdown ----------
@app.get("/api/games/{game_id}/export")
async def export_story(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character") or {}
    lines = [
        f"# {game['title']}",
        f"*Сеттинг: {game['setting']['name']} · Режим: {MODES.get(game.get('mode', 'classic'), {}).get('name', '')} · {game.get('updated_at', '')}*",
        "",
        f"**Герой:** {char.get('name', '')}, {char.get('race', '')} {char.get('class', '')}",
        "",
        "---", "",
    ]
    for m in game["messages"]:
        if m["role"] == "user":
            author = m.get("who") or char.get("name", "Герой")   # в мультиплеере — кто ходил
            lines += [f"**▶ {author}:** {m['content']}", ""]
        elif m["role"] == "assistant":
            author = m.get("who") or "Мастер"   # в режиме «вы ведёте» — имя героя
            lines += [f"**📖 {author}:**", "", m["content"], ""]
        elif m["role"] == "companion":
            lines += [f"**✦ {m.get('name', 'Спутник')}:** {m['content']}", ""]
        elif m["role"] == "system_roll":
            lines += [f"> 🎲 {m['content']}", ""]
    md = "\n".join(lines)
    return StreamingResponse(
        iter([md.encode("utf-8")]),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=story_{game_id}.md"},
    )


def _story_markup_to_html(text: str) -> str:
    """Разметка мастера (жирный/курсив/списки/цитаты) -> безопасный HTML.

    Всё экранируется ДО преобразований — модельный текст не может внедрить
    разметку (XSS-инвариант распространён и на файлы экспорта).
    """
    t = html_esc.escape(text or "")
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t, flags=re.S)
    t = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", t)
    t = re.sub(r"^&gt;\s?(.*)$", r"<blockquote>\1</blockquote>", t, flags=re.M)
    t = re.sub(r"^[-•]\s+(.*)$", r"<li>\1</li>", t, flags=re.M)
    t = t.replace("\n", "<br>")
    return t


_BOOK_THEMES: dict[str, str] = {
    # светлая «кремовая» — изначальный вид книги
    "light": (
        "body{font:16px/1.7 Georgia,serif;max-width:760px;margin:32px auto;padding:0 16px;"
        "color:#222;background:#faf7f0}h1{color:#5a4520}.meta{color:#777;font-style:italic}"
        ".act{color:#3a5a40;font-weight:bold}.gm{margin:12px 0}blockquote{border-left:3px solid #b9a;"
        "margin:8px 0;padding:2px 12px;color:#555}li{margin-left:18px}"
        ".gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        ".gal img{width:100%;border-radius:6px;border:1px solid #ddd}hr{border:none;border-top:1px solid #ddd}"
    ),
    # тёмная — асфальт и золото, как игровой интерфейс
    "dark": (
        "body{font:16px/1.7 Georgia,serif;max-width:760px;margin:32px auto;padding:0 16px;"
        "color:#d8d4c8;background:#0d0f14}h1{color:#d4b06a}.meta{color:#8b8878;font-style:italic}"
        ".act{color:#7db56d;font-weight:bold}.gm{margin:12px 0}blockquote{border-left:3px solid #8a7343;"
        "margin:8px 0;padding:2px 12px;color:#8b8878}li{margin-left:18px}"
        ".gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        ".gal img{width:100%;border-radius:6px;border:1px solid #2a2f3d}hr{border:none;border-top:1px solid #2a2f3d}"
    ),
    # неоновая — чёрная бумага и изумрудно-розовые акценты
    "neon": (
        "body{font:16px/1.7 Georgia,serif;max-width:760px;margin:32px auto;padding:0 16px;"
        "color:#cfd6e4;background:#08090d}h1{color:#39e6a3;text-shadow:0 0 14px rgba(57,230,163,.45)}"
        ".meta{color:#6f7a91;font-style:italic}"
        ".act{color:#ff5c8a;font-weight:bold;text-shadow:0 0 8px rgba(255,92,138,.35)}"
        ".gm{margin:12px 0}blockquote{border-left:3px solid #39e6a3;"
        "margin:8px 0;padding:2px 12px;color:#6f7a91}li{margin-left:18px}"
        ".gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        ".gal img{width:100%;border-radius:6px;border:1px solid #1c2430}hr{border:none;border-top:1px solid #1c2430}"
    ),
}


@app.get("/api/games/{game_id}/export/html")
async def export_story_html(game_id: str, theme: str = "light") -> Response:
    """История партии одной самодостаточной HTML-книгой (иллюстрации внутри, data-URL).

    theme: light (кремовая) | dark (асфальт и золото) | neon (чёрная с неоном).
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if theme not in _BOOK_THEMES:
        theme = "light"
    char = game.get("character") or {}
    parts: list[str] = [
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>",
        f"<title>{html_esc.escape(game['title'])}</title>",
        f"<style>{_BOOK_THEMES[theme]}</style>",
        "</head><body>",
        f"<h1>{html_esc.escape(game['title'])}</h1>",
        f"<p class='meta'>Сеттинг: {html_esc.escape((game.get('setting') or {}).get('name', ''))} · "
        f"{MODES.get(game.get('mode', 'classic'), {}).get('name', '')} · {html_esc.escape(str(game.get('updated_at', '')))}</p>",
        f"<p><b>Герой:</b> {html_esc.escape(str(char.get('name', '')))}, "
        f"{html_esc.escape(str(char.get('race', '')))} {html_esc.escape(str(char.get('class', '')))}</p><hr>",
    ]
    for m in game.get("messages", []):
        role, content = m.get("role"), m.get("content") or ""
        if role == "user":
            author = m.get("who") or char.get("name", "Герой")
            parts.append(f"<p class='act'>{html_esc.escape(author)}: {html_esc.escape(content)}</p>")
        elif role == "assistant":
            author = m.get("who") or ""   # режим «вы ведёте»: имя героя над репликой
            head = f"<p><b>{html_esc.escape(author)}:</b></p>" if author else ""
            parts.append(f"<div class='gm'>{head}{_story_markup_to_html(content)}</div>")
        elif role == "companion":
            parts.append(f"<p><i>{html_esc.escape(m.get('name', 'Спутник'))}:</i> "
                         f"{html_esc.escape(content)}</p>")
        elif role == "system_roll":
            parts.append(f"<blockquote>{html_esc.escape(content)}</blockquote>")
    imgs = game.get("images") or []
    if imgs:
        parts.append("<hr><h2>Иллюстрации</h2><div class='gal'>")
        # кап на суммарный размер вшитых картинок: книга длинной партии не
        # раздувает память сервера и сам файл до сотен мегабайт
        budget = 150 * 1024 * 1024
        for im in imgs:
            f = config.saves_dir / game_id / "images" / (im.get("file") or "")
            if not f.is_file():
                continue
            raw = f.read_bytes()
            if len(raw) > budget:
                parts.append(f"<p class='meta'>(остальные иллюстрации не вшиты: "
                             f"книга превысила бы разумный размер)</p>")
                break
            budget -= len(raw)
            b64 = base64.b64encode(raw).decode()
            title = html_esc.escape((im.get("prompt") or "")[:200])
            parts.append(f"<img src='data:image/png;base64,{b64}' alt='{title}' title='{title}'>")
        parts.append("</div>")
    parts.append("</body></html>")
    return Response(content="\n".join(parts).encode("utf-8"), media_type="text/html; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=story_{game_id}.html"})


# ---------- история версий партии (бэкапы) ----------
@app.get("/api/games/{game_id}/backups")
async def get_backups(game_id: str) -> dict[str, Any]:
    """Список сохранённых версий партии (свежие сверху)."""
    if not storage.load(game_id):
        raise HTTPException(404, "партия не найдена")
    return {"backups": storage.list_backups(game_id)}


@app.post("/api/games/{game_id}/backups/{fname}/restore")
async def restore_backup(game_id: str, fname: str) -> dict[str, Any]:
    """Восстановить версию; текущее состояние само становится бэкапом (откат отката возможен)."""
    if not storage.load(game_id):
        raise HTTPException(404, "партия не найдена")
    if not storage.restore_backup(game_id, fname):
        raise HTTPException(404, "нет такой версии")
    return {"ok": True}


class LoreReq(BaseModel):
    lore: list[dict[str, Any]]


class NoteReq(BaseModel):
    text: str = ""


class MsgPatchReq(BaseModel):
    content: str


class SamplerReq(BaseModel):
    temperature: float | None = None
    top_p: float | None = None


@app.put("/api/games/{game_id}/sampler")
async def put_sampler(game_id: str, req: SamplerReq) -> dict[str, Any]:
    """Тон мастера для конкретной партии (температура / top_p)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    s = game.get("sampler") or {}
    if req.temperature is not None:
        s["temperature"] = min(1.6, max(0.1, req.temperature))
    if req.top_p is not None:
        s["top_p"] = min(1.0, max(0.1, req.top_p))
    game["sampler"] = s
    storage.save(game)
    return s


# ---------- Правка / удаление / откат ----------
def _get_msg(game: dict[str, Any], idx: int) -> dict[str, Any]:
    if not (0 <= idx < len(game["messages"])):
        raise HTTPException(404, "сообщение не найдено")
    return game["messages"][idx]


@app.patch("/api/games/{game_id}/messages/{idx}")
async def edit_message(game_id: str, idx: int, req: MsgPatchReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    m = _get_msg(game, idx)
    new_content = req.content.strip()[:20000]
    if not new_content:
        raise HTTPException(400, "сообщение не может быть пустым")
    if new_content != m["content"]:
        m["content"] = new_content
        m["edited"] = True
        storage.save(game)
    return m


@app.delete("/api/games/{game_id}/messages/{idx}")
async def delete_message(game_id: str, idx: int) -> dict[str, bool]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    _get_msg(game, idx)
    game["messages"].pop(idx)
    # границы глав и томов ссылаются на индексы сообщений — сдвигаем вместе с
    # историей, иначе глава начнёт считать мастер-реплики с чужого места
    for ch in game.get("chapters") or []:
        if ch.get("start", 0) > idx:
            ch["start"] = ch["start"] - 1
    for vol in game.get("volumes") or []:
        rng = vol.get("turns") or [0, 0]
        vol["turns"] = [max(0, t - 1) if t > idx else t for t in rng[:2]]
    storage.save(game)
    return {"ok": True}


@app.post("/api/games/{game_id}/rewind/{idx}")
async def rewind_to(game_id: str, idx: int) -> dict[str, Any]:
    """Откат: удалить всё ПОСЛЕ сообщения idx (само остаётся)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    _get_msg(game, idx)
    dropped = game["messages"][idx + 1:]
    game["messages"] = game["messages"][:idx + 1]
    # вернуть состояние (xp/лист/квесты) к моменту до эффектов первого
    # отброшенного ответа мастера — реплей событий не начислит их повторно
    for m in dropped:
        if m.get("role") == "assistant" and m.get("state_before"):
            _rollback_state(game, m)
            break
    storage.save(game)
    return {"messages": len(game["messages"])}


@app.post("/api/games/{game_id}/rewind-chapter/{chapter_id}")
async def rewind_chapter(game_id: str, chapter_id: str) -> dict[str, Any]:
    """Откат к началу главы: ходы и их последствия после начала главы отменяются.

    Сейв бэкапится механикой storage.save (как у rewind); состояние возвращается
    по state_before первого отбрасываемого ответа мастера. В мультиплеере
    откатывать может только ведущий.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        host = next((p for p in game["mp"].get("players", []) if p.get("is_host")), None)
        if not host:
            raise HTTPException(403, "откатывать главу может только ведущий")
    chapters = _ensure_chapters(game)
    idx = next((i for i, c in enumerate(chapters) if c["id"] == chapter_id), None)
    if idx is None:
        raise HTTPException(404, "глава не найдена")
    start = chapters[idx]["start"]
    dropped = game["messages"][start:]
    game["messages"] = game["messages"][:start]
    for m in dropped:
        if m.get("role") == "assistant" and m.get("state_before"):
            _rollback_state(game, m)
            break
    # сама глава исчезает вместе со своими ходами: предыдущая становится активной
    game["chapters"] = chapters[:idx]
    storage.save(game)
    return {"messages": len(game["messages"]), "chapters": len(game["chapters"])}


class MemoryReq(BaseModel):
    memory_prompt: str = ""


@app.put("/api/games/{game_id}/memory")
async def put_memory(game_id: str, req: MemoryReq) -> dict[str, Any]:
    """Указание «что обязательно сохранить» для сжатия летописи."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["memory_prompt"] = req.memory_prompt.strip()[:600]
    storage.save(game)
    return {"memory_prompt": game["memory_prompt"]}


@app.post("/api/games/{game_id}/memory/volume")
async def create_volume(game_id: str) -> dict[str, Any]:
    """Ручной том памяти: сжать неархивированное сейчас, с текущими указаниями."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    fresh = [m for m in game["messages"] if not m.get("archived")]
    if len(fresh) <= CHRONICLE_KEEP:
        raise HTTPException(400, "свежих событий ещё мало — сжимать нечего")

    def _who(m: dict) -> str:
        if m["role"] == "user":
            return "Герой"
        if m["role"] == "assistant":
            return "Мастер"
        if m["role"] == "companion":
            return m.get("name") or "Спутник"
        return "Кости"

    from_idx = len(game["messages"]) - len(fresh)
    to_archive = fresh[:-CHRONICLE_KEEP]
    chunk = "\n".join(f"{_who(m)}: {m['content'][:400]}" for m in to_archive)[:6000]
    new_chronicle = await summarize_chunk(game.get("chronicle", ""), chunk,
                                          game.get("memory_prompt", ""))
    if not new_chronicle:
        raise HTTPException(502, "летописец не ответил — том не создан, сообщения не архивированы; попробуйте ещё раз")
    game["chronicle"] = new_chronicle
    for m in to_archive:
        m["archived"] = True
    volume = {"id": _ch_id(), "ts": _now_ts(),
              "turns": [from_idx, from_idx + len(to_archive) - 1],
              "prompt": game.get("memory_prompt", "")}
    game.setdefault("volumes", []).append(volume)
    storage.save(game)
    return {"volume": volume, "archived": len(to_archive)}


# ---------- Знания мира (лорбук) ----------
@app.put("/api/games/{game_id}/lore")
async def put_lore(game_id: str, req: LoreReq) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    clean = []
    for e in req.lore[:50]:
        title = str(e.get("title", "")).strip()[:80]
        extra = [str(k).strip() for k in e.get("keywords", []) if str(k).strip()][:8]
        portrait = str(e.get("portrait") or "")[:200]
        # портрет — имя серверной картинки; строки с кавычками/разметкой не принимаем
        # (значение попадает в src атрибута — инъекции отсекаются на входе)
        if not _IMAGE_NAME_RE.fullmatch(portrait):
            portrait = ""
        clean.append({
            "title": title,
            "keywords": _lore_keywords(title, extra),
            "content": str(e.get("content", "")).strip()[:1200],
            "enabled": bool(e.get("enabled", True)),
            "pinned": bool(e.get("pinned", False)),
            # портрет авто-НПС переживает правку лорбука (иначе картинки осиротеют)
            "portrait": portrait,
        })
    game["lore"] = [e for e in clean if e["title"] and e["content"]]
    storage.save(game)
    return game["lore"]


# ---------- Кодекс мира (локации и предметы) ----------
class CodexReq(BaseModel):
    kind: str = "location"
    title: str = ""
    text: str = ""


def _clean_codex_entry(e: dict, source: str) -> dict | None:
    """Валидация записи кодекса; None — если данные не годятся."""
    kind = str(e.get("kind", "")).strip()
    if kind not in ("location", "item", "npc"):
        return None
    title = str(e.get("title", "")).strip()[:60]
    if not title:
        return None
    return {"id": e.get("id") or _ch_id(), "kind": kind, "title": title,
            "text": str(e.get("text", "")).strip()[:600],
            "first_chapter": e.get("first_chapter", ""), "source": source}


@app.post("/api/games/{game_id}/codex")
async def post_codex(game_id: str, req: CodexReq) -> dict[str, Any]:
    """Ручная запись кодекса (то, что игрок считает нужным помнить о мире)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    entry = _clean_codex_entry({"kind": req.kind, "title": req.title, "text": req.text}, "manual")
    if not entry:
        raise HTTPException(400, "kind должен быть location/item/npc, заголовок не пуст")
    codex = game.setdefault("codex", [])
    if len(codex) >= 60:
        raise HTTPException(400, "в кодексе уже 60 записей")
    codex.append(entry)
    storage.save(game)
    return entry


@app.put("/api/games/{game_id}/codex/{entry_id}")
async def put_codex(game_id: str, entry_id: str, req: CodexReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    entry = next((e for e in game.get("codex", []) if e["id"] == entry_id), None)
    if not entry:
        raise HTTPException(404, "запись не найдена")
    clean = _clean_codex_entry({**entry, "kind": req.kind, "title": req.title,
                                "text": req.text}, entry.get("source", "manual"))
    if not clean:
        raise HTTPException(400, "kind должен быть location/item/npc, заголовок не пуст")
    entry.update(clean)
    storage.save(game)
    return entry


@app.delete("/api/games/{game_id}/codex/{entry_id}")
async def delete_codex(game_id: str, entry_id: str) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["codex"] = [e for e in game.get("codex", []) if e["id"] != entry_id]
    storage.save(game)
    return {"ok": True}


# ---------- Стоп-темы (чего мастер не вплетает в сюжет) ----------
class TaboosReq(BaseModel):
    taboos: list[dict] = []


def _clean_taboos(raw: list) -> list[dict[str, Any]]:
    """Нормализация групп стоп-тем: клэмпы и отсев пустых."""
    clean = []
    for grp in (raw or [])[:6]:
        if not isinstance(grp, dict):
            continue
        title = str(grp.get("title", "")).strip()[:40]
        items = [str(i).strip()[:60] for i in grp.get("items", []) if str(i).strip()][:20]
        if title and items:
            clean.append({"id": grp.get("id") or _ch_id(), "title": title, "items": items})
    return clean


@app.put("/api/games/{game_id}/taboos")
async def put_taboos(game_id: str, req: TaboosReq) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["taboos"] = _clean_taboos(req.taboos)
    storage.save(game)
    return game["taboos"]


# служебные слова роли: в ключи не идут (слишком частые, вызывают ложные подсветки)
# ---------- прокачка / квесты / инвентарь ----------
@app.post("/api/games/{game_id}/spend-stat")
async def spend_stat(game_id: str, req: SpendStatReq) -> dict[str, Any]:
    """Потратить очко характеристики, полученное за уровень."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")
    from .gm import STAT_KEYS
    if req.stat not in STAT_KEYS:
        raise HTTPException(400, "неизвестная характеристика")
    points = int(char.get("stat_points") or 0)
    if points < 1:
        raise HTTPException(400, "нет свободных очков — они даются за новые уровни")
    cur = int(char["stats"].get(req.stat, 10))
    if cur >= 20:
        raise HTTPException(400, "характеристика уже на максимуме (20)")
    char["stat_points"] = points - 1
    char["stats"][req.stat] = cur + 1
    storage.save(game)
    return char


@app.put("/api/games/{game_id}/quests")
async def put_quests(game_id: str, req: QuestsReq) -> list[dict[str, Any]]:
    """Заменить список квестов (правка/добавление/статусы из UI)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    clean = []
    for q in req.quests[:30]:
        title = str(q.get("title", "")).strip()[:80]
        if not title:
            continue
        status = q.get("status") if q.get("status") in ("active", "done", "failed") else "active"
        clean.append({"title": title, "status": status,
                      "note": str(q.get("note", "")).strip()[:200]})
    game["quests"] = clean
    storage.save(game)
    return clean


@app.put("/api/games/{game_id}/inventory")
async def put_inventory(game_id: str, req: InventoryReq) -> dict[str, Any]:
    """Заменить инвентарь героя (редактор из UI)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")
    items: list[str] = []
    for it in req.items[:30]:
        s = str(it).strip()[:60]
        if s and s not in items:
            items.append(s)
    char["inventory"] = items
    storage.save(game)
    return {"items": items}


class EquipmentSlotReq(BaseModel):
    name: str = ""
    stat: str = ""
    mod: int = 0


class EquipmentReq(BaseModel):
    inventory: list[str] = []
    slots: list[EquipmentSlotReq] = []


@app.put("/api/games/{game_id}/equipment")
async def put_equipment(game_id: str, req: EquipmentReq) -> dict[str, Any]:
    """Атомарно заменить склад и снаряжение героя (одним запросом — без гонки).

    Занятых ячеек не больше открытых (3 + уровень, кап 6); mod клэмпится ±3.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")

    items: list[str] = []
    for it in req.inventory[:30]:
        s = str(it).strip()[:60]
        if s and s not in items:
            items.append(s)

    from .gm import STAT_KEYS as _SK
    slots: list[dict[str, Any]] = []
    for s in req.slots[:6]:
        name = str(s.name).strip()[:60]
        if not name:
            continue
        stat = str(s.stat).strip()
        if stat not in _SK:
            raise HTTPException(400, f"неизвестная характеристика: {stat or '—'}")
        slots.append({"name": name, "stat": stat, "mod": max(-3, min(3, int(s.mod or 0)))})

    if len(slots) > _equip_slots(int(char.get("level", 1) or 1)):
        raise HTTPException(400, f"открыто ячеек: {_equip_slots(int(char.get('level', 1) or 1))} — больше нельзя")
    # вместимость склада НЕ проверяем: старые сейвы и ручной редактор могли
    # собрать больше; кап действует только на взятие новых находок (loot/resolve),
    # иначе «Снять» при полном складе навсегда окирпичивает сетку
    char["inventory"] = items
    char["equipment"] = slots
    storage.save(game)
    return {"inventory": items, "equipment": slots}


# ---------- Заметка мастеру ----------
@app.put("/api/games/{game_id}/note")
async def put_note(game_id: str, req: NoteReq) -> dict[str, str]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["authors_note"] = req.text[:500]
    storage.save(game)
    return {"ok": "saved"}


# ---------- избранное и статус партии ----------
@app.put("/api/games/{game_id}/favorite")
async def put_favorite(game_id: str, req: FavoriteReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["favorite"] = bool(req.favorite)
    storage.save(game)
    return {"favorite": game["favorite"]}


@app.put("/api/games/{game_id}/finish")
async def put_finish(game_id: str, req: FinishReq) -> dict[str, Any]:
    """Пометить партию завершённой (или вернуть в игру) — как в StoryForge."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["status"] = "finished" if req.finished else "active"
    storage.save(game)
    fresh = await _check_achievements() if req.finished else []
    return {"status": game["status"], "achievements": _achv_public(fresh)}


# ---------- генератор находок ----------
@app.post("/api/games/{game_id}/loot")
async def gen_loot(game_id: str, req: LootReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    try:
        return await generate_loot(game["setting"].get("name", ""), req.hint.strip()[:300])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"генератор находок не ответил: {exc}")


class LootResolveReq(BaseModel):
    take: list[str] = []
    drop: list[str] = []


@app.post("/api/games/{game_id}/loot/resolve")
async def loot_resolve(game_id: str, req: LootResolveReq) -> dict[str, Any]:
    """Разобрать находки: take — взять в инвентарь (по вместимости), drop — бросить.

    Нехватка места не роняет запрос: влезающее берётся, невлезающее остаётся
    в находках и перечисляется в skipped. Не упомянутое остаётся как было.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")
    pending = char.get("pending_loot") or []
    inv = char.get("inventory", [])
    take = {str(s).strip()[:60] for s in req.take[:10]}
    drop = {str(s).strip()[:60] for s in req.drop[:10]}
    skipped: list[str] = []
    stay: list[str] = []
    for name in pending:
        if name in take:
            if len(inv) < _inventory_cap(char) and name not in inv:
                inv.append(name)
            elif name in inv:
                continue  # уже лежит на складе — просто убираем из находок
            else:
                skipped.append(name)
                stay.append(name)
        elif name in drop:
            continue  # бросили — исчезает
        else:
            stay.append(name)
    char["pending_loot"] = stay
    char["inventory"] = inv
    storage.save(game)
    return {"inventory": inv, "pending_loot": stay, "skipped": skipped}


# ---------- достижения ----------
@app.get("/api/achievements")
async def achievements_screen() -> dict[str, Any]:
    unlocked = storage.load_unlocked()
    stats = storage.gather_stats()
    items = [{**{k: d[k] for k in ("id", "title", "desc", "icon", "metric", "goal")},
              "unlocked": unlocked.get(d["id"]),
              "progress": min(stats.get(d["metric"], 0), d["goal"])} for d in ACHIEVEMENTS]
    return {"achievements": items, "stats": stats}


# ---------- спутник героя (нейро-игрок в партии) ----------
@app.put("/api/games/{game_id}/companion")
async def put_companion(game_id: str, req: CompanionReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.companion is None:
        # не pop, а None: удаление переживёт fresh-merge идущего хода
        game["companion"] = None
    else:
        name = str(req.companion.get("name", "")).strip()[:40]
        if len(name) < 2:
            raise HTTPException(400, "у спутника нужно имя (от 2 символов)")
        game["companion"] = {
            "name": name,
            "appearance": str(req.companion.get("appearance", "")).strip()[:400],
            "personality": str(req.companion.get("personality", "")).strip()[:400],
        }
    storage.save(game)
    return {"companion": game.get("companion")}


class ProviderReq(BaseModel):
    provider: str                       # local | external | hybrid
    base_url: str = ""
    model: str = ""
    api_key: str | None = None          # живёт только в памяти процесса
    hybrid_primary: str | None = None   # local | external (для hybrid)
    size: str | None = None             # только для картинок: "1024x1024"
    ext_kind: str | None = None         # openai | openrouter — диалект внешнего API


async def _apply_text_provider(req: ProviderReq) -> dict[str, Any]:
    """Применить режим мастера с проверкой и откатом (см. _apply_provider)."""
    return await _apply_provider(
        kind="text",
        provider=req.provider, base_url=req.base_url, model=req.model,
        api_key=req.api_key, hybrid_primary=req.hybrid_primary, ext_kind=req.ext_kind,
        setter=set_text_provider,
        health=lambda prov: llm.health_text(prov),
        rollback=set_text_provider,
        key_env=config.api_key_env)


async def _apply_image_provider(req: ProviderReq) -> dict[str, Any]:
    """Применить режим художника с проверкой и откатом (см. _apply_provider)."""
    if req.size is not None:
        import re as _re
        if not _re.fullmatch(r"\d{2,4}x\d{2,4}", req.size.strip()):
            raise HTTPException(400, "размер — в формате ШxВ цифрами, например 1024x1024")
    return await _apply_provider(
        kind="image",
        provider=req.provider, base_url=req.base_url, model=req.model,
        api_key=req.api_key, hybrid_primary=req.hybrid_primary, size=req.size,
        ext_kind=req.ext_kind,
        setter=set_image_provider,
        health=images.health_image,
        rollback=set_image_provider,
        key_env=config.image_ext_key_env)


async def _apply_provider(kind: str, provider: str, base_url: str, model: str,
                          api_key: str | None, hybrid_primary: str | None,
                          setter, health, rollback, key_env: str,
                          size: str | None = None, ext_kind: str | None = None) -> dict[str, Any]:
    """Общий сценарий безопасного применения режима (local | external | hybrid).

    Сначала настраиваем, затем проверяем каждую используемую ветку; если
    внешняя ветка не отвечает — откат к прежнему режиму, чтобы игра не осталась
    без мастера/художника. Проверка картинок у внешнего API — только
    доступность (генерация платная); локальная ветка не проверяется
    (KoboldCpp проверяется кнопкой «Проверить сервер»).
    """
    provider = provider if provider in ("local", "external", "hybrid") else "local"
    prev = dict(llm_provider=config.llm_provider, hybrid_text_primary=config.hybrid_text_primary,
                external_base_url=config.external_base_url, external_model=config.external_model,
                external_kind=config.external_kind,
                image_provider=config.image_provider, hybrid_image_primary=config.hybrid_image_primary,
                image_ext_base_url=config.image_ext_base_url, image_ext_model=config.image_ext_model,
                image_ext_size=config.image_ext_size, image_ext_kind=config.image_ext_kind)
    prev_key = os.environ.get(key_env)

    needs_external = False
    if provider in ("external", "hybrid"):
        effective_base = base_url.rstrip("/") or (config.external_base_url if kind == "text" else config.image_ext_base_url)
        effective_model = model or (config.external_model if kind == "text" else config.image_ext_model)
        if not effective_base or not effective_model:
            what = "внешнего API" if provider == "external" else "смешанного режима (внешняя ветка)"
            raise HTTPException(400, f"для {what} нужны Base URL и модель")
        # ключ из env не должен уезжать на новый адрес без явного повтора:
        # иначе смена base_url «без ключа» молча шлёт старый ключ чужому хосту
        prev_base = (prev["external_base_url"] if kind == "text" else prev["image_ext_base_url"]) or ""
        if (not api_key and os.environ.get(key_env)
                and effective_base and effective_base != prev_base.rstrip("/")):
            raise HTTPException(400, "адрес внешнего API сменился, а ключ не введён: старый ключ "
                                     "на новый адрес не отправляется — введите ключ заново")
        needs_external = True

    if size is not None:
        setter(provider, base_url=base_url, model=model, api_key=api_key,
               hybrid_primary=hybrid_primary, size=size, kind=ext_kind)
    else:
        setter(provider, base_url=base_url, model=model, api_key=api_key,
               hybrid_primary=hybrid_primary, kind=ext_kind)
    await llm.reset_external()

    report: dict[str, Any] = {"provider": provider, "chain": provider_chain(kind), "applied": True}
    if needs_external:
        ext_health = await health("external")
        report["external"] = ext_health
        if not ext_health.get("ok"):
            # откат: прежние значения КОНКРЕТНОЙ ветки и ключа — параллельно
            # применённые настройки другой ветки не затираем
            own = ("llm_provider", "hybrid_text_primary", "external_base_url",
                   "external_model", "external_kind") if kind == "text" else \
                  ("image_provider", "hybrid_image_primary", "image_ext_base_url",
                   "image_ext_model", "image_ext_size", "image_ext_kind")
            for key, value in prev.items():
                if key in own:
                    setattr(config, key, value)
            if api_key:
                if prev_key is None:
                    os.environ.pop(key_env, None)
                else:
                    os.environ[key_env] = prev_key
            await llm.reset_external()
            report["applied"] = False
            report["provider"] = config.llm_provider if kind == "text" else config.image_provider
            report["chain"] = provider_chain(kind)
            report["error"] = "внешняя ветка не прошла проверку: " + _friendly_api_error(ext_health.get("error", ""))
    if report["applied"]:
        save_config(config)  # ключи в файл не попадают: их там просто нет
        try:
            sync = await _sync_engine_load()  # внешняя ветка -> лишние модели выгрузить, вернулись -> грузить
            if sync == "deferred":
                report["engine"] = ("движок ещё догружает модели: сменой ветки займется "
                                    "фоновая сверка в течение пары минут")
        except Exception:
            pass  # управление моделями движка — лучшее усилие, режим это не ломает
    return report


@app.put("/api/settings/llm")
async def put_llm_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим мастера: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_text_provider(req)


@app.put("/api/settings/image")
async def put_image_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим художника: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_image_provider(req)


@app.get("/api/external/models")
async def get_external_models(kind: str = "text") -> dict[str, Any]:
    """Каталог моделей внешнего API (GET /models) для выпадающего списка в настройках.

    У OpenRouter каталог публичен и без ключа; у OpenAI требует ключ.
    Для художника (kind=image) у OpenRouter оставляем только модели,
    умеющие генерировать картинки (output_modalities содержит "image").
    """
    if kind == "image":
        base, key_env, ext_kind = config.image_ext_base_url, config.image_ext_key_env, config.image_ext_kind
    else:
        base, key_env, ext_kind = config.external_base_url, config.api_key_env, config.external_kind
    if not base:
        raise HTTPException(400, "сначала укажите Base URL внешнего API и примените режим")
    headers: dict[str, str] = {}
    key = os.environ.get(key_env, "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    headers.update(attribution_headers(ext_kind))
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0), headers=headers) as http:
            resp = await http.get(f"{base}/models")
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            hint = ("этот провайдер отдаёт каталог моделей только с ключом: "
                    "введите корректный ключ в поле ниже и нажмите «Применить» — "
                    "после этого список откроется (или впишите модель вручную)")
            raise HTTPException(502, f"ключ не принят ({exc.response.status_code}): {hint}")
        raise HTTPException(502, f"каталог моделей недоступен: {_short_err(exc)}")
    except Exception as exc:
        raise HTTPException(502, f"каталог моделей недоступен: {_short_err(exc)}")
    models: list[dict[str, Any]] = []
    for m in (data.get("data") or [])[:300]:
        mid = m.get("id")
        if not mid:
            continue
        modalities = m.get("architecture", {}).get("output_modalities") if isinstance(m.get("architecture"), dict) else None
        can_image = bool(modalities) and "image" in modalities
        if kind == "image" and ext_kind == "openrouter" and modalities and not can_image:
            continue  # у OpenRouter один каталог на всё: художнику — только image-модели
        models.append({"id": mid, "name": m.get("name") or "", "image": can_image})
    return {"ok": True, "kind": kind, "models": models}


def _short_err(exc: Exception) -> str:
    return (str(exc) or type(exc).__name__).replace("\n", " ")[:160]


def _friendly_api_error(err: str) -> str:
    """Человеческое пояснение вместо сырой ошибки httpx."""
    low = (err or "").lower()
    if "401" in low or "403" in low or "unauthorized" in low or "forbidden" in low:
        return "API отклонил ключ (401/403) — проверьте ключ и доступ к модели"
    if "404" in low:
        return "API не нашёл модель или адрес (404) — проверьте Base URL и имя модели"
    if "429" in low:
        return "Превышен лимит запросов (429) — попробуйте позже"
    if "timeout" in low or "timed out" in low:
        return "API не ответил вовремя — проверьте адрес и сеть"
    if "connect" in low or "getaddrinfo" in low or "name or service" in low or "ssl" in low:
        return "Не удалось подключиться — проверьте Base URL и доступ в сеть"
    if "refused" in low:
        return "Сервер недоступен — KoboldCpp не запущен? (start_game.bat)"
    return (err or "нет ответа")[:160]


@app.post("/api/diag/llm")
async def diag_llm() -> dict[str, Any]:
    """Живая проверка мастера: пробный запрос по всей цепочке, отчёт кто ответил."""
    import time as _time
    t0 = _time.time()
    chain = provider_chain("text")
    try:
        parts: list[str] = []
        async for tok in llm.chat_stream(
                [{"role": "user", "content": "Ответь одним словом: связь есть?"}],
                temperature=0.1, max_tokens=48):
            parts.append(tok)
            if sum(len(x) for x in parts) > 60:
                break
        reply = "".join(parts).strip() or "(пусто)"
        return {"ok": True, "chain": chain, "answered_by": llm.last_provider,
                "reply": reply[:80], "seconds": round(_time.time() - t0, 1)}
    except Exception as exc:
        return {"ok": False, "chain": chain, "error": str(exc)[:200],
                "seconds": round(_time.time() - t0, 1)}


@app.post("/api/diag/sd")
async def diag_sd() -> dict[str, Any]:
    """Проверка художника по каждой ветке цепочки.

    Локальная — рисует пробный фонарь (бесплатно) и даёт превью;
    внешняя — только доступность и ключ (генерация стоит денег).
    """
    import time as _time
    t0 = _time.time()
    chain = provider_chain("image")
    legs = [await images.health_image(prov) for prov in chain]
    ok = any(leg.get("ok") for leg in legs)
    out: dict[str, Any] = {"ok": ok, "chain": chain, "legs": legs,
                           "seconds": round(_time.time() - t0, 1)}
    local_leg = next((l for l in legs if l.get("provider") == "local" and l.get("preview")), None)
    if local_leg:
        out["preview"] = local_leg["preview"]
    return out


# ---------- статика ----------
_IMAGE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.(png|jpg|jpeg|webp)\Z", re.IGNORECASE)


@app.get("/images/{game_id}/{fname}")
async def serve_image(game_id: str, fname: str) -> FileResponse:
    # раздаём только серверные имена картинок: id партии — 12 hex, файл —
    # простой без путей; %5C-обход (обратный слэш в сегменте) отсекается маской
    if not storage._safe_id(game_id) or not _IMAGE_NAME_RE.fullmatch(fname):
        raise HTTPException(404)
    path = config.saves_dir / game_id / "images" / fname
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


# ---------- библиотека героев ----------
@app.get("/api/heroes")
async def heroes_list() -> list[dict[str, Any]]:
    """Листы героев для новых партий (saves/heroes/)."""
    return storage.list_heroes()


@app.post("/api/heroes")
async def heroes_add(req: HeroReq) -> dict[str, Any]:
    if not req.character.get("name"):
        raise HTTPException(400, "у героя должно быть имя")
    hero = storage.save_hero(req.character)
    return {**hero, "achievements": _achv_public(await _check_achievements())}


@app.delete("/api/heroes/{hero_id}")
async def heroes_delete(hero_id: str) -> dict[str, bool]:
    if not storage.delete_hero(hero_id):
        raise HTTPException(404, "герой не найден")
    return {"ok": True}


# ---------- карточки мира: импорт/экспорт JSON ----------
def _clean_card_lore(lore: Any) -> list[dict[str, Any]]:
    """Нормализовать лор карточки; мусор пропускает, а не падает.

    Понимает и распространённый формат лорбука: {"entries": {...}} — берёт значения.
    """
    if isinstance(lore, dict) and isinstance(lore.get("entries"), (list, dict)):
        entries = lore["entries"]
        lore = list(entries.values()) if isinstance(entries, dict) else entries
    if not isinstance(lore, list):
        return []
    clean = []
    for e in lore[:50]:
        if not isinstance(e, dict):
            continue
        title = str(e.get("title") or "").strip()[:80]
        kw = e.get("keywords")
        if not isinstance(kw, list):
            kw = [kw] if isinstance(kw, str) and kw.strip() else []
        extra = [str(k).strip() for k in kw if str(k).strip()][:8]
        content = str(e.get("content") or "").strip()[:1200]
        if title and content:
            clean.append({
                "title": title,
                "keywords": _lore_keywords(title, extra),
                "content": content,
                "enabled": bool(e.get("enabled", True)),
                "pinned": bool(e.get("pinned", False)),
            })
    return clean


@app.post("/api/import/card")
async def import_card(req: CardReq) -> dict[str, Any]:
    """Создать партию из карточки мира (JSON: title, description, mode?, lore?)."""
    card = req.card
    title = str(card.get("title") or "").strip()[:60]
    desc = str(card.get("description") or "").strip()[:2000]
    if not title or len(desc) < 10:
        raise HTTPException(400, "карточке нужны title и описание мира (от 10 символов)")
    lore_in = card.get("lore")
    st_worldbook = isinstance(lore_in, dict) and isinstance(lore_in.get("entries"), (list, dict))
    if not st_worldbook and lore_in is not None and not isinstance(lore_in, list):
        raise HTTPException(400, "lore должен быть списком записей {title, content, keywords?} "
                                 "или лорбуком во внешнем формате с полем entries")
    mode = card.get("mode") if card.get("mode") in ("classic", "novel", "hardcore") else "classic"
    game = storage.new_game(title, "custom", desc, mode)
    game["setting"]["name"] = title  # имя мира — из заголовка карточки, а не «Свой мир»
    game["lore"] = _clean_card_lore(card.get("lore"))
    game["taboos"] = _clean_taboos(card.get("taboos"))
    storage.save(game)
    return game


@app.get("/api/games/{game_id}/export/card")
async def export_card(game_id: str) -> Response:
    """Карточка мира партии (title/description/lore) для обмена и импорта."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    card = {
        "format": "skazitel-card-1",
        "title": game["setting"].get("name", game["title"]),
        "description": game["setting"].get("description", ""),
        "mode": game.get("mode", "classic"),
        "lore": _clean_card_lore(game.get("lore")),
        "taboos": _clean_taboos(game.get("taboos")),
    }
    from fastapi.responses import JSONResponse
    fname = _safe_filename(card["title"])
    try:
        fname.encode("latin-1")  # HTTP-заголовки — только latin-1
        cd = f'attachment; filename="card-{fname}.json"'
    except UnicodeEncodeError:
        from urllib.parse import quote
        cd = f"attachment; filename=card.json; filename*=UTF-8''card-{quote(fname)}.json"
    return JSONResponse(card, headers={"Content-Disposition": cd})


def _safe_filename(name: str) -> str:
    import re
    return re.sub(r'[<>:"/\\|?*\s]+', "-", name).strip("-")[:40] or "world"


@app.get("/join/{invite_token}")
async def join_page(invite_token: str) -> FileResponse:
    """Ссылка-приглашение отдаёт тот же SPA — он сам покажет экран входа."""
    return FileResponse("app/static/index.html")


app.mount("/", StaticFiles(directory="app/static", html=True), name="static")
