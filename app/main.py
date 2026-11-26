"""Локальный StoryForge — FastAPI-сервер игры."""
from __future__ import annotations

import asyncio
import json
import os

import httpx
import random
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import images, storage
from .achievements import ACHIEVEMENTS, evaluate as evaluate_achievements
from .config import config, save_config
from .gm import (MODES, STAT_RU, build_system_prompt, companion_action, decide_check,
                 extract_state, generate_character, generate_choices, generate_loot,
                 match_lore, modifier, summarize_chunk, translate_scene)
from .llm import (LLMError, estimate_tokens, llm, provider_chain,
                  set_image_provider, set_text_provider)
from .templates import TEMPLATES, template_by_id

app = FastAPI(title="Сказитель")


# ---------- модели запросов ----------
class NewGameReq(BaseModel):
    title: str = ""
    setting_key: str = "dark_fantasy"
    custom_desc: str = ""
    mode: str = "classic"       # classic | novel | hardcore
    length: str = "normal"      # short | normal | long
    template_id: str = ""       # готовый мир из библиотеки шаблонов


class SheetPatchReq(BaseModel):
    hp_delta: int = 0
    gold_delta: int = 0
    inventory_add: list[str] = []
    inventory_remove: list[str] = []


class CharacterReq(BaseModel):
    character: dict[str, Any] | None = None   # вручную заполненный лист
    answers: str = ""                          # или ответы для ИИ-генерации


class TurnReq(BaseModel):
    action: str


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


# ---------- игры ----------
@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"image_style": config.image_style, "image_width": config.image_width,
            "image_height": config.image_height, "llm_temperature": config.llm_temperature,
            "auto_npc_portraits": config.auto_npc_portraits,
            # мастер (текст)
            "llm_provider": config.llm_provider, "llm_chain": provider_chain("text"),
            "hybrid_text_primary": config.hybrid_text_primary,
            "external_base_url": config.external_base_url,
            "external_model": config.external_model,
            "has_api_key": bool(os.environ.get(config.api_key_env)),
            # художник (картинки)
            "image_provider": config.image_provider, "image_chain": provider_chain("image"),
            "hybrid_image_primary": config.hybrid_image_primary,
            "image_ext_base_url": config.image_ext_base_url,
            "image_ext_model": config.image_ext_model,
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


@app.post("/api/games")
async def create_game(req: NewGameReq) -> dict[str, Any]:
    template = None
    if req.template_id:
        template = template_by_id(req.template_id)
        if not template:
            raise HTTPException(400, "неизвестный шаблон мира")
    game = storage.new_game(req.title, req.setting_key, req.custom_desc, req.mode, req.length)
    if template:
        # готовый мир: сеттинг и лор из шаблона, название партии — по умолчанию имя мира
        game["setting"] = {"name": template["title"], "description": template["description"]}
        game["lore"] = _clean_card_lore(template.get("lore"))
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
        from .gm import STAT_KEYS
        char = req.character
        stats = {k: min(18, max(6, int(char.get("stats", {}).get(k, 10)))) for k in STAT_KEYS}
        max_hp = max(10, min(40, int(char.get("max_hp", 15 + stats["con"]))))
        char = {**char, "stats": stats, "max_hp": max_hp, "hp": max_hp}
    else:
        char = await generate_character(req.answers, game["setting"])
    game["character"] = char
    storage.save(game)
    return char


# ---------- ход игрока: SSE ----------
def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


CHRONICLE_KEEP = 8       # сколько свежих сообщений остаются вне летописи
CHRONICLE_TRIGGER = 22   # сжинаем, когда неархивированных сообщений больше

LENGTH_TOKENS = {"short": 350, "normal": 650, "long": 1000}


async def maybe_summarize(game: dict[str, Any]) -> None:
    """Сжимает старые сообщения в летопись (для LLM; в сейве остаются целиком)."""
    fresh = [m for m in game["messages"] if not m.get("archived")]
    if len(fresh) <= CHRONICLE_TRIGGER:
        return
    to_archive = fresh[:-CHRONICLE_KEEP]
    def _who(m: dict) -> str:
        if m["role"] == "user":
            return "Герой"
        if m["role"] == "assistant":
            return "Мастер"
        if m["role"] == "companion":
            return m.get("name") or "Спутник"
        return "Кости"
    chunk = "\n".join(f"{_who(m)}: {m['content'][:400]}" for m in to_archive)[:6000]
    game["chronicle"] = await summarize_chunk(game.get("chronicle", ""), chunk)
    for m in to_archive:
        m["archived"] = True


