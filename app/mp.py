"""Сетевой мультиплеер: раунды с друзьями, приглашения, SSE-шина вещания.

Рассказ раунда собирает действия игроков в pending; когда все активные
ходили — решается сам (ведущий может форсировать). Пайплайн рассказа
берётся из app/turn (те же применение состояния и fresh-merge)."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import adventure, realm, pace, storage
from .config import config
from .gm import (ai_player_action, companion_action, decide_check,
                 extract_state, generate_character, generate_choices)
from .llm import LLMError, llm
from .turn import (LENGTH_TOKENS, _apply_codex, _apply_npc_lore, _apply_state_changes,
                   _bg, _ch_id, _check_achievements, _check_roll, _ctx_usage,
                   _history, _load_for_merge, _maybe_new_chapter, _merge_messages,
                   _merge_quests, _norm_hero_sheet,
                   _npc_portrait, _now, _public_state, _set_provider, _sse,
                   _state_snapshot, maybe_summarize)

router = APIRouter()


# ---------- сетевой мультиплеер: раунды, приглашения, вещание ----------
# Механика StoryForge: хост поднимает партию у себя, друзья заходят по ссылке-
# приглашению, свободные роли может дополнять спутник (нейро-игрок). Ход —
# раундами: каждый игрок присылает действие, когда все готовы (или хост жмёт
# «начать») — мастер рассказывает одну сцену на всех.
#
# Приглашение даёт место, после входа роль определяется личным ключом игрока.
# Сервер локальный, играть стоит в доверенной сети или личном туннеле.

MP_MAX_PLAYERS = 5          # ведущий + 4 гостя
MP_MAX_SPECTATORS = 10      # наблюдатели без героя: мест у стола не занимают, только смотрят
_MP_SUBS: dict[str, dict] = {}    # game_id -> {asyncio.Queue: player_id} (SSE-подписки)
_MP_LOCKS: dict[str, asyncio.Lock] = {}
_MP_RUNNING: set[str] = set()     # game_id, на которых прямо сейчас идёт рассказ


def _mp_publish(game_id: str, event: str, data: Any) -> None:
    """Разослать событие всем подписчикам партии (хост и гости)."""
    for q in list(_MP_SUBS.get(game_id, {})):
        q.put_nowait((event, data))


def _mp_player(mp: dict[str, Any], secret: str) -> dict[str, Any] | None:
    """Участник по личному секрету (из приглашения выдают один раз)."""
    if not secret:
        return None
    return next((p for p in mp.get("players", []) if p.get("secret") == secret), None)


def _mp_seated(mp: dict[str, Any]) -> int:
    """Занявшие игровое место: игроки и ИИ, без наблюдателей."""
    return sum(1 for p in mp.get("players", []) if not p.get("spectator"))


def _mp_active_players(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Участники-люди, чьи действия ждём в раунде: все, у кого есть герой.

    ИИ-игроки (ai: true) не ждутся — их действия мастер-цикл генерирует сам
    в момент решения раунда. Наблюдатели (spectator) не ходят вовсе.
    """
    out = []
    for p in (game.get("mp") or {}).get("players", []):
        if p.get("ai") or p.get("spectator"):
            continue
        if p.get("is_host"):
            if game.get("character"):
                out.append(p)
        elif p.get("hero"):
            out.append(p)
    return out


def _mp_waiting_names(game: dict[str, Any]) -> list[str]:
    pending_ids = {a["player_id"] for a in (game.get("mp") or {}).get("pending", [])}
    names = []
    for p in _mp_active_players(game):
        if p["player_id"] not in pending_ids:
            names.append(p.get("name") or "игрок")
    return names


