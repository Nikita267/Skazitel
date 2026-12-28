"""Партии: создание/листинг/удаление, герой, правки и откат сообщений, главы-тома,
лор/кодекс/стоп-темы, квесты/инвентарь/снаряжение, находки, картинки, экспорт,
бэкапы, герои и карточки миров."""
from __future__ import annotations

import asyncio
import base64
import random
import html as html_esc
import json
import re
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from . import anchors, images, storage
from .achievements import ACHIEVEMENTS
from .config import config, save_config
from .gm import (DICE_MODES, MODES, generate_character, generate_choices, generate_loot,
                 translate_scene)
from .llm import cap_cut, llm
from .templates import TEMPLATES, template_by_id
from .turn import (CHRONICLE_KEEP, _achv_public, _check_achievements, _ensure_chapters,
                     _ch_id, _ctx_usage, _equip_bonus, _equip_slots, _history,
                     _inventory_cap, _level_for_xp, _lore_keywords, _merge_messages,
                     _norm_hero_sheet, _now, _now_ts, _public_state, _rollback_state,
                     _roll_d20, _set_interrupted, _state_snapshot, _split_npc_title,
                     _prepare_chronicle, summarize_chunk)
from .usage import usage
router = APIRouter()


class NewGameReq(BaseModel):
    title: str = ""
    setting_key: str = "dark_fantasy"
    custom_desc: str = ""
    mode: str = ""              # classic | novel | hardcore; пусто — режим шаблона или classic
    length: str = "normal"      # short | normal | long
    template_id: str = ""       # готовый мир из библиотеки шаблонов
    master: str = "ai"          # ai | human — кто ведёт партию (human: ИИ играет героя)
    campaign: bool = False      # начать с этой партии кампанию: мир запомнит партии и героев


class SheetPatchReq(BaseModel):
    hp_delta: int = 0
    gold_delta: int = 0
    inventory_add: list[str] = []
    inventory_remove: list[str] = []
    anchor: str | None = None   # внешность для художника; None — не трогать


class CharacterReq(BaseModel):
    character: dict[str, Any] | None = None   # вручную заполненный лист
    answers: str = ""                          # или ответы для ИИ-генерации


class ImageReq(BaseModel):
    mode: str = "scene"        # scene | portrait | custom
    prompt: str = ""
    auto: bool = False         # авто-арт после хода: в очереди уступает ручным картинкам
    job_id: str = ""           # свой id задания — чтобы клиент мог снять его из очереди


class DiceReq(BaseModel):
    expr: str = "1d20"
    mode: str = ""            # advantage | disadvantage — два d20 для броска 1d20


class DiceRuleReq(BaseModel):
    crit: bool                # правило: натуральная 20 — успех, натуральная 1 — провал


class HeroReq(BaseModel):
    character: dict[str, Any]      # лист героя из текущей партии


class CardReq(BaseModel):
    card: dict[str, Any]           # импортируемая карточка мира (JSON)
    campaign: bool = False         # начать с этой партии кампанию: канон карточки станет книгой мира


class SpendStatReq(BaseModel):
    stat: str                      # str|dex|con|int|wis|cha


class QuestsReq(BaseModel):
    quests: list[dict[str, Any]]


class InventoryReq(BaseModel):
    items: list[Any]               # приводим к строкам сами — числа и прочее не роняет


class FavoriteReq(BaseModel):
    favorite: bool = False


class FinishReq(BaseModel):
    finished: bool = False
    secret: str = ""              # в мультиплеере — секрет ведущего: завершить партию может только он


class LootReq(BaseModel):
    hint: str = ""


class CompanionReq(BaseModel):
    companion: dict[str, Any] | None = None   # {name, appearance?, personality?} или null



# ---------- статика ----------
_IMAGE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.(png|jpg|jpeg|webp)\Z", re.IGNORECASE)


