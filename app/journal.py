"""Дневник партии. Поиск и краткая сводка не вызывают модель."""
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import storage
from .access import require_editor

router = APIRouter()


class EntryReq(BaseModel):
    kind: Literal["promise", "thread", "fact", "bookmark"]
    title: str = Field("", max_length=80)
    text: str = Field("", max_length=500)
    index: int = -1
    due: int = Field(0, ge=0, le=99999)


def _game(game_id):
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "Партия не найдена")
    return game


def _turn(game):
    return sum(m["role"] == "assistant" and not m.get("interrupted") for m in game["messages"][1:])


def _entries(game):
    return [e for e in game.get("journal") or [] if isinstance(e, dict) and e.get("id") and e.get("text")]


def _active(game):
    seen = set()
    for entry in _entries(game):
        if entry.get("done"):
            continue
        if entry.get("kind") == "fact":
            key = entry["title"].casefold()
            if key in seen:
                continue
            seen.add(key)
        yield entry


def context(game, recent):
    turn = _turn(game)
    lines = []
    for e in _active(game):
        due = e.get("due", 0)
        prefix = {"fact": "Подтверждённый факт", "promise": "Обещание", "thread": "Открытая линия"}.get(e["kind"], "Запись")
        if due:
            prefix += " (срок наступил)" if turn >= due else f" (через {due-turn} ход.)"
        title = e["title"]
        rank = (bool(due and due <= turn), bool(title and title.casefold() in recent.casefold()), e["kind"] == "fact")
        lines.append((rank, f"{prefix} {title} — {e['text']}"))
    lines.sort(key=lambda pair: pair[0], reverse=True)
    return "ДНЕВНИК (подтверждённые факты важнее прежних сведений)\n" + "\n".join(
        text for _, text in lines[:8])[:1600] if lines else ""


def settle(game, state, narrative):
    """Фиксируем реальные изменения с учётом ограничений здоровья и уровня."""
    msg = next((m for m in reversed(game["messages"]) if m["role"] == "assistant"), {})
    snap = msg.get("state_before") or {}
    before = snap.get("character") or {}
    after = game.get("character") or {}
    if before:
        msg["changes"] = {"hp": after.get("hp", 0)-before.get("hp", 0),
                          "gold": after.get("gold", 0)-before.get("gold", 0),
                          "xp": game.get("xp", 0)-snap.get("xp", 0),
                          "quests": [q["title"] for q in game.get("quests", []) if q not in snap.get("quests", [])][:8],
                          "items": list(after.get("pending_loot", []))[:8]}


def contribute(campaign, game):
    """Подтверждённая свежая запись заменяет старую независимо от длины текста."""
    versions = campaign.get("fact_sources", {})
    known = {e["title"].casefold(): e for e in campaign["lore"]}
    for e in _active(game):
        if e["kind"] != "fact":
            continue
        key = e["title"].casefold()
        if e["ts"] <= versions.get(key, {}).get("ts", ""):
            continue
        if key not in known:
            if len(known) >= 500:
                continue
            known[key] = {"title":e["title"],"keywords":[e["title"]],"enabled":True}
            campaign["lore"].append(known[key])
        known[key]["content"] = e["text"]
        versions[key] = {"ts": e["ts"], "source": game["id"], "text": e["text"]}
    if versions:
        campaign["fact_sources"] = versions


def _view(game):
    messages = game["messages"]
    last = [m["content"][:220] for m in messages if m["role"] == "assistant" and not m.get("interrupted")][-3:]
    recap = "\n".join(([game["chronicle"][-500:]] if game.get("chronicle") else []) + last)
    return {"turn": _turn(game), "recap": recap, "entries": _entries(game),
            "marks": [i for i,m in enumerate(messages) if m.get("bookmark")],
            "changes": [dict(m["changes"], index=i) for i,m in reversed(list(enumerate(messages)))
                        if isinstance(m.get("changes"),dict)][:12]}


@router.get("/api/games/{game_id}/journal")
async def get_journal(game_id: str):
    return _view(_game(game_id))


@router.post("/api/games/{game_id}/journal")
async def add_entry(game_id: str, req: EntryReq, request: Request):
    game = _game(game_id)
    require_editor(game, request)
    if req.kind == "bookmark":
        if not 0 <= req.index < len(game["messages"]):
            raise HTTPException(404, "Сообщение не найдено")
        msg = game["messages"][req.index]
        if msg.pop("bookmark", False) is False:
            msg["bookmark"] = True
    else:
        if not req.text.strip() or (req.kind == "fact" and not req.title.strip()):
            raise HTTPException(400, "Введите текст и для факта укажите название")
        rows = _entries(game)
        if len(rows) >= 300:
            raise HTTPException(409, "Дневник заполнен. Удалите ненужные записи")
        game["journal"] = [{"id":uuid4().hex[:12], "kind":req.kind, "text":req.text.strip(),
                            "title":req.title.strip(), "ts":datetime.now(timezone.utc).isoformat(),
                            "source":game["id"], "turn":_turn(game),
                            "due":(_turn(game)+req.due if req.due else 0)}] + rows
    storage.save(game)
    return _view(game)


@router.patch("/api/games/{game_id}/journal/{entry_id}")
@router.delete("/api/games/{game_id}/journal/{entry_id}")
async def change_entry(game_id: str, entry_id: str, request: Request):
    game = _game(game_id)
    require_editor(game, request)
    entries = _entries(game)
    entry = next((e for e in entries if e["id"] == entry_id), None)
    if not entry:
        raise HTTPException(404, "Запись не найдена")
    if request.method == "DELETE":
        entries.remove(entry)
    else:
        entry["done"] = not entry.get("done")
    game["journal"] = entries
    storage.save(game)
    return _view(game)