def _mp_roster_public(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Состав партии для интерфейса: без секретов, с готовностью и присутствием."""
    mp = game.get("mp") or {}
    pending_ids = {a["player_id"] for a in mp.get("pending", [])}
    connected = set(_MP_SUBS.get(game.get("id", ""), {}).values())
    out = []
    for p in mp.get("players", []):
        hero = p.get("hero") or (game.get("character") if p.get("is_host") else None) or {}
        out.append({
            "player_id": p["player_id"],
            "name": p.get("name", ""),
            "is_host": bool(p.get("is_host")),
            "ai": bool(p.get("ai")),
            "spectator": bool(p.get("spectator")),
            "hero": hero.get("name", ""),
            # ИИ готов всегда: его действие мастер-цикл генерит сам при решении раунда
            "ready": bool(p.get("ai")) or p["player_id"] in pending_ids,
            "connected": p["player_id"] in connected,
        })
    return out


def _mp_hello(game: dict[str, Any]) -> dict[str, Any]:
    """Первое событие потока: по нему клиент понимает, ждать ли нашего хода."""
    return {"round": (game.get("mp") or {}).get("round", 0), "roster": _mp_roster_public(game),
            "narrating": game.get("id", "") in _MP_RUNNING}


def _mp_creds(player: dict[str, Any]) -> dict[str, Any]:
    """Выдача новичку: личный секрет показывается один раз, хранится у клиента."""
    return {"player_id": player["player_id"], "secret": player["secret"], "name": player.get("name", ""),
            "spectator": bool(player.get("spectator")), "is_host": bool(player.get("is_host"))}


def _lan_ip() -> str:
    """IPv4 этого компьютера в локальной сети (для ссылки-приглашения)."""
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _mp_invite_urls(token: str) -> list[str]:
    return [f"http://{_lan_ip()}:{config.port}/join/{token}",
            f"http://127.0.0.1:{config.port}/join/{token}"]


class MpJoinReq(BaseModel):
    name: str = ""
    spectator: bool = False   # войти наблюдателем: без героя и без действий, только смотреть


class MpActionReq(BaseModel):
    secret: str
    action: str


class MpCharacterReq(BaseModel):
    secret: str
    character: dict[str, Any] | None = None
    answers: str = ""


class MpSecretReq(BaseModel):
    secret: str


@router.post("/api/games/{game_id}/mp/enable")
async def mp_enable(game_id: str) -> dict[str, Any]:
    """Включить мультиплеер в партии. Вызвавший становится ведущим (хостом)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(409, "мультиплеер уже включён — ссылка у ведущего")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "мультиплеер пока не совмещается с режимом «вы ведёте»")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте героя — ведущий тоже играет")
    host = {"player_id": uuid.uuid4().hex[:8], "secret": uuid.uuid4().hex[:16],
            "name": game["character"].get("name", "Ведущий"), "is_host": True,
            "hero": None, "joined_at": _now()}
    token = uuid.uuid4().hex[:12]
    game["mp"] = {"invite_token": token, "players": [host], "round": 0, "pending": []}
    storage.save(game)
    return {"invite_token": token, "player": _mp_creds(host), "urls": _mp_invite_urls(token)}


@router.get("/api/mp/join/{invite_token}")
async def mp_join_info(invite_token: str) -> dict[str, Any]:
    """Карточка партии по ссылке-приглашению (до собственно входа)."""
    game = await asyncio.to_thread(storage.load_by_invite, invite_token)
    if not game:
        raise HTTPException(404, "приглашение недействительно")
    mp = game["mp"]
    seated = _mp_seated(mp)
    return {"game_id": game["id"], "title": game["title"],
            "setting": game["setting"].get("name", ""), "mode": game.get("mode", "classic"),
            "players": seated, "max_players": MP_MAX_PLAYERS,
            "spectators": len(mp.get("players", [])) - seated}


@router.post("/api/mp/join/{invite_token}")
async def mp_join(invite_token: str, req: MpJoinReq) -> dict[str, Any]:
    """Занять место в партии по приглашению (или войти наблюдателем). Возвращает личные креды."""
    game = await asyncio.to_thread(storage.load_by_invite, invite_token)
    # За время поиска успевают вступить другие игроки, пройти обмен или раунд.
    game = storage.load(game["id"]) if game else None
    if not game or (game.get("mp") or {}).get("invite_token") != invite_token:
        raise HTTPException(404, "приглашение недействительно")
    if game["id"] in _MP_RUNNING:
        raise HTTPException(409, "раунд рассказывается — войдите через несколько секунд")
    mp = game["mp"]
    watching = req.spectator
    seated, total = _mp_seated(mp), len(mp.get("players", []))
    if watching:
        if total - seated >= MP_MAX_SPECTATORS:
            raise HTTPException(409, "в партии нет свободных мест")
        default = f"Наблюдатель {total - seated + 1}"
    else:
        if seated >= MP_MAX_PLAYERS:
            raise HTTPException(409, "в партии нет свободных мест")
        default = f"Игрок {seated + 1}"
    name = req.name.strip()[:30] or default
    player = {"player_id": uuid.uuid4().hex[:16], "secret": uuid.uuid4().hex[:16],
              "name": name, "is_host": False, "hero": None, "joined_at": _now()}
    if watching:
        player["spectator"] = True
    mp["players"].append(player)
    storage.save(game)
    _mp_publish(game["id"], "roster", {"roster": _mp_roster_public(game)})
    return {"game_id": game["id"], "player": _mp_creds(player)}