@router.get("/images/{game_id}/{fname}")
async def serve_image(game_id: str, fname: str) -> FileResponse:
    # раздаём только серверные имена картинок: id партии — 12 hex, файл —
    # простой без путей; %5C-обход (обратный слэш в сегменте) отсекается маской
    if not storage._safe_id(game_id) or not _IMAGE_NAME_RE.fullmatch(fname):
        raise HTTPException(404)
    path = config.saves_dir / game_id / "images" / fname
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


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


def _card_codex(card: dict[str, Any]) -> list[dict[str, Any]]:
    """Кодекс из необязательного поля карточки (его пишут карточки кампании): не список — пусто."""
    from .campaign import canon_codex
    return canon_codex(card.get("codex") if isinstance(card.get("codex"), list) else [])


@router.post("/api/import/card")
async def import_card(req: CardReq) -> dict[str, Any]:
    """Создать партию из карточки мира (JSON: title, description, mode?, lore?, codex?).

    С флажком campaign мир карточки становится книгой мира, а партия — первым рассказом
    (домен кампании сам зависит от games — импорт внутри ветки).
    """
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
    game["codex"] = _card_codex(card)
    if req.campaign:
        from . import campaign
        world = campaign.start_from_card(game, card)
        return {**game, "campaign_title": world["title"]}
    storage.save(game)
    return game


def _card_response(card: dict[str, Any]) -> Response:
    """Карточка мира файлом: имя файла — из заголовка мира, кириллица — в filename*."""
    from fastapi.responses import JSONResponse
    fname = _safe_filename(str(card.get("title") or ""))
    try:
        fname.encode("latin-1")  # HTTP-заголовки — только latin-1
        cd = f'attachment; filename="card-{fname}.json"'
    except UnicodeEncodeError:
        from urllib.parse import quote
        cd = f"attachment; filename=card.json; filename*=UTF-8\'\'card-{quote(fname)}.json"
    return JSONResponse(card, headers={"Content-Disposition": cd})


@router.get("/api/games/{game_id}/export/card")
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
    return _card_response(card)


def _safe_filename(name: str) -> str:
    import re
    return re.sub(r'[<>:"/\\|?*\s]+', "-", name).strip("-")[:40] or "world"


@router.post("/api/games")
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
    if req.campaign:
        # кампания начинается с этой партии: её мир — канон, название партии — имя мира.
        # Домен кампании сам зависит от games (create_game) — импорт внутри функции
        from . import campaign
        world = campaign.start_from_game(game, req.title.strip())
        return {**game, "campaign_title": world["title"]}
    storage.save(game)
    return game


@router.get("/api/templates")
async def templates_list() -> list[dict[str, Any]]:
    """Готовые миры: стартовые сценарии с лором для партии в один клик."""
    return [{"id": t["id"], "title": t["title"], "description": t["description"],
             "mode": t["mode"], "lore_count": len(t.get("lore", []))} for t in TEMPLATES]


@router.get("/api/modes")
async def modes() -> dict[str, Any]:
    return MODES


@router.get("/api/games")
async def list_games() -> list[dict[str, Any]]:
    return storage.list_games()


@router.get("/api/games/{game_id}")
async def get_game(game_id: str, request: Request, response: Response) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        from .mp import _mp_player
        party = game["mp"]
        me = _mp_player(party, request.headers.get("x-mp-secret", "")) or {}
        response.headers["Cache-Control"] = "private, no-store"
        if not me.get("is_host"):
            party.pop("invite_token", None)
        party.pop("offers", None)
        party.pop("poll", None)
        for act in party.get("pending", []):
            if act.get("player_id") != me.get("player_id"):
                act.pop("action", None)
    # секреты участников не покидают сервер: свой секрет клиент получает один раз при входе
    for p in (game.get("mp") or {}).get("players", []):
        p.pop("secret", None)
    game["ctx"] = _ctx_usage(game)
    if game.get("mp"):
        game.pop("realm", None)
        game.pop("scenario", None)
        for msg in game["messages"]:
            msg.pop("state_before", None)
    return game


