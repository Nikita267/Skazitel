# -*- coding: utf-8 -*-
"""Карточки персонажей SillyTavern: PNG со встроенными данными, JSON и CHARX.

Карточка становится записью знаний мира (НПС) или спутником героя; портрет — сам PNG
карточки, вшитый лорбук расходится отдельными записями знаний.

Спецификация Character Card V3 (kwaroran/character-card-spec-v3, SPEC_V3.md): карточка
лежит в tEXt-чанке ccv3 как base64 от JSON; для совместимости в файле может быть V2-чанк
chara — при обоих берётся ccv3, только chara — помечается как заполненный из совместимости.
Встроенные ассеты (чанки chara-ext-asset_:…) не читаются: спецификация советует новым
приложениям их не поддерживать. CHARX — zip с card.json в корне.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import random
import re
import struct
import uuid
import zipfile
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import storage
from .config import config
from .games import _IMAGE_NAME_RE
from .turn import _lore_keywords

router = APIRouter()

MAX_CARD = 20 * 1024 * 1024     # сама карточка: PNG с портретом бывает и в десять мегабайт
MAX_BOOK_ENTRIES = 30           # сколько записей лорбука переедет в знания мира
MAX_KEYS = 8                    # ключей у записи — как у записи знаний, добавленной руками
MAX_LORE = 50                   # предел знаний мира (тот же, что у PUT /lore)

_CBS = re.compile(r"\{\{(.*?)\}\}", re.S)
# одно объяснение на все «это не то»: что просили — PNG с данными, JSON или CHARX
_NOT_A_CARD = HTTPException(400, "это не карточка: ожидался PNG со встроенными данными, JSON или CHARX")


class CharCardReq(BaseModel):
    data: str                   # JSON-текст либо PNG или CHARX в base64 (можно data-URL)
    who: str = "npc"            # npc | companion
    replace: bool = False       # заменить существующую запись или спутника


def _png_text(raw: bytes) -> dict[str, bytes]:
    """tEXt-чанки PNG: {ключ: текст}. Оборванный файл читается до первого сбоя."""
    out: dict[str, bytes] = {}
    pos = 8                                   # сигнатура
    while pos + 12 <= len(raw):
        length, kind = struct.unpack(">I4s", raw[pos:pos + 8])
        body = raw[pos + 8:pos + 8 + length]
        if len(body) != length:
            break
        if kind == b"tEXt" and b"\x00" in body:
            key, _, text = body.partition(b"\x00")
            out.setdefault(key.decode("latin-1", "replace"), text)
        pos += length + 12
        if kind == b"IEND":
            break
    return out


def _from_b64(text: bytes) -> Any:
    """base64 (без учёта паддинга и пробелов) -> JSON."""
    s = b"".join(text.split())
    try:
        return json.loads(base64.b64decode(s + b"=" * (-len(s) % 4)).decode("utf-8"))
    except (binascii.Error, ValueError):
        raise HTTPException(400, "встроенная карточка повреждена: не base64-JSON")


def _card_of(obj: Any) -> tuple[dict[str, Any], str]:
    """Данные карточки и версия по спецификации: v3, v2 или v1 (плоский JSON)."""
    if not isinstance(obj, dict):
        raise HTTPException(400, "это не персонаж: карточка должна быть объектом с именем и описанием")
    spec = str(obj.get("spec") or "")
    if spec.startswith("lorebook") or ("name" not in obj and "entries" in obj):
        raise HTTPException(400, "это лорбук (знания мира), а не персонаж — его импортируют карточкой мира")
    if isinstance(obj.get("data"), dict) and (spec.startswith("chara_card") or "name" not in obj):
        return obj["data"], {"chara_card_v3": "v3"}.get(spec, "v2")
    return obj, "v1"


def _keys_of(value: Any) -> list[str]:
    """Ключи записи лорбука: список строк либо строка через запятую — так хранит
    мировые данные (World Info) сам SillyTavern."""
    items = value.split(",") if isinstance(value, str) else value if isinstance(value, list) else []
    return [str(k).strip() for k in items if str(k).strip()]


def _book_entries(card: dict[str, Any]) -> list[dict[str, Any]]:
    book = card.get("character_book")
    entries = book.get("entries") if isinstance(book, dict) else None
    if isinstance(entries, dict):   # нумерованный словарь — формат World Info SillyTavern
        entries = list(entries.values())
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for e in entries:
        content = str(e.get("content") or "").strip() if isinstance(e, dict) else ""
        if not content:
            continue   # пустая запись ничего не сообщает — и в SillyTavern не срабатывает
        out.append({"keys": _keys_of(e.get("keys")) + _keys_of(e.get("secondary_keys")),
                    "content": content,
                    "enabled": e.get("enabled", True) is not False,
                    "constant": bool(e.get("constant")),
                    "title": str(e.get("name") or e.get("comment") or "").strip()[:80]})
        if len(out) >= MAX_BOOK_ENTRIES:
            break
    return out


def parse_card(data: str) -> dict[str, Any]:
    """Карточка персонажа из JSON-текста, PNG или CHARX (base64, можно data-URL).

    Возвращает name, description, personality, scenario, creator, version (v3|v2|v1),
    backfilled (данные из чанка chara), png (байты файла, если карточка — PNG) и entries
    вшитого лорбука. Ошибки — HTTPException с причиной.
    """
    if len(data) > MAX_CARD * 4 // 3 + 1024:
        raise HTTPException(413, "карточка больше 20 МБ")
    text = re.sub(r"^data:[^,]*,", "", data.strip()).lstrip("\ufeff").strip()   # метка BOM — до пробелов
    png, backfilled = None, False
    if text.startswith(("{", "[")):   # массив — тоже JSON: объясним, что это не персонаж
        card, version = _card_of(_json(text))
    else:
        raw = _to_bytes(text)
        if raw.startswith(b"\x89PNG"):
            chunks = _png_text(raw)
            key = "ccv3" if "ccv3" in chunks else "chara" if "chara" in chunks else ""
            if not key:
                raise HTTPException(400, "в PNG нет встроенной карточки (чанков ccv3 или chara) — это просто картинка")
            card, version = _card_of(_from_b64(chunks[key]))
            png, backfilled = raw, key == "chara"
        elif raw[:2] == b"PK":
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    card, version = _card_of(json.loads(z.read("card.json").decode("utf-8")))
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(400, "в CHARX нет card.json или он повреждён")
        else:
            raise _NOT_A_CARD
    name = str(card.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "в карточке нет имени персонажа")
    entries = _book_entries(card)
    card_text = " ".join(str(card.get(k) or "").strip() for k in ("description", "personality", "scenario", "first_mes"))
    if not card_text.strip() and not entries:
        raise HTTPException(400, "карточка пустая: нет ни описания, ни реплик, ни лорбука")
    return {"name": name[:80], "description": str(card.get("description") or "").strip(),
            "personality": str(card.get("personality") or "").strip(),
            "scenario": str(card.get("scenario") or "").strip(),
            "creator": str(card.get("creator") or "").strip()[:80],
            "version": version, "backfilled": backfilled, "png": png, "entries": entries}


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        raise HTTPException(400, "это не JSON и не карточка: ожидался PNG, JSON или CHARX")


def _to_bytes(text: str) -> bytes:
    try:
        return base64.b64decode("".join(text.split()), validate=False)
    except (binascii.Error, ValueError):
        raise _NOT_A_CARD


def resolve_cbs(text: str, char: str, user: str) -> str:
    """Фигурные подстановки карточки: {{char}} и {{user}} — имена, выбор из списка — один
    раз при импорте, комментарии и скрытые ключи убираются; незнакомые остаются как есть."""
    def sub(m: re.Match[str]) -> str:
        body, low = m.group(1).strip(), m.group(1).strip().lower()
        if low == "char":
            return char
        if low == "user":
            return user
        if low.startswith(("random:", "pick:")):
            options = [o.strip() for o in body.split(":", 1)[1].split(",") if o.strip()]
            return random.choice(options) if options else ""
        if low.startswith("roll:"):
            n = re.fullmatch(r"\s*(\d+)\s*", body[5:])
            return str(random.randint(1, int(n[1]))) if n and int(n[1]) > 0 else ""
        if body.startswith("//") or low.startswith(("comment:", "hidden_key:", "hidden:")):
            return ""
        return m.group(0)

    return _CBS.sub(sub, text)


def _save_portrait(game_id: str, png: bytes) -> str:
    """PNG карточки — в картинки партии под честным именем; вернуть имя файла."""
    fname = f"card_{uuid.uuid4().hex[:8]}.png"
    img_dir = config.saves_dir / game_id / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    (img_dir / fname).write_bytes(png)
    return fname


@router.post("/api/games/{game_id}/import/character")
async def import_character(game_id: str, req: CharCardReq) -> dict[str, Any]:
    """Карточка SillyTavern → запись знаний мира (НПС) или спутник; портрет — сам PNG."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.who not in ("npc", "companion"):
        raise HTTPException(400, "who: npc | companion")
    card = parse_card(req.data)
    char = card["name"]
    user = str((game.get("character") or {}).get("name") or "герой")
    lore = game.get("lore") or []
    if not req.replace:
        clash = next((e for e in lore if str(e.get("title") or "").lower() == char.lower()), None)
        if clash:
            raise HTTPException(409, f"в знаниях мира уже есть «{char}» — заменить эту запись карточкой?")
        if req.who == "companion" and game.get("companion"):
            raise HTTPException(409, f"у героя уже есть спутник «{game['companion'].get('name', '')}» — заменить его «{char}»?")
    portrait = _save_portrait(game_id, card["png"]) if card["png"] else ""
    # карточка целиком — одна запись знаний: мастер видит описание, характер и ситуацию
    parts = [card["description"]]
    parts += [f"{label}: {card[field]}" for field, label in (("personality", "Характер"), ("scenario", "Ситуация")) if card[field]]
    content = resolve_cbs("\n\n".join(parts), char, user).strip()[:1200]
    lore = [e for e in lore if str(e.get("title") or "").lower() != char.lower()]
    lore.append({"title": char, "keywords": _lore_keywords(char, [k for e in card["entries"] for k in e["keys"]][:MAX_KEYS]),
                 "content": content or f"Персонаж из карточки SillyTavern (без описания).",
                 "enabled": True, "pinned": False, "portrait": portrait, "anchor": ""})
    added = 1
    for e in card["entries"]:   # вшитый лорбук — записями знаний: постоянные всегда в контексте
        title = e["title"] or (f"{char}: {e['keys'][0]}" if e["keys"] else "")
        if len(lore) >= MAX_LORE or not title or any(str(x.get("title") or "").lower() == title.lower() for x in lore):
            continue
        lore.append({"title": title[:80], "keywords": _lore_keywords(title, e["keys"][:MAX_KEYS]),
                     "content": resolve_cbs(e["content"], char, user).strip()[:1200],
                     "enabled": e["enabled"], "pinned": e["constant"], "portrait": "", "anchor": ""})
        added += 1
    game["lore"] = lore
    if req.who == "companion":
        game["companion"] = {"name": char[:40],
                             "appearance": resolve_cbs(card["description"], char, user).strip()[:400],
                             "personality": resolve_cbs(card["personality"], char, user).strip()[:400],
                             # якорь пуст: внешность для художника составится при первой картинке
                             "anchor": "", "portrait": portrait}
    storage.save(game)
    return {"who": req.who, "name": char, "portrait": portrait, "lore_added": added,
            "version": card["version"], "backfilled": card["backfilled"],
            "lore": game["lore"], "companion": game.get("companion")}
