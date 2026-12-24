"""Кампания: книга мира, в которой партия — рассказ (сцена 5).

Домен соединяет партии одной кампании. Файл кампании — в storage
(saves/campaigns/<id>.json); здесь — правила, что из партии попадает в мир и что мир
отдаёт новой партии:
  - старт: из готовой партии (её мир становится каноном) или флажком в мастере новой;
  - новая партия в кампании получает копию канона — знания мира (с портретами и якорями)
    и кодекс. Знания — копией при старте, а не чтением из кампании на каждом ходе:
    список знаний партии остаётся тем, что игрок видит и правит;
  - мир в промпте (world_block): после летописи партии мастер видит летопись мира и
    наследие прошлых героев — читается с диска при каждом сборе промпта, поэтому свежий
    для всех партий кампании; вызывает turn._history.
Вклад при завершении и границы — пункты 4 и 7.

Импорты из games и turn — только внутри функций: те модули сами зовут этот домен
(create_game, _history), цикл на уровне модулей запрещён.
"""
from __future__ import annotations

import shutil
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import anchors, storage
from .config import config
from .gm import MODES, SETTINGS

router = APIRouter()

CANON_LORE = 50    # предел знаний в партии — как у PUT /lore и импорта карточки
CANON_CODEX = 60   # предел кодекса партии
WORLD_CHRONICLE_CHARS = 2400   # бюджет летописи мира в промпте: свежие итоги важнее старых
LEGACY_ROWS = 12               # сколько героев наследия мастер видит в промпте — последние


class StartCampaignReq(BaseModel):
    game_id: str                   # партия, с которой начинается кампания
    title: str = ""                # имя мира; пусто — название мира партии или её заголовок


class CampaignGameReq(BaseModel):
    title: str = ""                # пусто — «<мир>. Рассказ N»
    mode: str = ""                 # пусто — режим кампании
    length: str = "normal"
    master: str = "ai"             # ai | human — кто ведёт


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def canon_lore(entries: Any, limit: int | None = None) -> list[dict[str, Any]]:
    """Записи знаний так, как их хранит партия (PUT /lore): с портретом и якорем.

    Ключи переносим как есть — они уже разобраны по словам; своих нет — выводим из
    заголовка. Мусор пропускаем, лишнюю длину режем до пределов записи. limit режет до
    предела партии — закреплённые всегда первыми.
    """
    from .games import _IMAGE_NAME_RE
    from .turn import _lore_keywords
    clean: list[dict[str, Any]] = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        title = str(e.get("title") or "").strip()[:80]
        content = str(e.get("content") or "").strip()[:1200]
        if not (title and content):
            continue
        portrait = str(e.get("portrait") or "")[:200]
        # портрет — имя серверной картинки; строки с кавычками и разметкой не принимаем
        if not _IMAGE_NAME_RE.fullmatch(portrait):
            portrait = ""
        kw = e.get("keywords")
        keys = [str(k).strip() for k in kw if str(k).strip()][:14] if isinstance(kw, list) else []
        clean.append({
            "title": title,
            "keywords": keys or _lore_keywords(title, []),
            "content": content,
            "enabled": bool(e.get("enabled", True)),
            "pinned": bool(e.get("pinned", False)),
            "portrait": portrait,
            "anchor": anchors.clean_anchor(e.get("anchor", "")),
        })
    clean.sort(key=lambda e: not e["pinned"])   # закреплённые — первыми и в каноне, и в партии: устойчиво, порядок внутри групп прежний
    return clean[:limit] if limit is not None else clean


def canon_codex(entries: Any, limit: int | None = None) -> list[dict[str, Any]]:
    """Кодекс без принадлежности к партии: главы у каждой свои, first_chapter не переносим."""
    from .games import _clean_codex_entry
    clean = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        row = _clean_codex_entry({**e, "first_chapter": ""}, str(e.get("source") or "manual"))
        if row:
            clean.append(row)
    return clean[:limit] if limit is not None else clean


def add_member(campaign: dict[str, Any], game: dict[str, Any]) -> None:
    """Вписать партию в члены кампании — один раз, каким бы способом она ни входила."""
    members = [x for x in campaign.setdefault("games", []) if not (isinstance(x, dict) and x.get("id") == game["id"])]
    members.append({"id": game["id"], "title": str(game.get("title") or "")[:60], "added_at": _now()})
    campaign["games"] = members


def _portrait_file(campaign: dict[str, Any], name: str):
    """Файл портрета в папках партий кампании — своих картинок кампания не хранит."""
    for x in campaign.get("games") or []:
        member_id = x.get("id") if isinstance(x, dict) else None
        if storage._safe_id(member_id):
            p = config.saves_dir / member_id / "images" / name
            if p.is_file():
                return p
    return None


def start_from_game(game: dict[str, Any], title: str = "") -> dict[str, Any]:
    """Кампания из существующей партии: её мир — канон, она — первый рассказ.

    Имя мира — явное, иначе название мира партии (кроме «Своего мира»), иначе заголовок.
    """
    setting = game.get("setting") if isinstance(game.get("setting"), dict) else {}
    world = str(setting.get("name") or "")
    if world == SETTINGS["custom"]["name"]:
        world = ""
    campaign = storage.new_campaign(str(title or "").strip() or world or str(game.get("title") or ""), setting,
                                    str(game.get("mode") or "classic"))
    campaign["lore"] = canon_lore(game.get("lore"))
    campaign["codex"] = canon_codex(game.get("codex"))
    game["campaign_id"] = campaign["id"]
    add_member(campaign, game)
    storage.save(game)
    storage.save_campaign(campaign)
    return campaign