@router.delete("/api/games/{game_id}")
async def delete_game(game_id: str) -> dict[str, bool]:
    if not storage.delete(game_id):
        raise HTTPException(404, "партия не найдена")
    return {"ok": True}


@router.post("/api/games/{game_id}/character")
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
        # мастер придумывал героя минутами: сейв за это время мог измениться, а партию -
        # удалиться. Перечитываем (правило #11) и не воскрешаем удалённую фантомной
        # записью — как endpoint картинки
        game = storage.load(game_id)
        if game is None:
            raise HTTPException(404, "партию удалили, пока мастер придумывал героя")
    game["character"] = char
    from .workshop import prepare_character
    prepare_character(game)
    storage.save(game)
    return char


# ---------- кубики (ручной бросок) ----------
@router.post("/api/games/{game_id}/dice")
async def dice(game_id: str, req: DiceReq) -> dict[str, Any]:
    import re
    m = re.fullmatch(r"\s*(\d{1,3})d(4|6|8|10|12|20|100)([+-]\d{1,3})?\s*", req.expr)
    if not m:
        raise HTTPException(400, "формат: NdM+K, например 1d20+3")
    n, sides, mod = int(m[1]), int(m[2]), int(m[3] or 0)
    n = min(n, 20)
    if req.mode:
        if req.mode not in DICE_MODES or (n, sides) != (1, 20):
            raise HTTPException(400, "преимущество и помеха — для броска 1d20")
        # два кубика тем же броском, что и у проверки судьи; итог — взятый кубик плюс модификатор
        pair = _roll_d20(mod, req.mode)
        return {"expr": req.expr.strip(), "rolls": [pair["die"]], "mod": mod, "total": pair["total"],
                "dice": pair["dice"], "mode": pair["mode"]}
    rolls = [random.randint(1, sides) for _ in range(n)]
    return {"expr": req.expr.strip(), "rolls": rolls, "mod": mod,
            "total": sum(rolls) + mod}


@router.put("/api/games/{game_id}/dice")
async def put_dice_rule(game_id: str, req: DiceRuleReq) -> dict[str, Any]:
    """Правило критических бросков партии (по умолчанию выключено)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["dice_crit"] = req.crit
    storage.save(game)
    return {"crit": req.crit}


# ---------- изображения ----------
_IMAGE_LABELS = {"scene": "иллюстрация сцены", "portrait": "портрет героя", "custom": "свой промпт"}


@router.post("/api/games/{game_id}/image")
async def image(game_id: str, req: ImageReq) -> dict[str, Any]:
    """Нарисовать картинку партии. Ждёт своей очереди (общая для всех рисунков):
    ручная картинка идёт раньше авто-арта и фоновых портретов НПС."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.job_id and not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", req.job_id):
        raise HTTPException(400, "некорректный id задания")
    prompt_en = (await translate_scene(req.prompt)) if req.mode == "custom" \
        else await _image_prompt(game, req.mode)
    # ход, для которого рисуем, берём на момент запроса: за время рисунка может прийти новый
    turn = _scene_turn(game) if req.mode == "scene" else ""
    # портрет героя — с оглядкой на опорный, если он назначен (сцены опору не используют)
    ref_png, ref_skip = _ref_png(game) if req.mode == "portrait" else (None, "")
    try:
        meta = await images.generate(
            game_id, prompt_en, req.mode, kind="auto" if req.auto else "manual",
            label=("авто-арт: " if req.auto else "") + _IMAGE_LABELS.get(req.mode, "иллюстрация"),
            job_id=req.job_id, ref_png=ref_png)
    except images.ImageQueueCancelled:
        raise HTTPException(409, "задание отменено — картинка снята из очереди")
    except images.ImageGenError as exc:
        raise HTTPException(502, str(exc))  # сводка «ни одна ветка не нарисовала — …»
    # рисунок готовился минуты: перечитываем сейв и дописываем ТОЛЬКО картинку —
    # параллельные ходы/правки, случившиеся за это время, не затираем (правило #11);
    # партию за это время удалили — не воскрешаем её фантомной записью
    fresh = storage.load(game_id)
    if fresh is None:
        return {**meta, "deleted": True}
    # «по опоре не вышло, нарисован обычный» — игроку уведомлением, в сейв не пишем
    note = " ".join(n for n in (ref_skip, meta.pop("note", "")) if n)
    if turn:
        meta["turn"] = turn   # сцена знает свой ход: по этой метке новелла берёт фон для каждого хода
    fresh["images"].append(meta)
    storage.save(fresh)
    out = {**meta, "achievements": _achv_public(await _check_achievements())}
    if note:
        out["notice"] = note
    if meta.get("origin") == "local" and cap_cut("image"):
        # рисовало локальная ветка, потому что исчерпан дневной лимит — скажем (один раз за день)
        notice = usage.cap_notice()
        if notice:
            out["notice"] = ((out["notice"] + " ") if out.get("notice") else "") + notice
    return out