def _history(game: dict[str, Any], action: str = "") -> list[dict[str, str]]:
    """История для LLM: система + летопись + знания мира + заметка + свежие сообщения.

    action — текущий ход игрока (если есть), тоже участвует в матчинге знаний мира.
    """
    fresh = [m for m in game["messages"] if not m.get("archived")]
    system = build_system_prompt(game)
    if game.get("chronicle"):
        system += f"\n\nЛЕТОПИСЬ (сжатая память прошлых событий):\n{game['chronicle']}"
    # знания мира: ключевые слова ищем в последних сообщениях + текущем действии
    recent = (" ".join(m["content"] for m in fresh[-6:]) + " " + action)[:4000]
    matched = match_lore(game.get("lore"), recent)
    if matched:
        lore_text = "\n".join(f"- {e['title']}: {e['content']}" for e in matched)
        system += f"\n\nЗНАНИЯ МИРА (используй как установленные факты):\n{lore_text}"
    if game.get("authors_note", "").strip():
        system += f"\n\nПРИОРИТЕТНАЯ ЗАМЕТКА АВТОРА (следуй неукоснительно): {game['authors_note'].strip()}"
    msgs: list[dict[str, str]] = [{"role": "system", "content": system}]
    for m in fresh:
        if m["role"] == "user":
            msgs.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            msgs.append({"role": "assistant", "content": m["content"]})
        elif m["role"] == "companion":
            # действие спутника модель видит как факт сцены, а не свои слова
            name = m.get("name") or (game.get("companion") or {}).get("name", "Спутник")
            msgs.append({"role": "user", "content": f"[Спутник {name}]: {m['content']}"})
        elif m["role"] == "system_roll":
            msgs.append({"role": "user", "content": f"[БРОСОК: {m['content']}]"})
    return msgs


def _roll_d20(mod: int) -> dict[str, Any]:
    d = random.randint(1, 20)
    return {"die": d, "modifier": mod, "total": d + mod}


