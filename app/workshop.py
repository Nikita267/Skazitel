"""Мастерская переносимых приключений. Только данные и закрытый набор действий."""
from __future__ import annotations

import json
import re
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import storage, world
from .access import require_editor
from .config import config
from .gm import STAT_KEYS

router = APIRouter()
Name = Annotated[str, Field(min_length=1, max_length=60)]
_LIMIT = 1024 * 1024


class PartReq(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True, str_max_length=1200)


class HeroReq(PartReq):
    name: Name
    race: str = "человек"
    profession: str = "странник"
    appearance: str = ""
    personality: str = ""
    stats: dict[str, Annotated[int, Field(ge=6, le=18)]] = {}
    gold: int = Field(10, ge=0, le=99999)
    max_hp: int = Field(25, ge=10, le=40)


class PersonReq(PartReq):
    name: Name
    personality: str = ""
    goal: str = ""
    location: str = ""
    secret: str = ""
    companion: bool = False
    loyalty: int = Field(50, ge=0, le=100)
    attitude: int = Field(0, ge=-100, le=100)


class EntryReq(PartReq):
    title: Name
    text: str = ""


class GiftReq(EntryReq):
    start: bool = False


class QuestReq(PartReq):
    title: Name
    note: str = Field("", max_length=200)
    status: Literal["active", "done", "failed", "hidden"] = "active"


class OperationReq(PartReq):
    target: str = Field("", max_length=150)
    amount: int = Field(0, ge=-9999, le=9999)


class ConditionReq(OperationReq):
    kind: Literal["turn", "action", "scene", "item", "ability", "active", "done", "location", "weather", "gold"]


class EffectReq(OperationReq):
    kind: Literal["item", "take", "ability", "active", "done", "failed", "gold", "attitude", "weather"]


class EventReq(EntryReq):
    when: list[ConditionReq] = Field(min_length=1, max_length=10)
    then: list[EffectReq] = Field(min_length=1, max_length=10)


class AdventureReq(PartReq):
    format: Literal["skazitel-adventure"]
    version: int = Field(ge=1, le=1)
    title: Name
    world: Name
    description: str = Field("", max_length=4000)
    opening: str = Field("", max_length=5000)
    mode: Literal["classic", "novel", "hardcore"] = "classic"
    rules: str = Field("", max_length=1200)
    hero: HeroReq | None = None
    lore: list[EntryReq] = Field(default_factory=list, max_length=50)
    people: list[PersonReq] = Field(default_factory=list, max_length=40)
    quests: list[QuestReq] = Field(default_factory=list, max_length=30)
    items: list[GiftReq] = Field(default_factory=list, max_length=40)
    abilities: list[GiftReq] = Field(default_factory=list, max_length=20)
    events: list[EventReq] = Field(default_factory=list, max_length=60)

    @model_validator(mode="after")
    def references(self):
        if self.hero and set(self.hero.stats) - set(STAT_KEYS):
            raise ValueError("Неизвестная характеристика героя")
        if sum(p.companion for p in self.people) > 1:
            raise ValueError("Выберите одного спутника")
        if self.hero and any(p.name.casefold() == self.hero.name.casefold() for p in self.people):
            raise ValueError("Имя героя совпадает с именем персонажа")
        for group in (self.people, self.quests, self.items, self.abilities, self.lore, self.events):
            if len({(p.name if isinstance(p, PersonReq) else p.title).casefold() for p in group}) != len(group):
                raise ValueError("Повторяется имя или название в одном разделе")
        targets = {"item": self.items, "take": self.items, "ability": self.abilities, "active": self.quests,
                   "done": self.quests, "failed": self.quests}
        for event in self.events:
            for op in [*event.when, *event.then]:
                if op.kind not in ("turn", "gold") and not op.target:
                    raise ValueError(f"Заполните цель события «{event.title}»")
                if op.kind in targets and not any(op.target == row.title for row in targets[op.kind]):
                    raise ValueError(f"В событии «{event.title}» нет объекта «{op.target}»")
                if op.kind == "attitude" and not any(op.target == p.name for p in self.people):
                    raise ValueError(f"Нет персонажа «{op.target}»")
                if op.kind == "weather" and op.target not in world._WEATHER:
                    raise ValueError("Погода выбирается из списка мира")
                if op.kind == "turn" and op.amount < 1:
                    raise ValueError("Первый ход имеет номер 1")
        return self


