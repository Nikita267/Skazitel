"""Отряд в сетевой партии. Листы общие, переписка и личные цели хранятся отдельно."""
from __future__ import annotations

import copy
import json
import os
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StrictInt

from . import mp, storage
from .config import config
from .gm import STAT_KEYS
from .llm import llm
from .turn import _apply_state_changes, _equip_slots, _int, _inventory_cap, _now

router = APIRouter(prefix="/api/games/{game_id}/team")
Row = dict[str, Any]


def _hero(game: Row, player: Row) -> Row | None:
    return game.get("character") if player.get("is_host") else player.get("hero")


def _xp(game: Row, player: Row) -> int:
    return (game if player.get("is_host") else player).get("xp", 0)


def _member(game: Row, player_id: str, *, human: bool = True) -> Row:
    for p in game["mp"]["players"]:
        if p["player_id"] == player_id and _hero(game, p) and not p.get("spectator"):
            if not (human and p.get("ai")):
                return p
    raise HTTPException(400, "участник недоступен или ещё не создал героя")


def _access(game_id: str, request: Request, *, host: bool = False, read: bool = False,
            private: bool = False) -> tuple[Row, Row]:
    game = storage.load(game_id)
    if not game or game.get("id") != game_id:
        raise HTTPException(404, "партия не найдена")
    if not game.get("mp"):
        raise HTTPException(400, "сначала включите сетевую игру")
    p = mp._mp_player(game["mp"], request.headers.get("x-mp-secret", ""))
    if not p or p.get("ai"):
        raise HTTPException(403, "для этого нужен личный ключ участника")
    if not read:
        if p.get("spectator") or not _hero(game, p):
            raise HTTPException(403, "действие доступно только игрокам с героем")
        if host and not p.get("is_host"):
            raise HTTPException(403, "это решает ведущий")
        if not private and game_id in mp._MP_RUNNING:
            raise HTTPException(409, "идёт рассказ мастера, дождитесь конца сцены")
    return game, p


def _save(game: Row, kind: str) -> Row:
    storage.save(game)
    payload: Row = {"kind": kind}
    if kind in ("sheet", "trade"):
        # Обновляем в том числе боковой лист открытой партии после чужой сделки.
        payload["sheets"] = [_public_sheet(game, p) for p in game["mp"]["players"] if _hero(game, p)]
    mp._mp_publish(game["id"], "team", payload)
    return {"ok": True}


def _notify(game: Row, target: str, kind: str) -> None:
    """Личные уведомления без текста и адресата в общей рассылке."""
    for q, pid in mp._MP_SUBS.get(game["id"], {}).items():
        if pid == target:
            q.put_nowait(("team", {"kind": kind}))


# Конфиденциальные записи никогда не добавляем в game, даже на время сборки ответа.
# Файл лежит вне подкаталогов иллюстраций и бэкапов, удаляется вместе с партией.
def _private_path(game: Row):
    return config.saves_dir / game["id"] / "team-private.json"


def _private(game: Row) -> Row:
    path = _private_path(game)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(data, dict) and isinstance(data.get("goals"), dict)
                and isinstance(data.get("messages"), list)
                and all(isinstance(m, dict) for m in data["messages"])):
            return data
    except FileNotFoundError:
        return {"goals": {}, "messages": []}
    except (OSError, ValueError):
        pass
    raise HTTPException(409, "файл личных записей повреждён или недоступен, запись отменена")


def _write_private(game: Row, data: Row) -> Row:
    path = _private_path(game)
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        raise HTTPException(503, "не удалось сохранить личные записи")
    return {"ok": True}


def _role(p: Row) -> str:
    if p.get("is_host"):
        return "host"
    if p.get("spectator"):
        return "spectator"
    return "ai" if p.get("ai") else "player"


def _poll_view(poll: Row, pid: str) -> Row:
    votes = poll["votes"]
    return {"id": poll["id"], "question": poll["question"], "options": poll["options"],
            "counts": [list(votes.values()).count(i) for i in range(len(poll["options"]))],
            "mine": votes.get(pid), "closed": poll["closed"]}


def _public_sheet(game: Row, p: Row) -> Row:
    hero = _hero(game, p)
    return {"player_id": p["player_id"], "name": p["name"], "role": _role(p),
            "hero": hero, "xp": _xp(game, p), "capacity": _inventory_cap(hero) if hero else 0}


