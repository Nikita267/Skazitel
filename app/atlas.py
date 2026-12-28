"""Схема открытых земель. Кампании передаём географию, а не позицию отряда."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import storage, world
from .access import require_editor
from .config import config
from .gm import WordIndex

router = APIRouter()
_PLACES = 120
_ROUTES = 240


class AtlasReq(BaseModel):
    action: str
    name: str = ""
    goal: str = ""
    start: str = ""
    end: str = ""
    minutes: int = 0
    file: str = ""


def _text(value, limit=60):
    return value.strip()[:limit].rstrip(".,;") if isinstance(value, str) else ""


def _rows(data, key):
    rows = data.get(key)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _place(chart, name, create=False):
    name = _text(name)
    if not name:
        return None
    existing = next((p for p in chart["places"] if p["name"].casefold() == name.casefold()), None)
    if not existing and create and len(chart["places"]) < _PLACES:
        existing = {"name": name}
        chart["places"].append(existing)
    return existing


def _connect(chart, start, end, minutes, replace=False):
    a, b = _place(chart, start), _place(chart, end)
    if not a or not b or a == b or type(minutes) is not int or not 1 <= minutes <= 43200:
        return None
    for route in chart["routes"]:
        if {route["start"], route["end"]} == {a["name"], b["name"]}:
            if replace:
                route["minutes"] = minutes
            return route
    if len(chart["routes"]) < _ROUTES:
        route = {"start": a["name"], "end": b["name"], "minutes": minutes}
        chart["routes"].append(route)
        return route
    return None


def _merge(chart, source, personal=False):
    if not isinstance(source, dict):
        return
    for raw in _rows(source, "places")[:_PLACES]:
        p = _place(chart, raw.get("name"), True)
        if p and personal and _text(raw.get("goal"), 180):
            p["goal"] = raw["goal"].strip()[:180]
    for raw in _rows(source, "routes")[:_ROUTES]:
        _connect(chart, raw.get("start"), raw.get("end"), raw.get("minutes"))


def _read(game, shared=False):
    data = game.get("atlas")
    data = data if isinstance(data, dict) else {}
    chart = {"places": [], "routes": []}
    _merge(chart, data, personal=True)
    for row in _rows(game, "codex"):
        if row.get("kind") == "location":
            _place(chart, row.get("title"), True)
    if shared and game.get("campaign_id"):
        campaign = storage.load_campaign(game["campaign_id"])
        if campaign:
            _merge(chart, campaign.get("atlas"))
    chart["current"] = (_place(chart, data.get("current")) or {}).get("name", "")
    chart["background"] = _text(data.get("background"), 80)
    return chart


def contribute(campaign, game):
    """Соединить открытия с уже известными дорогами. Повторный вклад не плодит дубли."""
    chart = {"places": [], "routes": []}
    _merge(chart, campaign.get("atlas"))
    _merge(chart, _read(game))
    if chart["places"]:
        campaign["atlas"] = chart


def seed(campaign, game):
    chart = _read(game)
    _merge(chart, campaign.get("atlas"))
    if chart["places"]:
        game["atlas"] = chart


def settle(game, state, narrative: str) -> None:
    chart = _read(game)
    locations = state.get("locations")
    if isinstance(locations, list):
        for name in locations[:8]:
            _place(chart, name, True)
    # Упоминание места не означает перемещение. Связываем два явных прибытия.
    destination = _place(chart, state.get("current_location"), True)
    if destination:
        old = chart["current"]
        chart["current"] = destination["name"]
        elapsed = state.get("elapsed_minutes")
        if old and old != chart["current"] and type(elapsed) is int and elapsed > 0:
            _connect(chart, old, chart["current"], min(43200, elapsed))
    if chart["places"]:
        game["atlas"] = chart


def _annotate(game, chart):
    # Привязка персонажей и активных целей строится при чтении, не дублируется в сейве.
    quests = []
    for q in _rows(game, "quests"):
        if q.get("status", "active") == "active" and _text(q.get("title")):
            quests.append((q["title"][:120], WordIndex(f"{q['title']} {q.get('note', '')}")))
    roster = {}
    partner = _text((game.get("companion") or {}).get("name"))
    if partner and chart["current"]:
        roster[chart["current"].casefold()] = [partner]
    if isinstance(game.get("realm"), dict):
        for p in _rows(game["realm"], "people")[:120]:
            name = _text(p.get("name"))
            location = _text(p.get("location"))
            if location and name and name.casefold() != partner.casefold():
                roster.setdefault(location.casefold(), []).append(name)
    for p in chart["places"]:
        p["people"] = roster.get(p["name"].casefold(), [])
        p["quests"] = [title for title, index in quests if index.has(p["name"])]
    # Один и тот же коэффициент для всех отрезков при отправлении сейчас.
    percent = world.travel_minutes(game, 100)
    for route in chart["routes"]:
        route["duration"] = (route["minutes"] * percent + 99) // 100


def context(game, recent: str) -> str:
    chart = _read(game)
    if not chart["places"]:
        return ""
    _annotate(game, chart)
    current = chart["current"]
    index = WordIndex(recent)
    rows = []
    for p in sorted(chart["places"], key=lambda item: item["name"] != current):
        name = p["name"]
        if name != current and not index.has(name) and not p.get("goal"):
            continue
        row = ("Отряд сейчас — " if name == current else "Место — ") + name
        if p["people"]:
            row += ". Здесь " + ", ".join(p["people"][:4])
        goals = ([p["goal"]] if p.get("goal") else []) + p["quests"][:2]
        if goals:
            row += ". Цели — " + ", ".join(goals)
        rows.append(row)
        if name == current:
            paths = [f"{r['end'] if r['start'] == name else r['start']} ({r['duration']} мин.)"
                     for r in chart["routes"] if name in (r["start"], r["end"])]
            if paths:
                rows.append("Отсюда можно пройти в " + ", ".join(paths[:5]))
        if len(rows) >= 5:
            break
    return ("КАРТА ОТРЯДА\n" + "\n".join(rows))[:850] if rows else ""


def _gallery(game):
    from .games import _IMAGE_NAME_RE

    if not storage._safe_id(game.get("id", "")):
        return []
    folder = config.saves_dir / game["id"] / "images"
    files = []
    for image in reversed(_rows(game, "images")):
        name = image.get("file")
        if (image.get("origin") == "local" and isinstance(name, str) and _IMAGE_NAME_RE.fullmatch(name)
                and (folder / name).is_file()):
            files.append(name)
    return files


def _view(game, chart, editable=True):
    _annotate(game, chart)
    images = _gallery(game)
    w = world._read(game)
    return {**chart, "editable": editable, "images": images if editable else [],
            "background": chart["background"] if chart["background"] in images else "",
            "weather": w["weather"], "stamp": world._stamp(w["minutes"])}


def _load(game_id):
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "Партия не найдена")
    return game


@router.get("/api/games/{game_id}/atlas")
async def get_atlas(game_id: str, request: Request):
    game = _load(game_id)
    editable = True
    try:
        require_editor(game, request)
    except HTTPException as error:
        if error.status_code != 403:
            raise
        editable = False
    return _view(game, _read(game, shared=True), editable)


@router.post("/api/games/{game_id}/atlas")
async def change_atlas(game_id: str, req: AtlasReq, request: Request):
    game = _load(game_id)
    require_editor(game, request)
    chart = _read(game, shared=True)
    if req.action == "place":
        if not _place(chart, req.name, True):
            raise HTTPException(400, "Введите название. На карте может быть до 120 мест")
    elif req.action in ("position", "goal"):
        place = _place(chart, req.name)
        if not place:
            raise HTTPException(400, "Выберите место на карте")
        if req.action == "position":
            chart["current"] = place["name"]
        else:
            place["goal"] = req.goal.strip()[:180]
    elif req.action == "route":
        if not _connect(chart, req.start, req.end, req.minutes, replace=True):
            raise HTTPException(400, "Выберите два разных места и путь от 1 минуты до 30 суток. Предел — 240 дорог")
    elif req.action == "travel":
        route = next((r for r in chart["routes"] if {r["start"], r["end"]} == {req.start, req.end}), None)
        if not route or req.start != chart["current"] or world.travel_minutes(game, route["minutes"]) != req.minutes:
            raise HTTPException(409, "Путь, время или позиция отряда изменились. Откройте карту снова")
        world.advance(game, req.minutes)
        chart["current"] = req.end
    elif req.action == "background":
        if req.file and req.file not in _gallery(game):
            raise HTTPException(400, "Выберите существующую картинку местного художника из галереи")
        chart["background"] = req.file
    else:
        raise HTTPException(400, "Неизвестное действие карты")
    game["atlas"] = chart
    storage.save(game)
    return _view(game, chart)
