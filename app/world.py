"""Часы и события мира. Время идёт на завершённых ходах, при ожидании и в пути."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import storage
from .access import require_editor
from .gm import WordIndex

router = APIRouter()
_DAY = 1440
_SEASONS = ("весна", "лето", "осень", "зима")
_WEATHER = {"ясно": 100, "туман": 125, "дождь": 125, "гроза": 150, "снег": 150}
_FORECAST = ("ясно", "туман", "дождь", "ясно", "гроза", "ясно", "дождь")


class WorldReq(BaseModel):
    action: str
    minutes: int = 0
    pace: int = 15
    weather: str = ""
    name: str = ""
    reputation: int = 0
    title: str = ""
    effect: str = ""
    faction: str = ""
    delta: int = 0
    event_id: str = ""


def _text(value, limit=60):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _int(value, low, high, default=0):
    return min(high, max(low, value)) if type(value) is int else default


def _season(minutes):
    return _SEASONS[minutes // (30 * _DAY) % 4]


def _stamp(minutes):
    return f"День {minutes // _DAY + 1} · {minutes // 60 % 24:02d}:{minutes % 60:02d}"


def _phase(minutes):
    hour = minutes // 60 % 24
    if 5 <= hour < 11:
        return "утро"
    if 11 <= hour < 18:
        return "день"
    return "вечер" if 18 <= hour < 22 else "ночь"


def _rows(data, key):
    rows = data.get(key)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _faction(w, name, create=False):
    for group in w["factions"]:
        if group["name"].casefold() == name.casefold():
            return group
    if create and name and len(w["factions"]) < 40:
        group = {"name": name, "reputation": 0}
        w["factions"].append(group)
        return group
    return None


def _read(game):
    data = game.get("world")
    if not isinstance(data, dict):
        data = {}
    weather = _text(data.get("weather"))
    w = {"minutes": _int(data.get("minutes"), 0, 10**12, 480),
         "pace": _int(data.get("pace"), 0, _DAY, 15),
         "weather": weather if weather in _WEATHER else "ясно",
         "factions": [], "events": [], "log": []}
    for group in _rows(data, "factions")[:40]:
        row = _faction(w, _text(group.get("name")), True)
        if row:
            row["reputation"] = _int(group.get("reputation"), -100, 100)
    if isinstance(game.get("realm"), dict):
        for person in _rows(game["realm"], "people")[:120]:
            _faction(w, _text(person.get("faction")), True)
    for row in _rows(data, "events")[:30]:
        if _text(row.get("title")) and _text(row.get("id")):
            w["events"].append({"id": _text(row["id"]), "title": _text(row["title"], 100),
                                "due": _int(row.get("due"), 0, 10**12),
                                "effect": _text(row.get("effect"), 200), "faction": _text(row.get("faction")),
                                "delta": _int(row.get("delta"), -100, 100)})
    for row in _rows(data, "log")[-30:]:
        w["log"].append({"minutes": _int(row.get("minutes"), 0, 10**12),
                         "text": _text(row.get("text"), 400)})
    return w


def _record(w, minutes, text):
    w["log"] = w["log"][-29:] + [{"minutes": minutes, "text": text[:400]}]


def _advance(w, minutes):
    start = w["minutes"]
    end = min(start + _int(minutes, 0, 120 * _DAY), 10**12)
    # Скачок на несколько суток не пропускает события и не меняет порядок последствий.
    due = [row for row in w["events"] if row["due"] <= end]
    w["events"] = [row for row in w["events"] if row["due"] > end]
    for midnight in range((start // _DAY + 1) * _DAY, end + 1, _DAY):
        due.append({"due": midnight})
    for row in sorted(due, key=lambda e: e["due"]):
        when = row["due"]
        if "title" not in row:
            weather = _FORECAST[(when // _DAY) % len(_FORECAST)]
            if _season(when) == "зима" and weather in ("дождь", "гроза"):
                weather = "снег"
            w["weather"] = weather
            _record(w, when, f"Новые сутки. Сейчас {weather}, время пути {_WEATHER[weather]}% от обычного.")
            continue
        text = f"{row['title']}. {row['effect']}"
        group = _faction(w, row["faction"])
        if group and row["delta"]:
            old = group["reputation"]
            group["reputation"] = _int(old + row["delta"], -100, 100)
            text += f" {group['name']} {group['reputation'] - old:+d}."
        _record(w, when, text)
    w["minutes"] = end


def advance(game, minutes):
    """Путешествие и ожидание используют те же сроки, что и обычный ход."""
    w = _read(game)
    _advance(w, minutes)
    game["world"] = w


def travel_minutes(game, base):
    """Путь оцениваем по погоде и свету в момент отправления."""
    w = _read(game)
    extra = 25 if _phase(w["minutes"]) == "ночь" else 0
    return (_int(base, 1, 30 * _DAY, 1) * (_WEATHER[w["weather"]] + extra) + 99) // 100


def settle(game, state, narrative: str) -> None:
    w = _read(game)
    elapsed = state.get("elapsed_minutes")
    _advance(w, elapsed if type(elapsed) is int and elapsed >= 0 else w["pace"])
    weather = _text(state.get("weather")).lower()
    if weather in _WEATHER and weather != w["weather"]:
        w["weather"] = weather
        _record(w, w["minutes"], f"Погода меняется. Сейчас {weather}.")
    seen = set()
    for change in _rows(state, "faction_updates")[:12]:
        name = _text(change.get("name"))
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        group = _faction(w, name, True)
        if not group:
            continue
        old = group["reputation"]
        group["reputation"] = _int(old + _int(change.get("delta"), -20, 20), -100, 100)
        if group["reputation"] != old:
            _record(w, w["minutes"], f"{group['name']}. Репутация {old:+d} → {group['reputation']:+d}.")
    game["world"] = w


def _options(w):
    night = _phase(w["minutes"]) == "ночь"
    if w["weather"] in ("гроза", "дождь", "снег"):
        options = ["Ищу укрытие от непогоды."]
    elif night or w["weather"] == "туман":
        options = ["Пробираюсь незаметно, пока меня плохо видно."]
    else:
        options = ["Осматриваю окрестности издалека."]
    if night:
        options.append("Остаюсь на страже до рассвета.")
    if w["events"]:
        options.append(f"Пытаюсь успеть до события «{w['events'][0]['title']}».")
    for group in w["factions"]:
        name = group["name"]
        if group["reputation"] >= 30:
            options.append(f"Прошу у фракции «{name}» сопровождение.")
        elif group["reputation"] <= -30:
            options.append(f"Ищу посредника для примирения с фракцией «{name}».")
    return options


def context(game, recent: str) -> str:
    w = _read(game)
    now = w["minutes"]
    rows = [f"МИР. {_stamp(now)}, {_phase(now)}, {_season(now)}, {w['weather']}. "
            f"Учитывай видимость, погоду и сроки. Обычно ход занимает {w['pace']} мин."]
    for row in w["events"][:3]:
        rows.append(f"Срок через {row['due'] - now} мин. — {row['title']}.")
    for row in w["log"][-2:]:
        rows.append(f"Уже случилось ({_stamp(row['minutes'])}) — {row['text'][:200]}")
    if w["factions"]:
        index = WordIndex(recent)
        w["factions"].sort(key=lambda row: (index.has(row["name"]), abs(row["reputation"])), reverse=True)
        rows.append("Репутация (от +30 дают сопровождение, при −30 и ниже нужно примирение): " +
                    ", ".join(f"{r['name']} {r['reputation']:+d}" for r in w["factions"][:4]))
    rows.append("Возможные действия игрока (не решай за него): " + " ".join(_options(w)[:3]))
    return "\n".join(rows)[:1200]


def _view(w, editable=True):
    now = w["minutes"]
    return {**w, "editable": editable, "stamp": _stamp(now), "season": _season(now),
            "phase": _phase(now), "weather_types": list(_WEATHER), "options": _options(w),
            "events": [dict(row, stamp=_stamp(row["due"])) for row in w["events"]],
            "log": [dict(row, stamp=_stamp(row["minutes"])) for row in w["log"]]}


def _load(game_id):
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "Партия не найдена")
    return game


@router.get("/api/games/{game_id}/world")
async def get_world(game_id: str, request: Request):
    game = _load(game_id)
    editable = True
    try:
        require_editor(game, request)
    except HTTPException as error:
        if error.status_code != 403:
            raise
        editable = False
    return _view(_read(game), editable)


@router.post("/api/games/{game_id}/world")
async def change_world(game_id: str, req: WorldReq, request: Request):
    game = _load(game_id)
    require_editor(game, request)
    w = _read(game)
    if req.action == "settings":
        if req.weather not in _WEATHER or not 0 <= req.pace <= _DAY:
            raise HTTPException(400, "Выберите погоду и длительность хода от 0 до 1440 минут")
        w.update(weather=req.weather, pace=req.pace)
    elif req.action == "wait":
        if not 1 <= req.minutes <= 120 * _DAY:
            raise HTTPException(400, "Ожидание длится от минуты до 120 суток")
        _advance(w, req.minutes)
    elif req.action == "faction":
        group = _faction(w, _text(req.name), True)
        if not group:
            raise HTTPException(400, "Введите название фракции. В партии может быть до 40 фракций")
        group["reputation"] = _int(req.reputation, -100, 100)
    elif req.action == "schedule":
        if not _text(req.title) or not _text(req.effect) or not 1 <= req.minutes <= 120 * _DAY:
            raise HTTPException(400, "Укажите событие, последствие и срок от минуты до 120 суток")
        if len(w["events"]) >= 30:
            raise HTTPException(400, "Уже назначено 30 событий")
        group = _faction(w, _text(req.faction))
        if (req.delta or req.faction) and not group:
            raise HTTPException(400, "Сначала выберите фракцию")
        w["events"].append({"title": _text(req.title, 100), "due": w["minutes"] + req.minutes,
                            "effect": _text(req.effect, 200), "id": uuid.uuid4().hex[:12],
                            "faction": group["name"] if group else "", "delta": _int(req.delta, -100, 100)})
        w["events"].sort(key=lambda row: row["due"])
    elif req.action == "cancel":
        event = next((row for row in w["events"] if row["id"] == req.event_id), None)
        if not event:
            raise HTTPException(409, "Событие уже наступило или отменено")
        w["events"].remove(event)
    else:
        raise HTTPException(400, "Неизвестное действие мира")
    game["world"] = w
    storage.save(game)
    return _view(w)