@router.get("")
async def get_team(game_id: str, request: Request, response: Response) -> Row:
    game, me = _access(game_id, request, read=True)
    response.headers["Cache-Control"] = "private, no-store"
    pid = me["player_id"]
    party = game["mp"]
    players = [_public_sheet(game, p) for p in party["players"]]
    result = {"players": players, "role": _role(me), "me": pid, "round": party.get("round", 0),
              "mode": game.get("mode", "classic"), "busy": game_id in mp._MP_RUNNING,
              "separate_checks": bool(party.get("separate_checks")),
              "settlement_failed": bool(party.get("settlement_failed")),
              "poll": _poll_view(party["poll"], pid) if party.get("poll") else None,
              "messages": [], "goal": "", "offers": [], "private_error": False}
    if me.get("spectator") or not _hero(game, me):
        return result
    result["offers"] = [o for o in party.get("offers", []) if pid in (o["sender"], o["target"])]
    try:
        data = _private(game)
    except HTTPException:
        result["private_error"] = True
        return result
    result["goal"] = data["goals"].get(pid, "")
    result["messages"] = [m for m in data["messages"] if pid in (m.get("sender"), m.get("target"))]
    return result


class TeamReq(BaseModel, extra="forbid"):
    """Роль и автор действия всегда определяются сервером."""


class RulesReq(TeamReq):
    separate_checks: bool


@router.put("/rules")
async def set_rules(game_id: str, request: Request, req: RulesReq) -> Row:
    game, _ = _access(game_id, request, host=True)
    game["mp"]["separate_checks"] = req.separate_checks
    return _save(game, "rules")


class SheetReq(TeamReq):
    player_id: str
    hp_change: StrictInt = Field(0, ge=-60, le=60)
    xp_award: StrictInt = Field(0, ge=0, le=10000)
    item: str = Field("", max_length=60)


def _apply_guest(game: Row, p: Row, changes: Row) -> None:
    """Рост уровня, здоровье и находки следуют тем же правилам, что у ведущего."""
    sheet = {"character": p["hero"], "mode": game.get("mode"), "xp": p.get("xp", 0)}
    _apply_state_changes(sheet, changes)
    p["xp"] = sheet["xp"]


def _check_transfer(dest: Row, item: str, outgoing: str = "") -> None:
    items = dest.get("inventory", [])
    if item in items or any(e.get("name") == item for e in dest.get("equipment", [])):
        raise HTTPException(409, "такая вещь уже есть у получателя")
    if len(items) - int(bool(outgoing)) >= _inventory_cap(dest):
        raise HTTPException(409, "у получателя нет свободного места")


@router.patch("/sheet")
async def patch_sheet(game_id: str, request: Request, req: SheetReq) -> Row:
    game, _ = _access(game_id, request, host=True)
    p = _member(game, req.player_id, human=False)
    hero = _hero(game, p)
    item = req.item.strip()
    if not (req.hp_change or req.xp_award or item):
        raise HTTPException(400, "укажите изменение здоровья, опыт или предмет")
    if game.get("mode") == "novel" and (req.hp_change or req.xp_award):
        raise HTTPException(400, "в новелле нет здоровья и опыта")
    if item:
        _check_transfer(hero, item)
        hero["inventory"] = [*hero.get("inventory", []), item]
    changes = {"hp_change": req.hp_change, "xp_award": req.xp_award}
    if p.get("is_host"):
        _apply_state_changes(game, changes)
    else:
        _apply_guest(game, p, changes)
    return _save(game, "sheet")


class ItemReq(TeamReq):
    action: Literal["take", "discard", "equip", "unequip", "stat"]
    item: str = Field("", max_length=60)
    stat: str = ""


@router.post("/item")
async def item_action(game_id: str, request: Request, req: ItemReq) -> Row:
    game, me = _access(game_id, request)
    hero = _hero(game, me)
    item = req.item.strip()
    inv = hero.setdefault("inventory", [])
    equip = hero.setdefault("equipment", [])
    if req.action in ("stat", "equip") and req.stat not in STAT_KEYS:
        raise HTTPException(400, "укажите характеристику")
    if req.action == "stat":
        if game.get("mode") == "novel" or int(hero.get("stat_points") or 0) < 1:
            raise HTTPException(409, "нет свободных очков характеристик")
        if hero["stats"][req.stat] >= 20:
            raise HTTPException(409, "характеристика уже на максимуме")
        hero["stat_points"] -= 1
        hero["stats"][req.stat] += 1
    elif req.action == "equip":
        if item not in inv or len(equip) >= _equip_slots(hero.get("level", 1)):
            raise HTTPException(409, "проверьте наличие вещи и свободных ячеек")
        inv.remove(item)
        equip.append({"name": item, "stat": req.stat, "mod": 1})
    elif req.action == "unequip":
        slot = next((e for e in equip if e.get("name") == item), None)
        if not slot or item in inv:
            raise HTTPException(409, "не удалось вернуть вещь на склад")
        equip.remove(slot)
        inv.append(item)
    else:
        pending = hero.get("pending_loot", [])
        if item not in pending:
            raise HTTPException(409, "этой находки уже нет")
        if req.action == "take":
            _check_transfer(hero, item)
            inv.append(item)
        pending.remove(item)
    prune_offers(game)
    return _save(game, "sheet")


