"""Персонажи партии. Встречи и решения спутника фиксируем только на завершённом ходу."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import storage
from .access import require_editor
from .gm import WordIndex

router = APIRouter()
_FIELDS = {"personality": "характер", "motive": "мотив", "goal": "цель", "faction": "фракция",
           "secret": "тайна (не выдавай напрямую)", "location": "место", "condition": "состояние"}
_LIMIT = 120
_FAREWELL = "Отказывается идти дальше и покидает отряд."


class PersonReq(BaseModel):
    name: str
    personality: str | None = None
    motive: str | None = None
    goal: str | None = None
    faction: str | None = None
    secret: str | None = None
    location: str | None = None
    condition: str | None = None
    attitude: int | None = None
    loyalty: int | None = None


def _text(value, limit=180):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _number(value, low, high, default=0):
    return min(high, max(low, value)) if type(value) is int else default


def _heroes(game):
    others = (game.get("mp") or {}).get("players", [])
    heroes = [game.get("character"), *(p.get("hero") for p in others if isinstance(p, dict))]
    return {_text(p.get("name"), 60).casefold() for p in heroes if isinstance(p, dict)}


def _partner(game):
    return _text((game.get("companion") or {}).get("name"), 60)


def _cards(game):
    """Снимок без побочных эффектов, включая давнего спутника из старой партии."""
    result = {}
    heroes = _heroes(game)
    partner = _partner(game)
    data = game.get("realm")
    rows = data.get("people") if isinstance(data, dict) else None
    for row in rows[:_LIMIT] if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name"), 60)
        if not name or name.casefold() in heroes:
            continue
        memories = row.get("memories")
        card = {"name": name, "attitude": _number(row.get("attitude"), -100, 100),
                "loyalty": _number(row.get("loyalty"), 0, 100, 50),
                "memories": [m for m in memories[-12:] if isinstance(m, dict)
                             and _text(m.get("text"))] if isinstance(memories, list) else []}
        card.update({key: _text(row[key]) for key in _FIELDS if row.get(key)})
        result[name.casefold()] = card
    if partner:
        key = partner.casefold()
        if key not in result and len(result) >= _LIMIT:
            result.popitem()
        card = result.setdefault(key, {"attitude": 0, "loyalty": 50, "memories": []})
        card["name"] = partner
        if "personality" in game["companion"]:
            card["personality"] = _text(game["companion"]["personality"], 400)
    return result


def _describe(card):
    fields = [f"отношение {card['attitude']:+d}", f"верность {card['loyalty']}/100"]
    fields.extend(f"{label} — {card[key][:75]}" for key, label in _FIELDS.items() if card.get(key))
    fields.extend(f"помнит — {_text(m['text'], 96)}" for m in card["memories"][-2:])
    return card["name"] + ": " + "; ".join(fields)


def context(game, recent: str) -> str:
    cards = _cards(game)
    selected = []
    partner = cards.pop(_partner(game).casefold(), None)
    if partner:
        selected.append(_describe(partner))
    index = WordIndex(recent)
    for card in reversed(cards.values()):
        if index.has(card["name"]):
            selected.append(_describe(card))
            if len(selected) == 4:
                break
    if not selected:
        return ""
    return ("ПЕРСОНАЖИ. Учитывай цели, память и доверие при решениях.\n" + "\n".join(selected))[:1500]


def brief(game, recent: str) -> str:
    card = _cards(game).get(_partner(game).casefold())
    if not card:
        return recent
    return f"{recent}\nЛичная память и намерения спутника. Действуй по характеру и целям.\n{_describe(card)}"


def reaction(game) -> str:
    """Решение без вызова модели. Пустая строка оставляет обычный ход спутника."""
    card = _cards(game).get(_partner(game).casefold())
    if not card:
        return ""
    loyalty = card["loyalty"]
    if loyalty == 0:
        return _FAREWELL
    if loyalty <= 20:
        return "Отказывается помогать. «Сначала докажи, что тебе можно доверять»."
    if loyalty <= 35 or card["attitude"] <= -50:
        return "Спорит с героем и требует объяснить, чем оправдан риск."
    turns = sum(m.get("role") == "assistant" for m in game.get("messages") or [])
    if loyalty >= 70 and card.get("goal") and turns % 3 == 0:
        return f"Берёт инициативу и предлагает следующий шаг к своей цели — {card['goal']}."
    return ""


def settle(game, state, narrative: str) -> None:
    from .turn import _split_npc_title

    cards = _cards(game)
    heroes = _heroes(game)
    partner = _partner(game).casefold()
    seen = set()
    log = game.get("messages") or []
    turn = sum(m.get("role") == "assistant" for m in log)
    # Когда ведёт человек, ход спутника записан после ответа героя.
    last = next((m for m in reversed(log[-2:]) if m.get("role") == "companion"), {})
    action = last.get("content") if last.get("role") == "companion" and (
        _text(last.get("name")).casefold() == partner) else ""
    leaving = partner and action == _FAREWELL
    sentences = [(s.strip(), WordIndex(s)) for s in re.split(r"(?<=[.!?…])\s+|\n+", narrative) if s.strip()]

    def remember(card, note):
        if not note:
            note = next((s for s, index in sentences if index.has(card["name"])), "")
        if note:
            card["memories"] = card["memories"][-11:] + [{"turn": turn, "text": _text(note, 220)}]

    rows = state.get("npc_updates")
    for update in rows[:30] if isinstance(rows, list) else ():
        if not isinstance(update, dict):
            continue
        name, role = _split_npc_title(_text(update.get("name"), 60))
        key = name.casefold()
        if not key or key in heroes or key in seen or (key not in cards and len(cards) >= _LIMIT):
            continue
        seen.add(key)
        card = cards.setdefault(key, {"name": name, "attitude": 0, "loyalty": 50, "memories": []})
        for field in _FIELDS:
            value = _text(update.get(field))
            if value and (not card.get(field) or field in ("condition", "location")):
                card[field] = value
        for field, low in (("attitude", -100), ("loyalty", 0)):
            delta = _number(update.get(field + "_delta"), -20, 20)
            card[field] = _number(card[field] + delta, low, 100)
        if not (key == partner and leaving):
            remember(card, _text(update.get("note")) or role)
    for key, card in cards.items():
        if key == partner and leaving:
            remember(card, action)
            card["condition"] = "Вне отряда"
            game["companion"] = None
        elif key not in seen:
            remember(card, action if key == partner else "")
    if cards:
        game["realm"] = {"people": list(cards.values())}


def _load(game_id):
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "Партия не найдена")
    return game


@router.get("/api/games/{game_id}/realm")
async def get_realm(game_id: str, request: Request):
    game = _load(game_id)
    cards = _cards(game)
    editable = True
    try:
        require_editor(game, request)
    except HTTPException as error:
        if error.status_code != 403:
            raise
        editable = False
        for card in cards.values():
            card.pop("secret", None)
    return {"people": list(cards.values()), "companion": _partner(game), "editable": editable}


@router.put("/api/games/{game_id}/realm")
async def put_person(game_id: str, req: PersonReq, request: Request):
    game = _load(game_id)
    require_editor(game, request)
    cards = _cards(game)
    name = _text(req.name, 60)
    key = name.casefold()
    if not key or key in _heroes(game):
        raise HTTPException(400, "Введите имя персонажа, отличное от имён игроков")
    if key not in cards and len(cards) >= _LIMIT:
        raise HTTPException(400, "Уже записано 120 персонажей")
    card = cards.setdefault(key, {"name": name, "attitude": 0, "loyalty": 50, "memories": []})
    for field in _FIELDS:
        if getattr(req, field) is not None:
            card[field] = _text(getattr(req, field))
    if req.attitude is not None:
        card["attitude"] = _number(req.attitude, -100, 100)
    if req.loyalty is not None:
        card["loyalty"] = _number(req.loyalty, 0, 100)
    if key == _partner(game).casefold() and req.personality is not None:
        card["personality"] = _text(req.personality, 400)
        game["companion"]["personality"] = card["personality"]
    game["realm"] = {"people": list(cards.values())}
    storage.save(game)
    return {"people": game["realm"]["people"], "companion": _partner(game), "editable": True}