def _scene_turn(game: dict[str, Any]) -> str:
    """Ход, к которому привязывается сцена: время последней реплики мастера на момент запроса.

    Реплик ещё нет — пусто, сцена остаётся без метки (такая картинка, как и нарисованные
    до привязки, фоном служит любому ходу). Метка — время, а не номер: ходы перечитываются
    и перегенерируются, а время реплики при этом устойчиво; реплики одной секунды (раунд
    мультиплеера) на клиенте принадлежат последней из них.
    """
    for msg in reversed(game.get("messages", [])):
        if msg.get("role") == "assistant" and msg.get("ts"):
            return str(msg["ts"])
    return ""


def _ref_png(game: dict[str, Any]) -> tuple[bytes | None, str]:
    """Опорный портрет героя: (байты, "") либо (None, почему рисунок будет без опоры).

    Движок не масштабирует опору — встраивает её в центр холста с полями (живой замер),
    поэтому берём только PNG ровно под config.image_*; внешний API может отдать и не PNG.
    """
    name = str(game.get("ref_portrait") or "")
    if not _IMAGE_NAME_RE.fullmatch(name):
        return None, ""
    try:
        raw = (config.saves_dir / game["id"] / "images" / name).read_bytes()
    except OSError:
        return None, ""
    size = images._png_size(raw)
    if size is None:
        return None, "опорный портрет не в PNG — портрет нарисован обычным путём"
    want = (config.image_width, config.image_height)
    if size != want:
        return None, (f"опорный портрет {size[0]}×{size[1]} не совпадает с размером картинок "
                      f"{want[0]}×{want[1]} — портрет нарисован обычным путём: движок не масштабирует опору")
    return raw, ""


class RefPortraitReq(BaseModel):
    file: str = ""    # имя картинки из галереи партии; пусто — снять опору