def seed_party(campaign: dict[str, Any], title: str = "", mode: str = "", length: str = "normal",
               master: str = "ai") -> dict[str, Any]:
    """Новая партия в кампании: мир, режим и копия канона — знания становятся её собственными.

    Портрет записи переносится файлом из партий кампании; файла нет — ссылка снимается,
    картинка не показывается.
    """
    world_mode = str(campaign.get("mode") or "classic")
    game = storage.new_game(title, "custom", "", mode if mode in MODES else world_mode, length)
    game["setting"] = {"name": campaign["setting"]["name"], "description": campaign["setting"]["description"]}
    if not str(title or "").strip():
        game["title"] = f"{campaign['title']}. Рассказ {len(campaign.get('games') or []) + 1}"[:60]
    game["master_mode"] = "human" if master == "human" else "ai"
    game["campaign_id"] = campaign["id"]
    lore = canon_lore(campaign.get("lore"), CANON_LORE)
    img_dir = config.saves_dir / game["id"] / "images"
    for entry in lore:
        if not entry["portrait"]:
            continue
        src = _portrait_file(campaign, entry["portrait"])
        try:
            if src is None:
                raise FileNotFoundError(entry["portrait"])
            img_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, img_dir / entry["portrait"])
        except OSError:
            entry["portrait"] = ""
    game["lore"] = lore
    game["codex"] = canon_codex(campaign.get("codex"), CANON_CODEX)
    storage.save(game)
    add_member(campaign, game)
    storage.save_campaign(campaign)
    return game


def _world_chronicle(campaign: dict[str, Any], mine: Any) -> list[str]:
    """Итоги прошлых партий — строками промпта, по хронологии, в бюджете.

    Берём сfreshих: когда бюджет кончается, более старые итоги остаются за пределами
    промпта (в кампании они целы). Первый итог длиннее бюджета — режем его одного.
    """
    picked: list[str] = []
    used = 0
    for row in reversed(campaign.get("chronicle") or []):
        # запись без id партии — испорченная: её не обновить и не убрать, в промпт не берём
        if not isinstance(row, dict) or not row.get("game_id") or row.get("game_id") == mine:
            continue
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        title = str(row.get("title") or "").strip()[:60]
        line = f"- {title + ': ' if title else ''}{text}"
        if used + len(line) > WORLD_CHRONICLE_CHARS:
            if not picked:
                picked.append(line[:WORLD_CHRONICLE_CHARS].rstrip())
            break
        picked.append(line)
        used += len(line)
    picked.reverse()
    return picked


def _legacy_row(hero: dict[str, Any]) -> str:
    """Строка наследия: «- Имя (раса, класс, N ур.) — судьба · спутники: …» — из того, что есть."""
    name = str(hero.get("name") or "").strip()[:60]
    bits = [str(hero.get(k) or "").strip()[:40] for k in ("race", "class")]
    bits = [b for b in bits if b]
    level = hero.get("level")
    if isinstance(level, int) and not isinstance(level, bool) and level > 0:
        bits.append(f"{min(level, 99)} ур.")
    head = name + (f" ({', '.join(bits)})" if bits else "")
    fate = str(hero.get("fate") or "").strip()[:200]
    mates = hero.get("companions") if isinstance(hero.get("companions"), list) else []
    mates = [str(x).strip()[:40] for x in mates if str(x).strip()][:6]
    tail = f" — {fate}" if fate else ""
    if mates:
        tail += f" · спутники: {', '.join(mates)}"
    return f"- {head}{tail}"


def world_block(game: dict[str, Any]) -> str:
    """Мир кампании в промпте мастера: летопись мира и наследие прошлых героев.

    Читается с диска при каждом сборе промпта — свежий для всех партий кампании. Итог и
    наследие самой партии не показываем: для неё это не прошлое мира, а её собственный
    путь. Нет файла кампании — пустая строка: партия работает как самостоятельная.
    """
    campaign = storage.load_campaign(game.get("campaign_id") or "")
    if not campaign:
        return ""
    blocks: list[str] = []
    entries = _world_chronicle(campaign, game.get("id"))
    if entries:
        blocks.append("ЛЕТОПИСЬ МИРА (итоги прошлых партий этого мира — установленные факты, "
                      "случившиеся до героя; не пересказывай заново):\n" + "\n".join(entries))
    heroes = [h for h in campaign.get("legacy") or []
              if isinstance(h, dict) and h.get("game_id") and h.get("game_id") != game.get("id")
              and str(h.get("name") or "").strip()]
    if heroes:
        blocks.append("НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ (их дела и имена в мире известны; вспоминай, "
                      "когда это уместно):\n" + "\n".join(_legacy_row(h) for h in heroes[-LEGACY_ROWS:]))
    return "\n\n".join(blocks)


@router.get("/api/campaigns")
async def list_campaigns() -> dict[str, Any]:
    """Сводки кампаний — карточки в лобби."""
    return {"campaigns": storage.list_campaigns()}


@router.post("/api/campaigns")
async def start_campaign(req: StartCampaignReq) -> dict[str, Any]:
    """Начать кампанию с существующей партии: её мир — канон, она — первый рассказ."""
    game = storage.load(req.game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("campaign_id"):
        raise HTTPException(409, "партия уже в кампании")
    campaign = start_from_game(game, req.title)
    return {"campaign": campaign, "game_id": game["id"]}


@router.post("/api/campaigns/{campaign_id}/games")
async def new_campaign_game(campaign_id: str, req: CampaignGameReq) -> dict[str, Any]:
    """Новая партия в этом мире — с копией канона; герой создаётся как обычно."""
    campaign = storage.load_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, "кампания не найдена")
    return seed_party(campaign, req.title, req.mode, req.length, req.master)