@router.post("/api/games/{game_id}/mp/character")
async def mp_character(game_id: str, req: MpCharacterReq) -> dict[str, Any]:
    """Герой гостя: тот же генератор, что у ведущего, но лист живёт в его сиде."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "раунд рассказывается — герой сохранится, когда рассказ закончится; попробуйте через несколько секунд")
    player = _mp_player(mp, req.secret)
    if not player:
        raise HTTPException(403, "нет такого участника — проверьте приглашение")
    if player.get("spectator"):
        raise HTTPException(400, "наблюдатель играет без героя — чтобы ходить, войдите по приглашению ещё раз игроком")
    if player.get("is_host"):
        raise HTTPException(403, "у ведущего уже есть герой партии")
    if player.get("hero"):
        raise HTTPException(409, "герой уже создан, откройте лист в отряде")
    if req.character:
        try:
            char = _norm_hero_sheet(req.character)
        except (TypeError, ValueError, AttributeError, OverflowError):
            raise HTTPException(400, "некорректный лист героя: характеристики должны быть числами")
        # Начальный лист не может подменять накопленный опыт и бонусы снаряжения.
        char = {k: char[k] for k in ("stats", "hp", "max_hp", "gold")}
        for key in ("name", "race", "class", "appearance", "personality", "anchor"):
            char[key] = str(req.character.get(key) or "").strip()[:60 if key == "name" else 400]
        char["name"] = char["name"] or "Безымянный"
        for key, limit in (("inventory", 12), ("abilities", 8)):
            raw = req.character.get(key) or []
            if not isinstance(raw, list):
                raise HTTPException(400, "предметы и способности должны быть списками")
            char[key] = list(dict.fromkeys(x.strip()[:60] for x in raw[:limit] if isinstance(x, str) and x.strip()))
    else:
        char = await generate_character(req.answers, game["setting"])
        # генерация шла долго: перечитываем сейв и меняем ТОЛЬКО героя гостя
        game = storage.load(game_id)
        player = _mp_player((game or {}).get("mp") or {}, req.secret)
        if not player or player.get("is_host") or player.get("spectator"):
            raise HTTPException(403, "игрок уже покинул партию")
        if player.get("hero") or game_id in _MP_RUNNING:
            raise HTTPException(409, "состав изменился или начался раунд, откройте партию заново")
    player["hero"] = char
    storage.save(game)
    _mp_publish(game["id"], "roster", {"roster": _mp_roster_public(game)})
    return char


@router.get("/api/games/{game_id}/mp/state")
async def mp_state(game_id: str, request: Request, secret: str = "") -> dict[str, Any]:
    """Состояние раунда для опроса (запасной путь, если SSE недоступен)."""
    secret = request.headers.get("x-mp-secret") or secret   # заголовок не оседает в логах, в отличие от query
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    return {"roster": _mp_roster_public(game), "round": mp.get("round", 0),
            "narrating": game_id in _MP_RUNNING, "waiting_for": _mp_waiting_names(game),
            # ссылка строится на стороне сервера: у хоста в браузере может быть 127.0.0.1
            "urls": _mp_invite_urls(mp.get("invite_token", "")) if player.get("is_host") else []}


@router.post("/api/games/{game_id}/mp/action")
async def mp_action(game_id: str, req: MpActionReq) -> dict[str, Any]:
    """Действие игрока в текущем раунде. Повторная отправка заменяет прежнее.
    Когда все активные игроки прислали действия — раунд решается сразу."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    action = req.action.strip()
    if not action:
        raise HTTPException(400, "пустое действие")
    if player.get("spectator"):
        raise HTTPException(400, "наблюдатели не ходят — только смотрят рассказ")
    if not player.get("hero") and not player.get("is_host"):
        raise HTTPException(400, "сначала создайте героя")
    mp["pending"] = [a for a in mp.get("pending", []) if a["player_id"] != player["player_id"]]
    mp["pending"].append({"player_id": player["player_id"], "action": action[:1000],
                          "ts": _now()})
    storage.save(game)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(game)})
    waiting = _mp_waiting_names(game)
    if not waiting:
        res = await _mp_resolve_round(game_id)
        return {"ok": bool(res.get("ok")), "resolved": True,
                "detail": res.get("detail", ""), "waiting_for": []}
    return {"ok": True, "resolved": False, "waiting_for": waiting}