@router.put("/api/games/{game_id}/ref-portrait")
async def put_ref_portrait(game_id: str, req: RefPortraitReq) -> dict[str, Any]:
    """Назначить картинку партии опорным портретом героя (пустое имя — снять опору).

    Новые портреты героя локальная ветка рисует с оглядкой на неё; сцены опора не
    трогает, и внешнему API не уходит.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    name = str(req.file or "").strip()
    if name:
        if not any(im.get("file") == name for im in game.get("images", [])):
            raise HTTPException(404, "картинка не найдена в этой партии")
        game["ref_portrait"] = name
    else:
        game.pop("ref_portrait", None)
    storage.save(game)
    return {"ref_portrait": game.get("ref_portrait")}


async def _image_prompt(game: dict[str, Any], mode: str) -> str:
    """Промпт картинки с описаниями-якорями персонажей.

    Сцена: переводчик получает последнюю реплику мастера и список персонажей с их
    внешностью, а готовый промпт заканчивается якорями дословно. Портрет героя
    собирается из якоря прямо, без переводчика (якорь уже на английском). Нет якоря
    (мастер не смог) — как раньше: последняя реплика либо описание героя через
    переводчика.
    """
    setting = game["setting"].get("name", "")
    hero = game.get("character")
    if mode == "portrait" and hero:
        anchor = await anchors.ensure_anchor(game, "hero")
        if anchor:
            tail = ", ".join(x for x in (hero.get("race"), hero.get("class"), setting) if x)
            return f"character portrait of the recurring hero: {anchors.sentence(anchor)}" + (f". {tail}" if tail else "")
    last_scene = ""
    if mode == "portrait" and hero:
        last_scene = (f"{hero.get('appearance', '')}, {hero.get('race')}, {hero.get('class')}, "
                      f"fantasy character portrait, {setting}")
    else:
        for m in reversed(game["messages"]):
            if m["role"] == "assistant":
                last_scene = m["content"][-700:]
                break
    cast = [] if mode == "portrait" else await anchors.scene_anchors(game, last_scene)
    text = anchors.cast_note(cast, last_scene) if cast else last_scene
    return anchors.with_cast(await translate_scene(text), cast)


class AnchorReq(BaseModel):
    who: str = "hero"    # hero | companion | npc
    name: str = ""       # для npc — заголовок записи знаний мира


@router.post("/api/games/{game_id}/anchor")
async def make_anchor(game_id: str, req: AnchorReq) -> dict[str, Any]:
    """Сочинить описание-якорь внешности заново (кнопка у поля): герой, спутник или НПС по имени."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.who not in ("hero", "companion", "npc"):
        raise HTTPException(400, "who: hero | companion | npc")
    if anchors.holder(game, req.who, req.name) is None:
        raise HTTPException(404, "персонаж не найден")
    anchor = await anchors.ensure_anchor(game, req.who, req.name, force=True)
    if not anchor:
        raise HTTPException(502, "мастер не смог описать внешность — попробуйте ещё раз или впишите описание руками")
    return {"anchor": anchor}


@router.get("/api/games/{game_id}/images")
async def list_images(game_id: str) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    return game.get("images", [])


# ---------- подсказки действий ----------
@router.post("/api/games/{game_id}/choices")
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
@router.patch("/api/games/{game_id}/character")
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
    if req.anchor is not None:
        char["anchor"] = anchors.clean_anchor(req.anchor)
    storage.save(game)
    return char


# ---------- экспорт истории в Markdown ----------
@router.get("/api/games/{game_id}/export")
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
            if m.get("interrupted"):
                author += " (оборван)"   # ответ не был дописан — пометка и в экспорте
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


@router.get("/api/games/{game_id}/export/html")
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
            cut = "<p class='meta'>(оборван)</p>" if m.get("interrupted") else ""
            parts.append(f"<div class='gm'>{head}{cut}{_story_markup_to_html(content)}</div>")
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
@router.get("/api/games/{game_id}/backups")
async def get_backups(game_id: str) -> dict[str, Any]:
    """Список сохранённых версий партии (свежие сверху)."""
    if not storage.load(game_id):
        raise HTTPException(404, "партия не найдена")
    return {"backups": storage.list_backups(game_id)}


@router.post("/api/games/{game_id}/backups/{fname}/restore")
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


@router.put("/api/games/{game_id}/sampler")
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


@router.patch("/api/games/{game_id}/messages/{idx}")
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
        # ручная правка оборванного ответа снимает пометку: игрок закончил его сам
        _set_interrupted(m, False)
        # правка — правка показанного варианта: иначе, переключив варианты туда-обратно,
        # игрок увидел бы прежний текст (а у обрывка — снова пометку)
        swipes, cur = m.get("swipes") or [], m.get("swipe_id")
        if swipes and isinstance(cur, int) and 0 <= cur < len(swipes):
            swipes[cur] = new_content
        storage.save(game)
    return m


