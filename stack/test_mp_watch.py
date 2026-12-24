# -*- coding: utf-8 -*-
"""Мультиплеер: наблюдатели без героя и сигнал «ваш ход» (сцена 4, пункт 6).

Наблюдатель входит по приглашению отдельной кнопкой: не занимает игровое место, не
создаёт героя, не ждётся раундом и не подаёт действий — только смотрит рассказ. Для
сигнала «ваш ход» приветствие потока называет состав с готовностью и флаг «мастер
рассказывает». Набор герметичен: партии во временном каталоге, вызовы модели подменены.
Запуск: python stack/test_mp_watch.py (движок не нужен)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
import app.main as m  # noqa: E402
import app.mp as mp_mod  # noqa: E402
import app.turn as t   # noqa: E402
from app.llm import LLMError  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


# изоляция до первого обращения к сейвам: партии — во временном каталоге
TMP = Path(tempfile.mkdtemp(prefix="sf_watch_"))
config.config.saves_dir = TMP
config.config.auto_npc_portraits = False

EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}
LEAK = {"n": 0}                      # настоящие вызовы модели (мимо фейков)


@contextmanager
def patched():
    """Подменить вызовы модели в обоих доменах конвейера: рассказчик, судья, экстрактор,
    спутник и варианты. Набор герметичен без движка и без сети."""
    async def stream(history, **kw):
        for tok in ("Дверь ", "распахивается."):
            yield tok

    async def no_check(history, action):
        return {"needs_check": False}

    async def extract(narrative):
        return dict(EMPTY)

    async def companion(recent, companion_dict):
        return ""

    async def choices(*a, **kw):
        return []

    async def leak(*a, **kw):
        LEAK["n"] += 1
        raise LLMError("настоящий вызов модели в тесте")

    saved = (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
             t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state)
    m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state = stream, leak, no_check, extract
    t.companion_action, t.generate_choices = companion, choices
    mp_mod.decide_check, mp_mod.extract_state = no_check, extract
    try:
        yield
    finally:
        (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
         t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state) = saved


def _hero(name: str) -> dict:
    return {"name": name, "race": "эльф", "class": "лучник", "appearance": "", "personality": "",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 5, "level": 1, "stat_points": 0}


def _mp_game(tc: TestClient) -> tuple[dict, dict]:
    """Партия с включённым мультиплеером: возвращает (партия, креды ведущего)."""
    g = storage.new_game("Зрительный зал", "dark_fantasy", "", "classic", "normal")
    g["character"] = _hero("Вед")
    g["setting"] = {"name": "Мир", "description": ""}
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна.", "ts": "1"}]
    storage.save(g)
    creds = tc.post(f"/api/games/{g['id']}/mp/enable").json()["player"]
    return storage.load(g["id"]), creds


def _join(tc: TestClient, token: str, name: str, watch: bool = False):
    return tc.post(f"/api/mp/join/{token}", json={"name": name, "spectator": watch})


def _roster(tc: TestClient, gid: str, secret: str) -> list[dict]:
    return tc.get(f"/api/games/{gid}/mp/state", headers={"x-mp-secret": secret}).json()["roster"]


def t_watch_join(tc: TestClient) -> None:
    g, host = _mp_game(tc)
    gid, token = g["id"], g["mp"]["invite_token"]
    info = tc.get(f"/api/mp/join/{token}").json()
    check("карточка приглашения: игроки и наблюдатели считаются раздельно",
          info["players"] == 1 and info["spectators"] == 0 and info["max_players"] == mp_mod.MP_MAX_PLAYERS, str(info))
    r = _join(tc, token, "Зритель", watch=True)
    ok = r.status_code == 200
    res = r.json() if ok else {}
    check("вход наблюдателем: принято, в кредах пометка наблюдателя",
          ok and res["player"]["spectator"] is True and bool(res["player"]["secret"]), f"{r.status_code} {r.text[:160]}")
    saved = next(p for p in storage.load(gid)["mp"]["players"] if p["name"] == "Зритель")
    check("наблюдатель в составе без героя, с пометкой", saved.get("spectator") is True and saved.get("hero") is None, str(saved)[:200])
    info = tc.get(f"/api/mp/join/{token}").json()
    check("в карточке приглашения: игроков по-прежнему один, наблюдателей — один", info["players"] == 1 and info["spectators"] == 1, str(info))
    r = _join(tc, token, "Игрок")
    check("игрок входит как обычно — с местом и без пометки",
          r.status_code == 200 and not r.json()["player"].get("spectator"), r.text[:160])
    r = tc.post(f"/api/games/{gid}/mp/character", json={"secret": r.json()["player"]["secret"], "character": _hero("Яса")})
    check("игрок заводит героя, как обычно", r.status_code == 200, f"{r.status_code} {r.text[:160]}")
    roster = _roster(tc, gid, host["secret"])
    row = next(p for p in roster if p["name"] == "Зритель")
    check("состав для интерфейса помечает наблюдателя, и тот не «готов»",
          row["spectator"] is True and row["ready"] is False and row["hero"] == "", str(row))
    game = storage.load(gid)
    check("раунд ждёт игроков (по имени участника), а не наблюдателя",
          sorted(mp_mod._mp_waiting_names(game)) == sorted(["Вед", "Игрок"])
          and [p["name"] for p in mp_mod._mp_active_players(game)] == ["Вед", "Игрок"], str(mp_mod._mp_waiting_names(game)))
    watch = res["player"]["secret"]
    r = tc.post(f"/api/games/{gid}/mp/action", json={"secret": watch, "action": "opening the door"})
    check("наблюдатель не подаёт действий — 400 с объяснением",
          r.status_code == 400 and "наблюдател" in r.json()["detail"], f"{r.status_code} {r.text[:160]}")
    r = tc.post(f"/api/games/{gid}/mp/character", json={"secret": watch, "character": _hero("Лишний")})
    check("наблюдатель не заводит героя", r.status_code == 400 and "наблюдател" in r.json()["detail"], f"{r.status_code} {r.text[:160]}")
    state = tc.get(f"/api/games/{gid}/mp/state", headers={"x-mp-secret": watch}).json()
    check("наблюдатель видит состояние раунда (кто ещё готовится)",
          state["round"] == 0 and sorted(state["waiting_for"]) == ["Вед", "Игрок"], str(state)[:200])
    hello = mp_mod._mp_hello(storage.load(gid))
    check("приветствие потока: раунд, состав, «мастер рассказывает» — нет",
          hello["round"] == 0 and any(p["spectator"] for p in hello["roster"]) and hello["narrating"] is False, str(hello)[:200])
    mp_mod._MP_RUNNING.add(gid)
    try:
        hello = mp_mod._mp_hello(storage.load(gid))
    finally:
        mp_mod._MP_RUNNING.discard(gid)
    check("приветствие потока во время рассказа: «мастер рассказывает» — да", hello["narrating"] is True, str(hello)[:200])


def t_watch_round(tc: TestClient) -> None:
    """Раунд решается без наблюдателя: ведущий и игрок походили — рассказ пошёл."""
    g, host = _mp_game(tc)
    gid, token = g["id"], g["mp"]["invite_token"]
    watch = _join(tc, token, "Зритель", watch=True).json()["player"]["secret"]
    player = _join(tc, token, "Игрок").json()["player"]
    tc.post(f"/api/games/{gid}/mp/character", json={"secret": player["secret"], "character": _hero("Яса")})
    tc.post(f"/api/games/{gid}/mp/action", json={"secret": host["secret"], "action": "открываю дверь"})
    r = tc.post(f"/api/games/{gid}/mp/action", json={"secret": player["secret"], "action": "следую за ведущим"})
    check("оба игрока походили — раунд решён сразу, наблюдателя не ждали",
          r.status_code == 200 and r.json()["resolved"] is True and r.json()["ok"] is True, f"{r.status_code} {r.text[:200]}")
    game = storage.load(gid)
    actions = [x for x in game["messages"] if x["role"] == "user"]
    check("в истории действия игроков и рассказ мастера; раунд закрыт",
          [x["who"] for x in actions] == ["Вед", "Яса"] and game["messages"][-1]["role"] == "assistant"
          and game["mp"]["round"] == 1 and game["mp"]["pending"] == [], str([(x["who"], x["content"]) for x in actions]))
    check("наблюдатель остался в составе без героя", any(p.get("spectator") and p["name"] == "Зритель" for p in game["mp"]["players"]))
    hello = mp_mod._mp_hello(game)
    check("после раунда приветствие: новый раунд, никто не готов", hello["round"] == 1 and not any(p["ready"] for p in hello["roster"]), str(hello)[:200])
    r = tc.post(f"/api/games/{gid}/mp/leave", json={"secret": watch})
    check("наблюдатель уходит так же, как игрок", r.status_code == 200 and not any(p["name"] == "Зритель" for p in storage.load(gid)["mp"]["players"]), r.text[:160])


def t_watch_seats(tc: TestClient) -> None:
    g, host = _mp_game(tc)
    gid, token = g["id"], g["mp"]["invite_token"]
    for n in range(mp_mod.MP_MAX_SPECTATORS):
        r = _join(tc, token, f"Зритель {n + 1}", watch=True)
        if r.status_code != 200:
            break
    check(f"наблюдателей входит до предела ({mp_mod.MP_MAX_SPECTATORS}), игровое место они не занимают",
          r.status_code == 200 and len(storage.load(gid)["mp"]["players"]) == mp_mod.MP_MAX_SPECTATORS + 1
          and tc.get(f"/api/mp/join/{token}").json()["players"] == 1, f"{r.status_code} {r.text[:160]}")
    r = _join(tc, token, "Лишний зритель", watch=True)
    check("за пределом наблюдателям — «нет свободных мест»", r.status_code == 409 and "свободных мест" in r.json()["detail"], f"{r.status_code} {r.text[:160]}")
    joined = 1
    for n in range(mp_mod.MP_MAX_PLAYERS):
        r = _join(tc, token, f"Игрок {n + 2}")
        if r.status_code != 200:
            break
        joined += 1
    check(f"игроков входит столько же, сколько и без наблюдателей ({mp_mod.MP_MAX_PLAYERS}, включая ведущего)",
          joined == mp_mod.MP_MAX_PLAYERS and r.status_code == 409, f"вошло {joined}, последний ответ {r.status_code}")
    with patched():
        r = tc.post(f"/api/games/{gid}/mp/ai", json={"secret": host["secret"], "hint": ""})
    check("ИИ-игроку тоже нет места, и модель зря не зовётся", r.status_code == 409 and LEAK["n"] == 0, f"{r.status_code} {r.text[:160]}")
    check("предел наблюдателей разумно широк", mp_mod.MP_MAX_SPECTATORS >= 8)
    check("настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    tc = TestClient(m.app)   # без контекста: lifespan и примиритель движка не поднимаются
    try:
        with patched():      # набор целиком герметичен: настоящий вызов модели — провал
            t_watch_join(tc)
            t_watch_round(tc)
            t_watch_seats(tc)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nНаблюдатели и «ваш ход»: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