async def _document(request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _LIMIT:
            raise HTTPException(413, "Сценарий больше 1 МБ")
        raw.extend(chunk)
    try:
        return AdventureReq.model_validate_json(bytes(raw))
    except ValidationError as error:
        issue = error.errors(include_input=False)[0]
        field = ".".join(map(str, issue["loc"]))
        message = issue["msg"].removeprefix("Value error, ") if issue["type"] == "value_error" else (
            "Проверьте название, тип и допустимую длину поля " + (field or "сценария"))
        raise HTTPException(400, message)


def _path(key):
    if not re.fullmatch(r"[a-f0-9]{12}", key):
        raise HTTPException(404, "Приключение не найдено")
    return config.saves_dir / "workshop" / (key + ".json")


def _read(key, request=None):
    try:
        data = json.loads(_path(key).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data["id"] != key or not data["revision"]:
            raise ValueError()
        AdventureReq.model_validate(data["scenario"])
    except FileNotFoundError:
        raise HTTPException(404, "Приключение не найдено")
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(409, "Не удалось прочитать сценарий")
    if request and request.headers.get("if-match") != data["revision"]:
        raise HTTPException(409, "Сценарий изменён в другой вкладке. Сохраните свою копию")
    return data


def _save(key, story):
    path = _path(key)
    path.parent.mkdir(exist_ok=True, parents=True)
    data = {"id": key, "revision": uuid.uuid4().hex, "scenario": story.model_dump()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return data


@router.get("/api/workshop")
async def catalog():
    rows = []
    for path in (config.saves_dir / "workshop").glob("*.json"):
        try:
            doc = _read(path.stem)
        except HTTPException:
            continue
        rows.append({"title": doc["scenario"]["title"], "id": doc["id"]})
    return {"items": sorted(rows, key=lambda x: x["title"].casefold())}


@router.post("/api/workshop")
async def create(request: Request):
    return _save(uuid.uuid4().hex[:12], await _document(request))


@router.post("/api/workshop/check")
async def check(request: Request):
    return {"scenario": (await _document(request)).model_dump()}


@router.get("/api/workshop/{key}")
async def load(key: str):
    return _read(key)


@router.put("/api/workshop/{key}")
async def update(key: str, request: Request):
    story = await _document(request)
    _read(key, request)
    return _save(key, story)


@router.delete("/api/workshop/{key}")
async def delete(key: str, request: Request):
    _read(key, request)
    _path(key).unlink()
    return {"ok": True}


def _scenario(game):
    if not game.get("scenario"):
        return None
    try:
        return AdventureReq.model_validate(game["scenario"])
    except ValidationError:
        return None


def _give(char, title):
    from .turn import _inventory_cap
    inv = char.setdefault("inventory", [])
    if title in inv or any(e.get("name") == title for e in char.get("equipment", [])):
        return
    pending = char.get("pending_loot", [])
    if len(inv) < _inventory_cap(char):
        inv.append(title)
        if title in pending:
            pending.remove(title)
    elif title not in pending:
        char["pending_loot"] = pending + [title]


def prepare_character(game):
    story = _scenario(game)
    char = game.get("character")
    if not story or not char:
        return
    for item in story.items:
        if item.start:
            _give(char, item.title)
    for ability in story.abilities:
        if ability.start and ability.title not in char.setdefault("abilities", []):
            char["abilities"].append(ability.title)


@router.post("/api/workshop/launch")
async def launch(request: Request):
    from .turn import _ch_id, _lore_keywords, _norm_hero_sheet, _now
    story = await _document(request)
    game = storage.new_game(story.title, "custom", mode=story.mode)
    game["setting"] = {"name": story.world, "description": story.description}
    game["scenario"] = story.model_dump()
    if story.hero:
        char = story.hero.model_dump()
        char["class"] = char.pop("profession")
        game["character"] = _norm_hero_sheet({**char, "inventory": [], "abilities": []})
        prepare_character(game)
    game["realm"] = {"people": [p.model_dump(exclude={"companion"}) for p in story.people]}
    for p in story.people:
        if p.companion:
            game["companion"] = {"name": p.name, "personality": p.personality, "appearance": ""}
    game["quests"] = [q.model_dump() for q in story.quests if q.status != "hidden"]
    game["lore"] = [{"title": e.title, "content": e.text, "keywords": _lore_keywords(e.title, []),
                     "enabled": True, "portrait": ""} for e in story.lore]
    game["codex"] = [{"id": _ch_id(), "title": e.title, "text": e.text, "kind": "item",
                      "first_chapter": "", "source": "manual"} for e in story.items]
    if story.opening:
        game["messages"].append({"role": "assistant", "ts": _now(), "content": story.opening})
    storage.save(game)
    return {"id": game["id"]}


@router.get("/api/games/{game_id}/workshop")
async def template(game_id: str, request: Request):
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "Партия не найдена")
    require_editor(game, request)
    original = _scenario(game)
    if original:
        return {"scenario": original.model_dump()}
    setting = game["setting"]
    doc = {"format": "skazitel-adventure", "version": 1, "title": game["title"][:60],
           "world": setting["name"][:60], "description": setting.get("description", "")[:4000],
           "mode": game.get("mode", "classic")}
    char = game.get("character")
    if char:
        doc["hero"] = {"name": char["name"][:60], "profession": char.get("class") or "странник",
                       "stats": {k: min(18, max(6, v)) for k, v in char.get("stats", {}).items() if k in STAT_KEYS},
                       "gold": min(99999, max(0, char.get("gold", 10))),
                       **{k: char.get(k) or "" for k in ("personality", "appearance", "race")}}
        for group, key, limit in [("items", "inventory", 40), ("abilities", "abilities", 20)]:
            doc[group] = [{"title": s[:60], "start": True} for s in char.get(key, [])[:limit] if s.strip()]
    doc["lore"] = [{"title": e["title"][:60], "text": e.get("content", "")[:1200]}
                   for e in game.get("lore", [])[:50] if e.get("title")]
    doc["quests"] = [{"title": q["title"][:60], "note": q.get("note", "")[:200]}
                     for q in game.get("quests", [])[:30] if q.get("title")]
    doc["people"] = [{"name": p["name"], "goal": p.get("goal", ""), "personality": p.get("personality", ""),
                      "companion": p["name"] == (game.get("companion") or {}).get("name")}
                     for p in (game.get("realm") or {}).get("people", [])[:40] if p.get("name")]
    try:
        return {"scenario": AdventureReq.model_validate(doc).model_dump()}
    except ValidationError:
        raise HTTPException(400, "Проверьте имена персонажей, предметов и записи мира перед переносом")


def context(game, recent):
    story = _scenario(game)
    if not story:
        return ""
    lines = ["ПРАВИЛА ПРИКЛЮЧЕНИЯ", story.rules]
    fired = set((game.get("scenario_progress") or {}).get("events", []))
    lines += [event.title + " — " + event.text for event in story.events if event.title in fired][-4:]
    char = game.get("character") or {}
    for ability in story.abilities:
        if ability.title in char.get("abilities", []) and ability.text:
            lines.append(ability.title + " — " + ability.text)
    return "\n".join(lines)[:2200]


def _matches(game, op, action, narrative, turn):
    char = game["character"]
    target = op.target
    if op.kind == "turn":
        return turn >= op.amount
    if op.kind == "gold":
        return char.get("gold", 0) >= op.amount
    if op.kind in ("action", "scene"):
        return target.casefold() in (action if op.kind == "action" else narrative).casefold()
    if op.kind == "weather":
        return world._read(game)["weather"] == target
    if op.kind == "location":
        return (game.get("atlas") or {}).get("current") == target
    if op.kind in ("item", "ability"):
        return target in char.get("inventory" if op.kind == "item" else "abilities", [])
    return any(q["title"] == target and q["status"] == op.kind for q in game["quests"])


def _apply(game, story, op):
    char = game["character"]
    target = op.target
    if op.kind == "item":
        _give(char, target)
    elif op.kind == "take":
        if target in char.get("inventory", []):
            char["inventory"].remove(target)
    elif op.kind == "ability":
        if target not in char.setdefault("abilities", []):
            char["abilities"].append(target)
    elif op.kind == "weather":
        game["world"] = {**world._read(game), "weather": target}
    elif op.kind == "attitude":
        for p in (game.get("realm") or {}).get("people", []):
            if p["name"] == target:
                p["attitude"] = min(100, max(-100, p.get("attitude", 0) + op.amount))
    elif op.kind == "gold":
        char["gold"] = max(0, char.get("gold", 0) + op.amount)
    else:
        quest = next((q for q in game["quests"] if q["title"] == target), None)
        if not quest:
            quest = next(q.model_dump() for q in story.quests if q.title == target)
            game["quests"].append(quest)
        quest["status"] = op.kind


def settle(game, state, narrative):
    story = _scenario(game)
    if not story or not game.get("character") or not game["messages"]:
        return
    msg = game["messages"][-1]
    if msg.get("role") != "assistant":
        return
    actions = []
    for m in reversed(game["messages"][:-1]):
        if m["role"] == "assistant":
            break
        if m["role"] == "user":
            actions.append(m["content"])
    turn = sum(m["role"] == "assistant" for m in game["messages"]) - int(bool(story.opening))
    action = "\n".join(reversed(actions))
    fired = list((game.get("scenario_progress") or {}).get("events", []))
    for event in story.events:
        if event.title in fired or not all(_matches(game, op, action, narrative, turn) for op in event.when):
            continue
        for op in event.then:
            _apply(game, story, op)
        fired.append(event.title)
        msg.setdefault("scenario_events", []).append(event.title + (" — " + event.text if event.text else ""))
    game["scenario_progress"] = {"events": fired}