class OfferReq(TeamReq):
    player_id: str
    item: str = Field(max_length=60)
    want: str = Field("", max_length=60)


class AnswerReq(TeamReq):
    offer_id: str
    action: Literal["accept", "cancel", "decline"]


def _pair(game: Row, offer: Row) -> tuple[Row, Row]:
    source = _hero(game, _member(game, offer["sender"]))
    dest = _hero(game, _member(game, offer["target"]))
    item, want = offer["item"], offer["want"]
    if item not in source.get("inventory", []) or (want and want not in dest.get("inventory", [])):
        raise HTTPException(409, "предмета больше нет на складе, создайте новое предложение")
    _check_transfer(dest, item, want)
    if want:
        _check_transfer(source, want, item)
    return source, dest


def prune_offers(game: Row) -> None:
    """Если один из героев ушёл или вещь потрачена, предложение снимается."""
    party = game["mp"]
    if not party.get("offers"):
        return
    keep = []
    for offer in party["offers"]:
        try:
            _pair(game, offer)
        except HTTPException:
            continue
        keep.append(offer)
    party["offers"] = keep


def _recipient(game: Row, me: Row, target: str) -> None:
    if me["player_id"] == target:
        raise HTTPException(400, "выберите другого игрока")
    _member(game, target)


@router.post("/offer")
async def propose(game_id: str, request: Request, req: OfferReq) -> Row:
    game, me = _access(game_id, request)
    _recipient(game, me, req.player_id)
    offer = {"id": uuid.uuid4().hex, "sender": me["player_id"], "target": req.player_id,
             "item": req.item.strip(), "want": req.want.strip()}
    if not offer["item"]:
        raise HTTPException(400, "выберите вещь для передачи")
    _pair(game, offer)
    prune_offers(game)
    offers = game["mp"].setdefault("offers", [])
    if any(o["sender"] == me["player_id"] and o["item"] == offer["item"] for o in offers):
        raise HTTPException(409, "эта вещь уже предложена, сначала отзовите предложение")
    offers.append(offer)
    storage.save(game)
    _notify(game, offer["target"], "offer")
    return {"ok": True}


@router.post("/answer")
async def answer(game_id: str, request: Request, req: AnswerReq) -> Row:
    game, me = _access(game_id, request)
    offers = game["mp"].get("offers", [])
    offer = next((o for o in offers if o["id"] == req.offer_id), None)
    if not offer:
        raise HTTPException(409, "предложение уже снято")
    if offer["sender" if req.action == "cancel" else "target"] != me["player_id"]:
        raise HTTPException(403, "ответить может адресат, отозвать предложение может отправитель")
    if req.action == "accept":
        # Между проверкой обоих складов и единственной атомарной записью нет await.
        source, dest = _pair(game, offer)
        item, want = offer["item"], offer["want"]
        source["inventory"].remove(item)
        dest.setdefault("inventory", []).append(item)
        if want:
            dest["inventory"].remove(want)
            source["inventory"].append(want)
    offers.remove(offer)
    prune_offers(game)
    if req.action != "accept":
        storage.save(game)
        _notify(game, offer["target" if req.action == "cancel" else "sender"], "withdrawn")
        return {"ok": True}
    return _save(game, "trade")


class GoalReq(TeamReq):
    text: str = Field(max_length=500)


class MessageReq(TeamReq):
    player_id: str
    text: str = Field(max_length=1000)


@router.put("/goal")
async def set_goal(game_id: str, request: Request, req: GoalReq) -> Row:
    game, me = _access(game_id, request, private=True)
    data = _private(game)
    pid = me["player_id"]
    if req.text.strip():
        data["goals"][pid] = req.text.strip()
    else:
        data["goals"].pop(pid, None)
    return _write_private(game, data)


@router.post("/message")
async def whisper(game_id: str, request: Request, req: MessageReq) -> Row:
    game, me = _access(game_id, request, private=True)
    _recipient(game, me, req.player_id)
    if not req.text.strip():
        raise HTTPException(400, "напишите сообщение")
    data = _private(game)
    data["messages"].append({"sender": me["player_id"], "target": req.player_id,
                             "text": req.text.strip(), "ts": _now()})
    data["messages"] = data["messages"][-200:]
    result = _write_private(game, data)
    _notify(game, req.player_id, "message")
    return result


class PollReq(TeamReq):
    question: str = Field(max_length=240)
    options: list[str]


class CloseReq(TeamReq):
    poll_id: str


class VoteReq(CloseReq):
    choice: StrictInt


def _open_poll(game: Row, poll_id: str) -> Row:
    poll = game["mp"].get("poll")
    if not poll or poll["id"] != poll_id or poll["closed"]:
        raise HTTPException(409, "это голосование уже завершено")
    return poll