@router.post("/api/games/{game_id}/mp/start")
async def mp_start(game_id: str, req: MpSecretReq) -> dict[str, Any]:
    """Ведущий решает раунд, не дожидаясь всех (кто не успел — пропускает ход)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player or not player.get("is_host"):
        raise HTTPException(403, "начать раунд может только ведущий")
    res = await _mp_resolve_round(game_id)
    return {"ok": bool(res.get("ok")), "resolved": True, "detail": res.get("detail", "")}


@router.post("/api/games/{game_id}/mp/leave")
async def mp_leave(game_id: str, req: MpSecretReq) -> dict[str, Any]:
    """Гость покидает партию; его сид и герой исчезают, история остаётся."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    if player.get("is_host"):
        raise HTTPException(400, "ведущий не уходит — мультиплеер можно только выключить с сервером")
    mp["players"] = [p for p in mp["players"] if p["player_id"] != player["player_id"]]
    mp["pending"] = [a for a in mp.get("pending", []) if a["player_id"] != player["player_id"]]
    from .team import prune_offers
    prune_offers(game)
    if mp.get("poll") and not mp["poll"]["closed"]:
        mp["poll"]["votes"].pop(player["player_id"], None)
    storage.save(game)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(game)})
    return {"ok": True}


class MpAiReq(BaseModel):
    secret: str
    hint: str = ""


@router.post("/api/games/{game_id}/mp/ai")
async def mp_add_ai(game_id: str, req: MpAiReq) -> dict[str, Any]:
    """ИИ-игрок в свободном слоте: герой генерируется сразу, ходит сам в раундах.

    Только ведущий. hint — вольное описание героя для генератора.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player or not player.get("is_host"):
        raise HTTPException(403, "добавлять ИИ-игроков может только ведущий")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    if _mp_seated(mp) >= MP_MAX_PLAYERS:
        raise HTTPException(409, "в партии нет свободных мест")
    try:
        hero = await generate_character(req.hint.strip()[:500], game["setting"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"генератор героя не ответил: {exc}")
    # генерация шла долго: перечитываем сейв и добавляем игрока в свежий состав
    fresh = storage.load(game_id)
    mp = (fresh or {}).get("mp") or {}
    if not (_mp_player(mp, req.secret) or {}).get("is_host"):
        raise HTTPException(403, "нет доступа к партии")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    if _mp_seated(mp) >= MP_MAX_PLAYERS:
        raise HTTPException(409, "в партии нет свободных мест")
    ai = {"player_id": uuid.uuid4().hex[:8], "secret": "",
          "name": hero.get("name", "ИИ-игрок"), "is_host": False, "ai": True,
          "hero": hero, "joined_at": _now()}
    mp.setdefault("players", []).append(ai)
    fresh["mp"] = mp
    storage.save(fresh)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(fresh)})
    return {"player_id": ai["player_id"], "name": ai["name"], "ai": True,
            "hero": hero.get("name", "")}


class MpRemoveAiReq(BaseModel):
    secret: str
    player_id: str


@router.post("/api/games/{game_id}/mp/remove-ai")
async def mp_remove_ai(game_id: str, req: MpRemoveAiReq) -> dict[str, Any]:
    """Убрать ИИ-игрока из состава (только ведущий; людей удалять нельзя)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player or not player.get("is_host"):
        raise HTTPException(403, "убирать ИИ-игроков может только ведущий")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    target = next((p for p in mp.get("players", []) if p["player_id"] == req.player_id), None)
    if not target or not target.get("ai"):
        raise HTTPException(400, "это не ИИ-игрок")
    mp["players"] = [p for p in mp["players"] if p["player_id"] != req.player_id]
    mp["pending"] = [a for a in mp.get("pending", []) if a["player_id"] != req.player_id]
    storage.save(game)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(game)})
    return {"ok": True}


@router.get("/api/games/{game_id}/mp/events")
async def mp_events(game_id: str, request: Request, secret: str = "") -> StreamingResponse:
    """Живой поток партии для всех участников: раунды, рассказ мастера, состав."""
    secret = request.headers.get("x-mp-secret") or secret   # секрет в заголовке — не в access-логах
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    q: asyncio.Queue = asyncio.Queue()
    _MP_SUBS.setdefault(game_id, {})[q] = player["player_id"]

    async def stream() -> AsyncIterator[str]:
        try:
            cur = storage.load(game_id)
            yield _sse("hello", _mp_hello(cur or game))
            while True:
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield _sse(event, data)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"  # держим соединение живым
        finally:
            _MP_SUBS.get(game_id, {}).pop(q, None)
            cur = storage.load(game_id)
            if cur:
                _mp_publish(game_id, "roster", {"roster": _mp_roster_public(cur)})

    return StreamingResponse(stream(), media_type="text/event-stream")