@app.post("/api/games/{game_id}/turn")
async def turn(game_id: str, req: TurnReq, _swipe_mode: bool = False) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте персонажа")
    action = req.action.strip()
    if not action and not _swipe_mode:
        raise HTTPException(400, "пустое действие")
    base_len = len(game["messages"])  # для влива правок, сделанных во время генерации

    async def stream() -> AsyncIterator[str]:
        try:
            mode = game.get("mode", "classic")
            old_swipes: list[str] | None = None
            yield _sse("phase", {"phase": "memory"})
            await maybe_summarize(game)

            if _swipe_mode:
                # свайп: убираем старый ответ из вида модели, его варианты сохраняем;
                # изменения состояния старого варианта откатываем — иначе опыт/урон
                # будут начислены повторно поверх уже применённых
                old = game["messages"].pop()
                _rollback_state(game, old)
                old_swipes = old.get("swipes") or [old["content"]]
                history = _history(game)
            else:
                history = _history(game, action)
                roll_info = None

                if mode == "novel":
                    # новелла: без судьи и кубиков — сразу повествование
                    game["messages"].append({"role": "user", "content": action, "ts": _now()})
                    history.append({"role": "user", "content": action})
                else:
                    yield _sse("phase", {"phase": "judge"})
                    decision = await decide_check(history, action)
                    if decision.get("needs_check"):
                        char = game["character"]
                        stat = decision["stat"]
                        mod = modifier(char["stats"][stat])
                        r = _roll_d20(mod)
                        success = r["total"] >= decision["dc"]
                        roll_info = {
                            "stat": STAT_RU[stat], "stat_key": stat, "mod": mod, "dc": decision["dc"],
                            "die": r["die"], "total": r["total"], "success": success,
                            "reason": decision.get("reason", ""),
                        }
                        roll_text = (f"[БРОСОК: {STAT_RU[stat]}, сложность {decision['dc']}. "
                                     f"На кубике {r['die']} {'+' if mod >= 0 else ''}{mod} = {r['total']} — "
                                     f"{'УСПЕХ' if success else 'ПРОВАЛ'}]")
                        game["messages"].append({"role": "user", "content": action, "ts": _now()})
                        game["messages"].append({"role": "system_roll", "content": roll_text,
                                                 "ts": _now(), "roll": roll_info})
                        yield _sse("roll", roll_info)
                        history.append({"role": "user", "content": f"Действие: {action}\n{roll_text}"})
                    else:
                        game["messages"].append({"role": "user", "content": action, "ts": _now()})
                        history.append({"role": "user", "content": action})

            # спутник героя решает, что делает в ответ на происходящее
            # (свайп/перегенерация не запускают новое действие — только пересказ)
            companion = game.get("companion")
            if companion and not _swipe_mode:
                yield _sse("phase", {"phase": "companion"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                act = await companion_action(recent, companion)
                if act:
                    game["messages"].append({"role": "companion", "content": act,
                                             "ts": _now(), "name": companion["name"]})
                    yield _sse("companion", {"name": companion["name"], "action": act})

            yield _sse("phase", {"phase": "narrate"})
            narrative_parts: list[str] = []
            budget = LENGTH_TOKENS.get(game.get("length", "normal"), 650)
            leveled_to = 0
            sampler = game.get("sampler") or {}
            async for chunk in llm.chat_stream(
                    history, max_tokens=budget,
                    temperature=sampler.get("temperature"),
                    top_p=sampler.get("top_p")):
                narrative_parts.append(chunk)
                yield _sse("token", {"text": chunk})

            narrative = "".join(narrative_parts).strip()
            if old_swipes is not None:
                # вернуть сообщение с расширенным списком вариантов
                swipes = old_swipes + [narrative]
                new_msg = {"role": "assistant", "content": narrative, "ts": _now(),
                           "swipes": swipes, "swipe_id": len(swipes) - 1}
            else:
                new_msg = {"role": "assistant", "content": narrative, "ts": _now()}

            # генерация шла долго: влить прямые правки игрока (квесты/инвентарь/
            # очки/заметка/откат), сделанные во время стрима — ход их не затирает
            fresh = storage.load(game_id)
            if fresh:
                fchar = fresh.get("character") or {}
                for key in ("inventory", "stat_points", "level", "max_hp"):
                    if key in fchar:
                        game["character"][key] = fchar[key]
                game["quests"] = fresh.get("quests") or game["quests"]
                if fresh.get("authors_note") is not None:
                    game["authors_note"] = fresh["authors_note"]
                game["messages"] = (fresh.get("messages") or [])[:base_len] + game["messages"][base_len:]
            game["messages"].append(new_msg)
            # снапшот состояния ДО применения — для отката свайпами/перегенерацией
            new_msg["state_before"] = _state_snapshot(game)

            # извлечение изменений состояния + промпт сцены
            yield _sse("phase", {"phase": "settle"})
            state = await extract_state(narrative)
            char = game["character"]
            died = False
            if mode != "novel":
                char["hp"] = max(0, min(char["max_hp"], char["hp"] + int(state.get("hp_change", 0))))
                died = char["hp"] <= 0  # смерть фиксируем ДО хила уровня
                game["xp"] = game.get("xp", 0) + int(state.get("xp_award", 0))
                # прокачка: новый уровень даёт +3 к пределу HP и очко характеристики
                new_level = _level_for_xp(game["xp"])
                old_level = int(char.get("level") or 1)
                if new_level > old_level:
                    gained = new_level - old_level
                    char["level"] = new_level
                    char["max_hp"] = min(60, int(char["max_hp"]) + 3 * gained)
                    if not died:  # хил уровня не маскирует смерть в тот же ход
                        char["hp"] = min(char["max_hp"], int(char["hp"]) + 3 * gained)
                    char["stat_points"] = int(char.get("stat_points") or 0) + gained
                    leveled_to = new_level
            char["gold"] = max(0, char["gold"] + int(state.get("gold_change", 0)))
            inv = char.get("inventory", [])
            for item in state.get("inventory_remove", []):
                if item in inv:
                    inv.remove(item)
            for item in state.get("inventory_add", []):
                if item not in inv:
                    inv.append(item)
            for q in state.get("quest_updates", []):
                title = str(q.get("title", "")).strip()
                if not title:
                    continue
                found = next((x for x in game["quests"] if x["title"].lower() == title.lower()), None)
                if found:
                    found["status"] = q.get("status", found["status"])
                    found["note"] = q.get("note", found.get("note", ""))
                else:
                    game["quests"].append({"title": title, "status": q.get("status", "active"),
                                           "note": q.get("note", "")})

            # НПС из нарратива -> знания мира (авто-лор)
            new_npc_titles: list[str] = []
            hero_name = (game.get("character") or {}).get("name", "").lower()
            for npc in state.get("npc_updates", []) or []:
                name = str(npc.get("name", "")).strip()[:60]
                note = str(npc.get("note", "")).strip()[:300]
                if not name or name.lower() == hero_name:
                    continue
                lore = game.setdefault("lore", [])
                # модель часто пишет «Имя, роль»: заголовком оставляем только имя,
                # роль уходит в описание, а ключами становятся и имя, и роль по словам
                title, role = _split_npc_title(name)
                if note and role and role.lower() not in note.lower():
                    note = (role[:1].upper() + role[1:] + ". " + note).strip()[:400]
                found = next((e for e in lore if e["title"].lower() == title.lower()), None)
                if found:
                    if note and len(note) > len(found.get("content", "")):
                        found["content"] = note
                    continue
                lore.append({"title": title, "keywords": _lore_keywords(title, [role] if role else []),
                             "content": note or role, "enabled": True})
                new_npc_titles.append(title)

            # индикатор контекста
            ctx = _ctx_usage(game)

            # выборы: в новелле — всегда; смерть — в боях
            choices: list[str] = []
            if mode == "novel":
                choices = await generate_choices(narrative, mode, game["setting"].get("name", ""))
            storage.save(game)
            # авто-портрет нового НПС (в фоне, без блокировки ответа)
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game["id"], new_npc_titles[0]))
            yield _sse("state", _public_state(game, scene_en=state.get("scene_en", ""), ctx=ctx,
                                              new_lore=new_npc_titles))
            if leveled_to:
                yield _sse("levelup", {"level": leveled_to})
            if choices:
                yield _sse("choices", {"choices": choices})
            if died:
                yield _sse("death", {"name": char.get("name", "Герой")})
            for d in _check_achievements():
                yield _sse("achievement", {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            yield _sse("done", {"messages": len(game["messages"])})
        except LLMError as exc:
            yield _sse("error", {"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001
            yield _sse("error", {"detail": f"непредвиденная ошибка: {exc}"})

    return StreamingResponse(stream(), media_type="text/event-stream")


def _level_for_xp(xp: int) -> int:
    """Уровень по накопленному опыту: переход L→L+1 стоит 100*L xp (100/200/300...)."""
    level, spent = 1, 0
    while xp >= spent + 100 * level:
        spent += 100 * level
        level += 1
    return level


def _state_snapshot(game: dict[str, Any]) -> dict[str, Any]:
    """Снимок изменяемого состоянием игры ДО применения изменений ответа мастера."""
    import copy
    return {"xp": game.get("xp", 0),
            "character": copy.deepcopy(game.get("character")),
            "quests": copy.deepcopy(game.get("quests", []))}


def _rollback_state(game: dict[str, Any], msg: dict[str, Any]) -> None:
    """Откатить изменения состояния, принесённые конкретным ответом мастера.

    Снапшот хранится в самом сообщении (state_before): свайпы и перегенерации
    не должны накапливать опыт/урон от вариантов, которых не было в истории.
    Старые сообщения без снапшота не трогаем.
    """
    snap = msg.get("state_before")
    if not snap:
        return
    game["xp"] = snap.get("xp", 0)
    if snap.get("character") is not None:
        game["character"] = snap["character"]
    game["quests"] = snap.get("quests", [])


def _now() -> str:
    import datetime
    return datetime.datetime.now().isoformat(timespec="seconds")


def _public_state(game: dict[str, Any], scene_en: str = "", ctx: dict | None = None,
                   new_lore: list[str] | None = None) -> dict[str, Any]:
    return {
        "character": game["character"], "quests": game.get("quests", []),
        "xp": game.get("xp", 0), "scene_en": scene_en,
        "ctx": ctx or _ctx_usage(game), "lore": game.get("lore", []), "new_lore": new_lore or [],
    }


_BG_TASKS: set = set()


def _bg(coro) -> None:
    """Запустить фоновую задачу, удерживая ссылку (иначе GC её съест)."""
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


def _ctx_usage(game: dict[str, Any]) -> dict[str, int]:
    """Оценка заполнения контекста LLM (токены грубо ~3 символа)."""
    hist = _history(game)
    used = sum(estimate_tokens(m["content"]) for m in hist)
    return {"used": used, "max": config.llm_max_context}


async def _npc_portrait(game_id: str, npc_name: str) -> None:
    """Фоновая генерация портрета НПС и прикрепление к записи знаний мира."""
    try:
        game = storage.load(game_id)
        entry = next((e for e in game.get("lore", []) if e["title"] == npc_name), None)
        if not entry or entry.get("portrait"):
            return
        prompt = await translate_scene(
            f"character portrait, {npc_name}: {entry.get('content', '')}")
        meta = await images.generate(game_id, f"fantasy portrait of a character, {prompt}",
                                     mode="npc")
        # генерация шла долго: сейв мог измениться параллельным ходом —
        # перечитываем и вписываем ТОЛЬКО портрет, не затирая чужие изменения
        fresh = storage.load(game_id)
        if not fresh:
            return
        target = next((e for e in fresh.get("lore", []) if e["title"] == npc_name), None)
        if not target or target.get("portrait"):
            return
        target["portrait"] = meta["file"]
        storage.save(fresh)
    except Exception:
        pass  # портрет — не критично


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
    game["images"].append(meta)
    storage.save(game)
    return {**meta, "achievements": _achv_public(_check_achievements())}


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
    ch = await generate_choices(last, game.get("mode", "classic"), game["setting"].get("name", ""))
    return {"choices": ch}


# ---------- перегенерация последнего ответа (сохраняет варианты-свайпы) ----------
@app.post("/api/games/{game_id}/regenerate")
async def regenerate(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if not game["messages"]:
        raise HTTPException(400, "нечего перегенерировать")
    last = game["messages"][-1]
    if last["role"] == "assistant":
        # свайп: старый текст уйдёт в варианты, сгенерируется альтернатива
        return await turn(game_id, TurnReq(action=""), _swipe_mode=True)
    while game["messages"] and game["messages"][-1]["role"] != "user":
        dropped = game["messages"].pop()
        _rollback_state(game, dropped)  # снять изменения состояния убираемых ответов
    if not game["messages"]:
        raise HTTPException(400, "нечего перегенерировать")
    return await turn(game_id, TurnReq(action=game["messages"][-1]["content"]))


def _last_user_text(game: dict[str, Any]) -> str:
    for m in reversed(game["messages"]):
        if m["role"] == "user":
            return m["content"]
    return ""


@app.post("/api/games/{game_id}/swipe/{n}")
async def swipe(game_id: str, n: int) -> dict[str, Any]:
    """Переключить последний ответ мастера на вариант n (0-based)."""
    game = storage.load(game_id)
    if not game or not game["messages"]:
        raise HTTPException(404, "партия не найдена")
    last = game["messages"][-1]
    swipes = last.get("swipes") or []
    if last["role"] != "assistant" or not swipes:
        raise HTTPException(400, "нет вариантов — сначала перегенерируйте ответ")
    if not (0 <= n < len(swipes)):
        raise HTTPException(404, f"вариант {n} из {len(swipes)} не существует")
    last["content"] = swipes[n]
    last["swipe_id"] = n
    storage.save(game)
    return {"swipe_id": n, "total": len(swipes), "content": last["content"]}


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
    for item in req.inventory_add:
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
            lines += [f"**▶ {char.get('name', 'Герой')}:** {m['content']}", ""]
        elif m["role"] == "assistant":
            lines += [f"**📖 Мастер:**", "", m["content"], ""]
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


# ---------- Продолжить (нарратив обрезался) ----------
@app.post("/api/games/{game_id}/continue")
async def continue_turn(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if not game["messages"] or game["messages"][-1]["role"] != "assistant":
        raise HTTPException(400, "продолжать можно только ответ мастера")

    async def stream() -> AsyncIterator[str]:
        try:
            await maybe_summarize(game)
            history = _history(game)  # заканчивается сообщением мастера
            parts: list[str] = []
            budget = max(200, LENGTH_TOKENS.get(game.get("length", "normal"), 650) // 2)
            async for chunk in llm.chat_stream(history, max_tokens=budget):
                parts.append(chunk)
                yield _sse("token", {"text": chunk})
            continuation = "".join(parts).strip()
            if continuation:
                last = game["messages"][-1]
                last["content"] = (last["content"].rstrip() + "\n\n" + continuation)
                state = await extract_state(continuation)
                char = game["character"]
                if game.get("mode", "classic") != "novel":
                    char["hp"] = max(0, min(char["max_hp"], char["hp"] + int(state.get("hp_change", 0))))
                char["gold"] = max(0, char["gold"] + int(state.get("gold_change", 0)))
                for item in state.get("inventory_add", []):
                    if item not in char.get("inventory", []):
                        char["inventory"].append(item)
                if game.get("mode", "classic") != "novel":
                    # продолжение тоже приносит опыт и может поднять уровень
                    game["xp"] = game.get("xp", 0) + int(state.get("xp_award", 0))
                    new_level = _level_for_xp(game["xp"])
                    old_level = int(char.get("level") or 1)
                    if new_level > old_level:
                        gained = new_level - old_level
                        char["level"] = new_level
                        char["max_hp"] = min(60, int(char["max_hp"]) + 3 * gained)
                        char["hp"] = min(char["max_hp"], int(char["hp"]) + 3 * gained)
                        char["stat_points"] = int(char.get("stat_points") or 0) + gained
                        yield _sse("levelup", {"level": new_level})
            storage.save(game)
            yield _sse("state", _public_state(game))
            yield _sse("done", {"continued": True})
        except LLMError as exc:
            yield _sse("error", {"detail": str(exc)})

    return StreamingResponse(stream(), media_type="text/event-stream")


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
    new_content = req.content.strip()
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
        clean.append({
            "title": title,
            "keywords": _lore_keywords(title, extra),
            "content": str(e.get("content", "")).strip()[:1200],
            "enabled": bool(e.get("enabled", True)),
            "pinned": bool(e.get("pinned", False)),
            # портрет авто-НПС переживает правку лорбука (иначе картинки осиротеют)
            "portrait": str(e.get("portrait") or "")[:200],
        })
    game["lore"] = [e for e in clean if e["title"] and e["content"]]
    storage.save(game)
    return game["lore"]


# служебные слова роли: в ключи не идут (слишком частые, вызывают ложные подсветки)
_ROLE_STOPWORDS = {"старшая", "старший", "старший", "младший", "младшая", "главный", "главная",
                   "местный", "местная", "первый", "первый", "последний"}


def _split_npc_title(name: str) -> tuple[str, str]:
    """«Лариса, старшая инженер» -> («Лариса», «старшая инженер»)."""
    for sep in (" — ", " - ", ",", " · "):
        if sep in name:
            title, role = name.split(sep, 1)
            title, role = title.strip(), role.strip()
            if title and role:
                return title[:40], role[:60]
    return name, ""


def _lore_keywords(title: str, extra: list[str], limit: int = 10) -> list[str]:
    """Ключевые слова записи: заголовок целиком, его слова по одному и доп. слова.

    «Лариса, старшая инженер» -> ["лариса, старшая инженер", "лариса", "инженер"]
    Короткие (<3 симв.) и служебные слова отсеиваются.
    """
    out: list[str] = []

    def norm(w: str) -> str:
        return w.strip().strip(".,;:!?()«»\"'").lower()

    def meaningful(w: str) -> bool:
        """Слово может быть ключом: не короткое и не служебное."""
        return len(w) >= 3 and w not in _ROLE_STOPWORDS

    def add(w: str) -> None:
        # ключом может быть только слово или фраза из «значимых» слов:
        # иначе «Я и ОН» подсвечивал бы «и он» в любом тексте
        if all(meaningful(p) for p in w.split(" ")) and w not in out and len(out) < limit:
            out.append(w)

    for phrase in [title, *extra]:
        if not phrase:
            continue
        words = [norm(w) for w in phrase.replace(",", " ").split()]
        words = [w for w in words if w]
        if not words:
            continue
        # фраза целиком — только если это одно слово (составная роль вроде
        # «старшая инженер» остаётся в ключах ниже, как пара слов)
        if len(words) == 1:
            add(words[0])
        for w in words:
            add(w)
        for a, b in zip(words, words[1:]):
            add(a + " " + b)
    return out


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
    fresh = _check_achievements() if req.finished else []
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


# ---------- достижения ----------
def _achv_public(fresh: list[dict]) -> list[dict[str, str]]:
    return [{"id": d["id"], "title": d["title"], "desc": d["desc"]} for d in fresh]


def _check_achievements() -> list[dict]:
    """Пересчитать статистику по сейвам и открыть достигнутое. Возвращает новое."""
    unlocked = storage.load_unlocked()
    fresh = evaluate_achievements(storage.gather_stats(), unlocked)
    if fresh:
        for d in fresh:
            unlocked[d["id"]] = _now()
        storage.save_unlocked(unlocked)
    return fresh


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
        game.pop("companion", None)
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


async def _apply_text_provider(req: ProviderReq) -> dict[str, Any]:
    """Применить режим мастера с проверкой и откатом (см. _apply_provider)."""
    return await _apply_provider(
        kind="text",
        provider=req.provider, base_url=req.base_url, model=req.model,
        api_key=req.api_key, hybrid_primary=req.hybrid_primary,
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
        setter=set_image_provider,
        health=images.health_image,
        rollback=set_image_provider,
        key_env=config.image_ext_key_env)


async def _apply_provider(kind: str, provider: str, base_url: str, model: str,
                          api_key: str | None, hybrid_primary: str | None,
                          setter, health, rollback, key_env: str,
                          size: str | None = None) -> dict[str, Any]:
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
                image_provider=config.image_provider, hybrid_image_primary=config.hybrid_image_primary,
                image_ext_base_url=config.image_ext_base_url, image_ext_model=config.image_ext_model,
                image_ext_size=config.image_ext_size)
    prev_key = os.environ.get(key_env)

    needs_external = False
    if provider in ("external", "hybrid"):
        effective_base = base_url.rstrip("/") or (config.external_base_url if kind == "text" else config.image_ext_base_url)
        effective_model = model or (config.external_model if kind == "text" else config.image_ext_model)
        if not effective_base or not effective_model:
            what = "внешнего API" if provider == "external" else "смешанного режима (внешняя ветка)"
            raise HTTPException(400, f"для {what} нужны Base URL и модель")
        needs_external = True

    if size is not None:
        setter(provider, base_url=base_url, model=model, api_key=api_key,
               hybrid_primary=hybrid_primary, size=size)
    else:
        setter(provider, base_url=base_url, model=model, api_key=api_key,
               hybrid_primary=hybrid_primary)
    await llm.reset_external()

    report: dict[str, Any] = {"provider": provider, "chain": provider_chain(kind), "applied": True}
    if needs_external:
        ext_health = await health("external")
        report["external"] = ext_health
        if not ext_health.get("ok"):
            # откат: прежние значения конфига и ключа
            for key, value in prev.items():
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
    return report


@app.put("/api/settings/llm")
async def put_llm_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим мастера: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_text_provider(req)


@app.put("/api/settings/image")
async def put_image_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим художника: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_image_provider(req)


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
                temperature=0.1, max_tokens=12):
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
@app.get("/images/{game_id}/{fname}")
async def serve_image(game_id: str, fname: str) -> FileResponse:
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
    return {**hero, "achievements": _achv_public(_check_achievements())}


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


app.mount("/", StaticFiles(directory="app/static", html=True), name="static")