@router.delete("/api/games/{game_id}/messages/{idx}")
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


@router.post("/api/games/{game_id}/rewind/{idx}")
async def rewind_to(game_id: str, idx: int) -> dict[str, Any]:
    """Откат: удалить всё ПОСЛЕ сообщения idx (само остаётся)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    _get_msg(game, idx)
    from .fates import rewind
    if not rewind(game, idx + 1):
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


@router.post("/api/games/{game_id}/rewind-chapter/{chapter_id}")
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
    from .fates import rewind
    if not rewind(game, start):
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


@router.put("/api/games/{game_id}/memory")
async def put_memory(game_id: str, req: MemoryReq) -> dict[str, Any]:
    """Указание «что обязательно сохранить» для сжатия летописи."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["memory_prompt"] = req.memory_prompt.strip()[:600]
    storage.save(game)
    return {"memory_prompt": game["memory_prompt"]}


@router.post("/api/games/{game_id}/memory/volume")
async def create_volume(game_id: str) -> dict[str, Any]:
    """Ручной том памяти: сжать неархивированное сейчас, с текущими указаниями."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if sum(not m.get("archived") for m in game["messages"]) <= CHRONICLE_KEEP:
        raise HTTPException(400, "свежих событий ещё мало — сжимать нечего")

    update = await _prepare_chronicle(game, summarize_chunk, CHRONICLE_KEEP)
    if not update:
        raise HTTPException(502, "летописец не ответил — том не создан, сообщения не архивированы; попробуйте ещё раз")
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if not update.apply(game):
        raise HTTPException(409, "история или настройки памяти изменились — создайте том ещё раз")
    volume = {"id": _ch_id(), "ts": _now_ts(),
              "turns": [update.source[0][0], update.source[-1][0]],
              "prompt": game.get("memory_prompt", "")}
    game["volumes"].append(volume)
    storage.save(game)
    return {"volume": volume, "archived": len(update.source)}


# ---------- Знания мира (лорбук) ----------
@router.put("/api/games/{game_id}/lore")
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
            # портрет авто-НПС переживает правку лорбука (иначе картинки осиротеют);
            # описание-якорь внешности — тоже (клиент присылает весь список как есть)
            "portrait": portrait,
            "anchor": anchors.clean_anchor(e.get("anchor", "")),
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


@router.post("/api/games/{game_id}/codex")
async def post_codex(game_id: str, req: CodexReq) -> dict[str, Any]:
    """Ручная запись кодекса (то, что игрок считает нужным помнить о мире)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    entry = _clean_codex_entry({"kind": req.kind, "title": req.title, "text": req.text}, "manual")
    if not entry:
        raise HTTPException(400, "kind должен быть location/item/npc, заголовок не пуст")
    codex = game["codex"]
    if len(codex) >= 60:
        raise HTTPException(400, "в кодексе уже 60 записей")
    codex.append(entry)
    storage.save(game)
    return entry


@router.put("/api/games/{game_id}/codex/{entry_id}")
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


@router.delete("/api/games/{game_id}/codex/{entry_id}")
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


@router.put("/api/games/{game_id}/taboos")
async def put_taboos(game_id: str, req: TaboosReq) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["taboos"] = _clean_taboos(req.taboos)
    storage.save(game)
    return game["taboos"]


# служебные слова роли: в ключи не идут (слишком частые, вызывают ложные подсветки)
# ---------- прокачка / квесты / инвентарь ----------
@router.post("/api/games/{game_id}/spend-stat")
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


@router.put("/api/games/{game_id}/quests")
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


@router.put("/api/games/{game_id}/inventory")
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


@router.put("/api/games/{game_id}/equipment")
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
@router.put("/api/games/{game_id}/note")
async def put_note(game_id: str, req: NoteReq) -> dict[str, str]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["authors_note"] = req.text[:500]
    storage.save(game)
    return {"ok": "saved"}