async def _mp_resolve_round(game_id: str) -> dict[str, Any]:
    """Решить раунд: действия всех игроков -> одна сцена мастера -> вещание."""
    from . import team

    lock = _MP_LOCKS.setdefault(game_id, asyncio.Lock())
    async with lock:
        if game_id in _MP_RUNNING:
            return {"ok": False, "detail": "рассказ уже идёт"}
        game = storage.load(game_id)
        mp = (game or {}).get("mp") or {}
        if not game or not mp.get("pending"):
            return {"ok": False, "detail": "нет собранных действий"}
        _MP_RUNNING.add(game_id)
        clock = pace.Clock(game, "mp")

        def publish(event: str, data: dict) -> None:
            clock.event(event, data)
            _mp_publish(game_id, event, data)

        try:
            mode = game.get("mode", "classic")
            base_len = len(game["messages"])  # для влива правок, сделанных во время рассказа
            publish("phase", {"phase": "memory"})
            memory = await maybe_summarize(game)

            # действия в порядке сидов (кто раньше занял место — тем раньше ход)
            by_id = {p["player_id"]: p for p in mp.get("players", [])}
            order = [pid for pid in by_id if pid in {a["player_id"] for a in mp["pending"]}]
            separate = bool(mp.get("separate_checks"))
            actions = []
            for pid in order:
                act = next(a for a in mp["pending"] if a["player_id"] == pid)
                p = by_id[pid]
                hero = game.get("character") if p.get("is_host") else p.get("hero")
                if not hero or p.get("spectator") or p.get("ai"):
                    continue
                who = hero.get("name") or p.get("name") or "Игрок"
                game["messages"].append({"role": "user", "content": act["action"],
                                         "ts": _now(), "who": who})
                actions.append((hero, who, f"{who} — {act['action']}"))

            # ИИ-игроки решают, что делают их герои (люди уже походили);
            # сбой модели — пустое действие, герой просто пережидает этот раунд
            ai_players = [p for p in mp.get("players", []) if p.get("ai") and p.get("hero")]
            if ai_players:
                publish("phase", {"phase": "ai_players"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                for p in ai_players:
                    act = await ai_player_action(recent, p["hero"])
                    if act:
                        who = p["hero"].get("name") or p.get("name", "ИИ")
                        game["messages"].append({"role": "user", "content": act, "ts": _now(), "who": who})
                        actions.append((p["hero"], who, f"{who} — {act}"))
            history = _history(game)

            if mode != "novel":
                # В старых партиях судья оценивает группу по листу ведущего.
                # При раздельных проверках ему передаём по одному действию.
                publish("phase", {"phase": "judge"})
                combined = " / ".join(a for _, _, a in actions)
                results = []
                for hero, who, action in actions if separate else [(game["character"], "", combined)]:
                    decision = await decide_check(history, action)
                    if not decision.get("needs_check"):
                        continue
                    roll_info, roll_text = _check_roll({**game, "character": hero}, decision)
                    if separate:
                        roll_info["who"] = who
                        roll_text = roll_text.replace("[БРОСОК: ", f"[БРОСОК: {who} · ", 1)
                    game["messages"].append({"role": "system_roll", "content": roll_text,
                                             "ts": _now(), "roll": roll_info})
                    publish("roll", roll_info)
                    results.append(roll_text)
                if results:
                    summary = "\n".join(results)
                    history.append({"role": "user", "content": f"Действия раунда: {combined}\n{summary}"})

            companion = game.get("companion")
            if companion:
                publish("phase", {"phase": "companion"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                act = realm.reaction(game) or await companion_action(realm.brief(game, recent), companion)
                if act:
                    game["messages"].append({"role": "companion", "content": act,
                                             "ts": _now(), "name": companion["name"]})
                    publish("companion", {"name": companion["name"], "action": act})
                    history.append({"role": "user",
                                    "content": f"[Спутник {companion['name']}]: {act}"})

            publish("phase", {"phase": "narrate"})
            parts: list[str] = []
            budget, sampler = pace.generation(game, LENGTH_TOKENS.get(game.get("length", "normal"), 650))
            report: dict[str, Any] = {}   # кто рассказал раунд (заполняет chat_stream)
            async for chunk in llm.chat_stream(history, max_tokens=budget,
                                               temperature=sampler.get("temperature"),
                                               top_p=sampler.get("top_p"), report=report, role="narrator"):
                parts.append(chunk)
                publish("token", {"text": chunk})
            narrative = "".join(parts).strip()
            if not narrative:
                raise LLMError("мастер не ответил")

            new_msg = {"role": "assistant", "content": narrative, "ts": _now()}
            _set_provider(new_msg, report.get("provider"))
            publish("phase", {"phase": "settle"})
            state = await extract_state(narrative)
            changes = await team.extract_team_changes(game, narrative) if separate else None
            if mode == "novel":
                clock.step("choices")
            choices = (await generate_choices(narrative, mode, game["setting"].get("name", ""))
                       if mode == "novel" else [])
            clock.step("save")
            # Учитываем изменения состава и правки за весь раунд, включая ожидание итогов.
            fresh = _load_for_merge(game, memory)
            if not fresh or not fresh.get("mp") or fresh["mp"].get("invite_token") != mp.get("invite_token"):
                raise LLMError("сетевая партия удалена или заменена, раунд не сохранён")
            if fresh:
                fchar = fresh.get("character") or {}
                for key in ("inventory", "stat_points", "level", "max_hp", "equipment", "pending_loot"):
                    if key in fchar:
                        game["character"][key] = fchar[key]
                _merge_quests(game, fresh, state)
                if fresh.get("authors_note") is not None:
                    game["authors_note"] = fresh["authors_note"]
                for key in ("companion", "favorite", "status"):
                    if key in fresh:
                        game[key] = fresh[key]
                # правки стоп-тем/памяти, сделанные во время генерации, не затираем
                for key in ("taboos", "memory_prompt", "chapter_size"):
                    if key in fresh:
                        game[key] = fresh[key]
                # состав мог измениться (вход/уход/герой гостя): берём свежий,
                # но потреблённые действия и номер раунда оставляем свои
                fresh_mp = fresh.get("mp") or {}
                if fresh_mp:
                    mp["players"] = fresh_mp.get("players", mp["players"])
                    mp["invite_token"] = fresh_mp.get("invite_token", mp.get("invite_token"))
                    for key in ("poll", "offers"):
                        if key in fresh_mp:
                            mp[key] = fresh_mp[key]
                # правки знаний мира: правки участников важнее, новых НПС не теряем
                if isinstance(fresh.get("lore"), list):
                    known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
                    game["lore"] = list(fresh["lore"]) + [e for e in game.get("lore", [])
                                                         if str(e.get("title", "")).lower() not in known]
                game["messages"] = _merge_messages(fresh, base_len, game["messages"])
            game["messages"].append(new_msg)
            new_msg["state_before"] = _state_snapshot(game)
            sheets = team.snapshot_sheets(game)
            if sheets:
                new_msg["state_before"]["team_sheets"] = sheets
            if separate:
                team.apply_team_changes(game, state, changes)
            else:
                mp.pop("settlement_failed", None)
            died, leveled_to = _apply_state_changes(game, state)
            team.prune_offers(game)
            new_npc_titles = _apply_npc_lore(game, state)
            _apply_codex(game, state)
            adventure.settle(game, state, narrative)
            ctx = _ctx_usage(game)
            _maybe_new_chapter(game, narrative)
            mp["pending"] = []
            mp["round"] = int(mp.get("round", 0)) + 1
            storage.save(game)
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game_id, new_npc_titles[0]))
            publish("state", _public_state(game, scene_en=state.get("scene_en", ""),
                                                        ctx=ctx, new_lore=new_npc_titles))
            if leveled_to:
                publish("levelup", {"level": leveled_to})
            if choices:
                publish("choices", {"choices": choices})
            if died:
                publish("death", {"name": game["character"].get("name", "Герой")})
            for d in await _check_achievements():
                publish("achievement",
                            {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            publish("done", {"messages": len(game["messages"])})
            return {"ok": True}
        except LLMError as exc:
            # рассказ не вышел: сообщаем всем, чтобы интерфейс не ждал вечно
            publish("error", {"detail": str(exc)})
            return {"ok": False, "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            publish("error", {"detail": f"непредвиденная ошибка: {exc}"})
            return {"ok": False, "detail": f"непредвиденная ошибка: {exc}"}
        finally:
            clock.finish()
            _MP_RUNNING.discard(game_id)