@router.post("/poll")
async def open_poll(game_id: str, request: Request, req: PollReq) -> Row:
    game, _ = _access(game_id, request, host=True)
    poll = game["mp"].get("poll")
    if poll and not poll["closed"]:
        raise HTTPException(409, "сначала завершите текущее голосование")
    options = [v.strip() for v in req.options]
    if (not req.question.strip() or not 2 <= len(options) <= 6 or any(not v or len(v) > 80 for v in options)
            or len({v.casefold() for v in options}) != len(options)):
        raise HTTPException(400, "нужен вопрос и от 2 до 6 разных вариантов длиной до 80 знаков")
    game["mp"]["poll"] = {"id": uuid.uuid4().hex, "question": req.question.strip(),
                          "options": options, "votes": {}, "closed": False}
    return _save(game, "question")


@router.post("/vote")
async def vote(game_id: str, request: Request, req: VoteReq) -> Row:
    game, me = _access(game_id, request)
    poll = _open_poll(game, req.poll_id)
    if not 0 <= req.choice < len(poll["options"]):
        raise HTTPException(400, "такого варианта ответа нет")
    poll["votes"][me["player_id"]] = req.choice
    return _save(game, "poll")


@router.post("/close")
async def close_poll(game_id: str, request: Request, req: CloseReq) -> Row:
    game, _ = _access(game_id, request, host=True)
    _open_poll(game, req.poll_id)["closed"] = True
    return _save(game, "poll")


# Расчёт последствий общей сцены. Обычный разбор по-прежнему отвечает за
# общие задания, кодекс и НПС. Второй, только с включённым правилом, уточняет
# адресатов всех личных изменений за один запрос, включая героя ведущего.
def snapshot_sheets(game: Row) -> Row:
    return {p["player_id"]: {"hero": copy.deepcopy(p["hero"]), "xp": p.get("xp", 0)}
            for p in game["mp"]["players"] if p.get("hero") and not p.get("is_host")}


def restore_sheets(game: Row, snap: Row) -> None:
    party = game.get("mp")
    if not party or "team_sheets" not in snap:
        return
    for p in party["players"]:
        sheet = snap["team_sheets"].get(p["player_id"])
        if sheet and p.get("hero") and not p.get("is_host"):
            p["hero"] = copy.deepcopy(sheet["hero"])
            p["xp"] = sheet["xp"]
    party.pop("offers", None)


def _personal_changes(values: Row) -> Row:
    result = {}
    for key, low, high in (("hp_change", -60, 60), ("xp_award", 0, 1000), ("gold_change", -9999, 9999)):
        result[key] = max(low, min(high, _int(values.get(key))))
    for key in ("inventory_add", "inventory_remove"):
        raw = values.get(key)
        result[key] = ([x.strip()[:60] for x in raw[:10] if isinstance(x, str) and x.strip()]
                       if isinstance(raw, list) else [])
    return result


async def extract_team_changes(game: Row, narrative: str) -> Row | None:
    members = {p["player_id"]: _hero(game, p)["name"] for p in game["mp"]["players"]
               if _hero(game, p) and not p.get("spectator")}
    system = (
        'Выдели последствия сцены для героев по именам. Ответ только JSON вида '
        '{"changes":[{"player_id":"id из списка","hp_change":-2,"xp_award":5,"gold_change":0,'
        '"inventory_add":["Ключ"],"inventory_remove":[]}]}. Числа обозначают изменения за эту сцену. '
        'Не выдумывай награды, урон и предметы. Неясных адресатов пропускай. '
        'Одна запись на героя, без изменений верни {"changes":[]}.')
    try:
        res = await llm.chat_json([{"role": "system", "content": system},
                                   {"role": "user", "content": "Герои по id: " + json.dumps(
                                       members, ensure_ascii=False) + "\nСцена: " + narrative}],
                                  role="state", max_tokens=650, reasoning=False)
        if not isinstance(res.get("changes"), list):
            return None
        changes = {}
        for row in res["changes"][:10]:
            pid = row.get("player_id") if isinstance(row, dict) else None
            if isinstance(pid, str) and pid in members and pid not in changes:
                changes[pid] = _personal_changes(row)
        return changes if changes or not res["changes"] else None
    except Exception:
        return None


def apply_team_changes(game: Row, state: Row, changes: Row | None) -> None:
    """Без разбивки по героям нельзя приписывать весь урон и добычу ведущему."""
    game["mp"]["settlement_failed"] = changes is None
    state.update(_personal_changes({}))
    for p in game["mp"]["players"]:
        change = (changes or {}).get(p["player_id"])
        if not change:
            continue
        if p.get("is_host"):
            state.update(change)
        elif p.get("hero") and not p.get("spectator"):
            _apply_guest(game, p, change)