# ---------- избранное и статус партии ----------
@router.put("/api/games/{game_id}/favorite")
async def put_favorite(game_id: str, req: FavoriteReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["favorite"] = bool(req.favorite)
    storage.save(game)
    return {"favorite": game["favorite"]}


@router.put("/api/games/{game_id}/finish")
async def put_finish(game_id: str, req: FinishReq) -> dict[str, Any]:
    """Пометить партию завершённой (или вернуть в игру) — как в StoryForge.

    Партия кампании при завершении оставляет миру вклад — знания, кодекс, итог и
    наследие героя (app/campaign.py); ответ называет его размер. В мультиплеере
    завершение — действие ведущего: оно подводит итог и вписывает партию в мир.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if isinstance(game.get("mp"), dict):
        from .mp import _mp_player
        host = _mp_player(game["mp"], req.secret)
        if not host or not host.get("is_host"):
            raise HTTPException(403, "завершить партию может только ведущий")
    game["status"] = "finished" if req.finished else "active"
    storage.save(game)
    fresh = await _check_achievements() if req.finished else []
    out: dict[str, Any] = {"status": game["status"], "achievements": _achv_public(fresh)}
    if req.finished and game.get("campaign_id"):
        # домен кампании сам зависит от games (create_game, put_finish) — импорт внутри функции
        from . import campaign
        world = await campaign.contribute(game)
        if world:
            out["campaign"] = world
    return out


# ---------- генератор находок ----------
@router.post("/api/games/{game_id}/loot")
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


@router.post("/api/games/{game_id}/loot/resolve")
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
@router.get("/api/achievements")
async def achievements_screen() -> dict[str, Any]:
    unlocked = storage.load_unlocked()
    stats = storage.gather_stats()
    items = [{**{k: d[k] for k in ("id", "title", "desc", "icon", "metric", "goal")},
              "unlocked": unlocked.get(d["id"]),
              "progress": min(stats.get(d["metric"], 0), d["goal"])} for d in ACHIEVEMENTS]
    return {"achievements": items, "stats": stats}


# ---------- спутник героя (нейро-игрок в партии) ----------
@router.put("/api/games/{game_id}/companion")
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
        old = game.get("companion") or {}
        game["companion"] = {
            "name": name,
            "appearance": str(req.companion.get("appearance", "")).strip()[:400],
            "personality": str(req.companion.get("personality", "")).strip()[:400],
            # якоря в форме нет — прежний остаётся (внешность для художника сочиняется один раз)
            "anchor": (anchors.clean_anchor(req.companion["anchor"]) if "anchor" in req.companion
                       else str(old.get("anchor") or "")),
        }
        # портрет из карточки персонажа живёт, пока спутник тот же; у нового — чужой не остаётся
        portrait = str(old.get("portrait") or "") if old.get("name") == name else ""
        if _IMAGE_NAME_RE.fullmatch(portrait):
            game["companion"]["portrait"] = portrait
    storage.save(game)
    return {"companion": game.get("companion")}


# ---------- библиотека героев ----------
@router.get("/api/heroes")
async def heroes_list() -> list[dict[str, Any]]:
    """Листы героев для новых партий (saves/heroes/)."""
    return storage.list_heroes()


@router.post("/api/heroes")
async def heroes_add(req: HeroReq) -> dict[str, Any]:
    if not req.character.get("name"):
        raise HTTPException(400, "у героя должно быть имя")
    hero = storage.save_hero(req.character)
    return {**hero, "achievements": _achv_public(await _check_achievements())}


@router.delete("/api/heroes/{hero_id}")
async def heroes_delete(hero_id: str) -> dict[str, bool]:
    if not storage.delete_hero(hero_id):
        raise HTTPException(404, "герой не найден")
    return {"ok": True}
