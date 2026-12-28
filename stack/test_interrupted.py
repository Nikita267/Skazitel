# -*- coding: utf-8 -*-
"""Сбой хода ничего не теряет: обрывок ответа сохраняется с пометкой «оборван»,
«Продолжить» рассчитывает его целиком, ход без единого токена не записывается,
а сбой свайпа и мультиплеер ничего не меняют.
Запуск: python stack/test_interrupted.py (движок не нужен)."""
from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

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


TMP = Path(tempfile.mkdtemp(prefix="sf_interrupted_"))
_SNAP = {"saves_dir": config.config.saves_dir,
         "auto_npc_portraits": config.config.auto_npc_portraits}
config.config.saves_dir = TMP
config.config.auto_npc_portraits = False   # фоновые портреты в тесте не нужны

BREAK = LLMError("local: обрыв ответа посреди генерации")
NO_ANSWER = LLMError("ни один провайдер не ответил (local): пустой ответ")
EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}
CALLS = {"stream": 0, "state": []}   # сентинели: фейки обязаны прорезаться в конвейер
LEAK = {"n": 0}                      # настоящие вызовы модели (chat_json мимо фейков)


@contextmanager
def patched(*, tokens=(), exc=None, during=None, state=None, judge=None, companion="", pause=0.0):
    """Подменить вызовы модели. Стрим мастера отдаёт tokens (с паузой pause между
    ними) и, если задан, падает с exc; экстрактор состояния возвращает state и
    запоминает тексты (CALLS). Судья и экстрактор подменяются в обоих доменах
    конвейера (turn и mp) — тест герметичен без движка и без сети."""
    CALLS["stream"], CALLS["state"] = 0, []

    async def stream(history, **kw):
        CALLS["stream"] += 1
        if during:
            during()                # правка игрока, случившаяся во время генерации
        for tok in tokens:
            yield tok
            if pause:
                await asyncio.sleep(pause)
        if exc is not None:
            raise exc

    async def extract(narrative):
        CALLS["state"].append(narrative)
        return {**EMPTY, **(state or {})}

    async def decide(history, action):
        return {"needs_check": False, "stat": "dex", "dc": 10, "reason": ""} if judge is None else dict(judge)

    async def comp(recent, companion_dict):
        return companion

    async def choices(*a, **kw):
        return []

    async def leak(*a, **kw):
        LEAK["n"] += 1               # судья/итоги/выборы мимо фейков — в тесте им не место
        raise LLMError("настоящий вызов модели в тесте")

    saved = (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
             t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state)
    m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state = stream, leak, decide, extract
    t.companion_action, t.generate_choices = comp, choices
    mp_mod.decide_check, mp_mod.extract_state = decide, extract
    try:
        yield
    finally:
        (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
         t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state) = saved


def sse(resp) -> list[tuple[str, dict]]:
    out, ev = [], "message"
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:])))
    return out


def errors_of(ev) -> list[dict]:
    return [d for e, d in ev if e == "error"]


def _hero(hp: int = 12) -> dict:
    return {"name": "Вея", "race": "чел", "class": "лучник", "appearance": "", "personality": "",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": hp, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5,
            "level": 1, "stat_points": 0}


def _game(master: str = "ai", hp: int = 12) -> dict:
    g = storage.new_game("Обрыв", "dark_fantasy", "", "classic", "normal")
    g["master_mode"] = master
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = _hero(hp)
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    storage.save(g)
    return g


def _turn(tc, gid, action="войти в таверну"):
    r = tc.post(f"/api/games/{gid}/turn", json={"action": action})
    return sse(r)


def _cut_game(tc, fragment="Ты входишь в таверну и вид", hp=12) -> dict:
    """Партия после оборванного хода — настоящим сбойным ходом, не заготовкой."""
    g = _game(hp=hp)
    with patched(tokens=[fragment], exc=BREAK):
        _turn(tc, g["id"])
    return storage.load(g["id"])


# ---------- ход ----------
def t_cut_after_tokens():
    g = _game()
    before = storage.load(g["id"])
    with patched(tokens=["Ты входишь в таверну ", "и вид"], exc=BREAK):
        with TestClient(m.app) as tc:
            ev = _turn(tc, g["id"])
            public = tc.get(f"/api/games/{g['id']}").json()
    g2 = storage.load(g["id"])
    msgs = g2["messages"]
    check("обрыв: действие игрока и обрывок в сейве",
          [x["role"] for x in msgs] == ["assistant", "user", "assistant"]
          and msgs[1]["content"] == "войти в таверну" and msgs[2]["content"] == "Ты входишь в таверну и вид",
          str([(x["role"], x["content"]) for x in msgs]))
    check("обрывок помечен interrupted", msgs[2].get("interrupted") is True)
    check("у обрывка есть снимок state_before", isinstance(msgs[2].get("state_before"), dict))
    check("эффекты обрывка не применены",
          (g2["xp"], g2["character"]["hp"]) == (before["xp"], before["character"]["hp"]),
          f"{g2['xp']} {g2['character']['hp']}")
    check("сентинель: итоги из обрывка не извлекались", CALLS["state"] == [], str(CALLS["state"]))
    errs = errors_of(ev)
    check("SSE: токены до обрыва дошли игроку",
          "".join(d["text"] for e, d in ev if e == "token") == "Ты входишь в таверну и вид")
    check("SSE: ошибка с флагом interrupted, без done и state",
          len(errs) == 1 and errs[0].get("interrupted") is True and "обрыв" in errs[0]["detail"]
          and not ({"done", "state"} & {e for e, _ in ev}), str([e for e, _ in ev]))
    check("GET отдаёт пометку клиенту", public["messages"][-1].get("interrupted") is True)


def t_no_answer():
    g = _game()
    before = copy.deepcopy(storage.load(g["id"]))
    with patched(exc=NO_ANSWER):
        with TestClient(m.app) as tc:
            ev = _turn(tc, g["id"], "иду к алтарю")
    errs = errors_of(ev)
    check("без ответа: ход не записан вовсе (сейв не изменился)", storage.load(g["id"]) == before)
    check("без ответа: ни одного токена игроку", not any(e == "token" for e, _ in ev))
    check("без ответа: ошибка без флага interrupted",
          len(errs) == 1 and "interrupted" not in errs[0], str(errs))


def t_cut_with_roll_and_companion():
    g = _game()
    g["companion"] = {"name": "Бруно", "race": "гном", "personality": "ворчливый часовой"}
    storage.save(g)
    judge = {"needs_check": True, "stat": "str", "dc": 12, "reason": ""}
    with patched(tokens=["Дверь ", "поддаётся"], exc=BREAK, judge=judge, companion="Бруно держит факел"):
        with TestClient(m.app) as tc:
            ev = _turn(tc, g["id"], "выломать дверь")
    msgs = storage.load(g["id"])["messages"]
    check("обрыв: бросок кубика и действие спутника записаны вместе с обрывком",
          [x["role"] for x in msgs] == ["assistant", "user", "system_roll", "companion", "assistant"],
          str([x["role"] for x in msgs]))
    check("обрыв: бросок и спутник дошли игроку до обрыва", {"roll", "companion"} <= {e for e, _ in ev})


def t_cut_merges_edits():
    g = _game()
    g["character"]["pending_loot"] = ["Зелье"]
    storage.save(g)
    gid = g["id"]

    def edit_during():
        # пока мастер писал ответ, игрок разобрал находку, завёл квест и оставил заметку
        fr = storage.load(gid)
        fr["character"]["pending_loot"] = []
        fr["character"]["inventory"] = ["Зелье"]
        fr["quests"] = [{"title": "Найти выход", "status": "active", "note": ""}]
        fr["authors_note"] = "мрачнее"
        storage.save(fr)

    with patched(tokens=["Шаг в темноту"], exc=BREAK, during=edit_during):
        with TestClient(m.app) as tc:
            _turn(tc, gid, "шагнуть в темноту")
    g2 = storage.load(gid)
    check("обрыв: правки, сделанные во время сбойного ответа, не затёрты",
          g2["character"]["pending_loot"] == [] and g2["character"]["inventory"] == ["Зелье"]
          and g2["quests"] == [{"title": "Найти выход", "status": "active", "note": ""}]
          and g2["authors_note"] == "мрачнее", str(g2["quests"]) + g2["authors_note"])
    check("обрыв: правки не помешали записи обрывка", g2["messages"][-1].get("interrupted") is True)


def t_client_disconnect():
    """Клиент ушёл посреди стрима (закрыл вкладку, уснул ноутбук): ответ слать некому,
    но написанное обязано попасть в сейв."""
    g = _game()
    tokens = [f"слово{i} " for i in range(400)]   # ~2 с генерации: закрыться успеем на любом железе
    with patched(tokens=tokens, pause=0.005):
        with TestClient(m.app) as tc:
            with tc.stream("POST", f"/api/games/{g['id']}/turn", json={"action": "иду в подземелье"}) as resp:
                seen = 0
                for line in resp.iter_lines():
                    if line.startswith("event: token"):
                        seen += 1
                        if seen == 3:
                            break            # закрыть соединение посреди токенов
            # генератор закрывается финализатором петли — ждём записи в сейв
            g2, deadline = None, time.time() + 3.0
            while time.time() < deadline:
                g2 = storage.load(g["id"])
                if g2["messages"][-1].get("interrupted"):
                    break
                time.sleep(0.02)
    msgs = g2["messages"]
    check("обрыв связи: обрывок с действием игрока в сейве",
          [x["role"] for x in msgs] == ["assistant", "user", "assistant"]
          and msgs[2].get("interrupted") is True and msgs[2]["content"].startswith("слово0 "),
          str([(x["role"], x["content"][:30], x.get("interrupted")) for x in msgs]))
    check("обрыв связи: обрывок короткий — стрим действительно прервался",
          msgs[2]["content"].count("слово") < len(tokens), str(msgs[2]["content"]))


# ---------- «Продолжить» ----------
def t_continue_cut():
    state = {"hp_change": -4, "xp_award": 10, "inventory_add": ["Ржавый ключ"],
             "quest_updates": [{"title": "Встретить старика", "status": "active"}]}
    with TestClient(m.app) as tc:
        g = _cut_game(tc, "Ты входишь в таверну и вид")
        with patched(tokens=["ишь старика за стойкой."], state=state):
            ev = sse(tc.post(f"/api/games/{g['id']}/continue"))
        g2 = storage.load(g["id"])
        last = g2["messages"][-1]
        check("продолжить оборванное: обрывок склеен с дописанным (без абзаца посреди слова)",
              last["content"] == "Ты входишь в таверну и вид ишь старика за стойкой.", last["content"])
        check("продолжить оборванное: пометка снята",
              "interrupted" not in last and "interrupted_swipes" not in last, str(last.get("interrupted")))
        check("сентинель: состояние извлечено из ВСЕГО текста", CALLS["state"] == [last["content"]])
        check("продолжить оборванное: эффекты всего текста применены",
              (g2["character"]["hp"], g2["xp"], g2["character"]["pending_loot"], g2["quests"])
              == (8, 10, ["Ржавый ключ"], [{"title": "Встретить старика", "status": "active", "note": ""}]),
              f"{g2['character']['hp']} {g2['xp']} {g2['character']['pending_loot']} {g2['quests']}")
        check("продолжить оборванное: state_before — состояние ДО эффектов",
              last["state_before"]["character"]["hp"] == 12 and last["state_before"]["xp"] == 0)
        check("продолжить оборванное: дописано в то же сообщение",
              len(g2["messages"]) == 3 and len(CALLS["state"]) == 1)
        check("продолжить оборванное: SSE state + done, без ошибки",
              {"state", "done"} <= {e for e, _ in ev} and not errors_of(ev), str([e for e, _ in ev]))

        # обрыв на границе предложения — дописанное с нового абзаца
        g = _cut_game(tc, "Дверь со скрипом отворилась.")
        with patched(tokens=["В комнату вошёл старик."], state={}):
            tc.post(f"/api/games/{g['id']}/continue")
        check("продолжить оборванное: обрыв на точке — дописанное с нового абзаца",
              storage.load(g["id"])["messages"][-1]["content"]
              == "Дверь со скрипом отворилась.\n\nВ комнату вошёл старик.",
              repr(storage.load(g["id"])["messages"][-1]["content"]))


def t_continue_cut_fails():
    with TestClient(m.app) as tc:
        g = _cut_game(tc, "Ты входишь в таверну")
        before = storage.load(g["id"])
        with patched(tokens=["и видишь старика за"], exc=BREAK):
            ev = sse(tc.post(f"/api/games/{g['id']}/continue"))
        g2 = storage.load(g["id"])
        last = g2["messages"][-1]
        errs = errors_of(ev)
    check("сбой «Продолжить» у оборванного: дописанное приклеено, пометка осталась",
          last["content"] == "Ты входишь в таверну и видишь старика за" and last.get("interrupted") is True,
          str(last["content"]) + str(last.get("interrupted")))
    check("сбой «Продолжить» у оборванного: состояние не тронуто, итоги не извлекались",
          g2["character"] == before["character"] and g2["xp"] == before["xp"] and CALLS["state"] == [])
    check("сбой «Продолжить» у оборванного: ошибка с флагом interrupted",
          len(errs) == 1 and errs[0].get("interrupted") is True and not any(e == "done" for e, _ in ev))


def t_continue_normal_fails():
    """Обычный ответ уже учтён ходом: дописанное при сбое нельзя помечать на нём —
    «Продолжить» применил бы эффекты ответа второй раз. Оно становится отдельным
    оборванным сообщением."""
    with TestClient(m.app) as tc:
        g = _game()
        g["messages"] = [{"role": "user", "content": "иду", "ts": "1"},
                         {"role": "assistant", "content": "Ты идёшь по лесу.", "ts": "2",
                          "state_before": {"xp": 0, "character": None, "quests": []}}]
        storage.save(g)
        before = storage.load(g["id"])
        with patched(tokens=["Вдруг дверь "], exc=BREAK):
            ev = sse(tc.post(f"/api/games/{g['id']}/continue"))
        g2 = storage.load(g["id"])
        errs = errors_of(ev)
    cut = g2["messages"][-1]
    check("сбой «Продолжить» у обычного ответа: дописанное — отдельное сообщение",
          len(g2["messages"]) == 3 and cut["content"] == "Вдруг дверь" and cut.get("interrupted") is True,
          str([(x["role"], x["content"]) for x in g2["messages"]]))
    check("сбой «Продолжить» у обычного ответа: прежний ответ цел",
          g2["messages"][1] == before["messages"][1])
    check("сбой «Продолжить» у обычного ответа: эффекты не применялись",
          g2["character"] == before["character"] and g2["xp"] == before["xp"] and CALLS["state"] == [])
    check("сбой «Продолжить» у обычного ответа: у нового сообщения свой state_before",
          cut["state_before"]["character"]["hp"] == before["character"]["hp"])
    check("сбой «Продолжить» у обычного ответа: ошибка с флагом interrupted",
          len(errs) == 1 and errs[0].get("interrupted") is True)


def t_continue_no_tokens():
    with TestClient(m.app) as tc:
        g = _cut_game(tc)
        before = copy.deepcopy(storage.load(g["id"]))
        with patched(exc=NO_ANSWER):
            ev = sse(tc.post(f"/api/games/{g['id']}/continue"))
    check("«Продолжить» без единого токена: сейв не изменился", storage.load(g["id"]) == before)
    check("«Продолжить» без единого токена: ошибка без флага interrupted",
          len(errors_of(ev)) == 1 and "interrupted" not in errors_of(ev)[0])


def t_continue_settle_failure():
    """Сбой уже после стрима — в итогах или в записи сейва: дописанное не теряется."""
    with TestClient(m.app) as tc:
        g = _cut_game(tc)
        gid = g["id"]
        orig_apply = t._apply_state_changes

        def boom(game, state):
            raise RuntimeError("итоги сломались")

        t._apply_state_changes = boom
        try:
            with patched(tokens=["иш старика."], state={"hp_change": -4}):
                ev = sse(tc.post(f"/api/games/{gid}/continue"))
        finally:
            t._apply_state_changes = orig_apply
        g2 = storage.load(gid)
        errs = errors_of(ev)
        check("сбой в итогах продолжения оборванного: дописанное в сейве, пометка осталась",
              g2["messages"][-1]["content"] == "Ты входишь в таверну и вид иш старика."
              and g2["messages"][-1].get("interrupted") is True and g2["character"]["hp"] == 12,
              f"{g2['messages'][-1]['content']!r} hp={g2['character']['hp']}")
        check("сбой в итогах продолжения оборванного: ошибка с флагом interrupted",
              len(errs) == 1 and errs[0].get("interrupted") is True and not any(e == "done" for e, _ in ev))

        # обычный ответ: первая запись сейва споткнулась — дописанное уходит отдельным сообщением
        g = _game()
        g["messages"] += [{"role": "user", "content": "иду", "ts": "2"},
                          {"role": "assistant", "content": "Ты идёшь по лесу.", "ts": "3"}]
        storage.save(g)
        real_save, calls = storage.save, {"n": 0}

        def flaky(game):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("диск полон")
            return real_save(game)

        storage.save = flaky
        try:
            with patched(tokens=["Ветер усиливается."], state={}):
                ev = sse(tc.post(f"/api/games/{g['id']}/continue"))
        finally:
            storage.save = real_save
        g2 = storage.load(g["id"])
        check("сбой записи при продолжении обычного ответа: дописанное спасено отдельным сообщением",
              [x["content"] for x in g2["messages"]][2:] == ["Ты идёшь по лесу.", "Ветер усиливается."]
              and g2["messages"][-1].get("interrupted") is True,
              str([(x["content"], x.get("interrupted")) for x in g2["messages"]]))
        check("сбой записи при продолжении: ошибка с флагом interrupted",
              len(errors_of(ev)) == 1 and errors_of(ev)[0].get("interrupted") is True)


# ---------- свайпы, правки, экспорт, откат ----------
def t_swipe_failure_keeps_answer():
    with TestClient(m.app) as tc:
        g = _game()
        g["messages"].append({"role": "user", "content": "иду", "ts": "2"})
        g["messages"].append({"role": "assistant", "content": "Ты идёшь по лесу.", "ts": "3"})
        storage.save(g)
        before = copy.deepcopy(storage.load(g["id"]))
        with patched(tokens=["Совсем другой поворо"], exc=BREAK):
            ev = sse(tc.post(f"/api/games/{g['id']}/regenerate"))
        g2 = storage.load(g["id"])
    check("сбой свайпа: прежний ответ цел, сейв не изменился", g2 == before)
    check("сбой свайпа: обрыванный вариант не затесался в историю",
          g2["messages"][-1]["content"] == "Ты идёшь по лесу." and "swipes" not in g2["messages"][-1])
    check("сбой свайпа: ошибка без флага interrupted",
          len(errors_of(ev)) == 1 and "interrupted" not in errors_of(ev)[0])


def t_regen_cut_keeps_mark():
    """Перегенерация обрывка: он остаётся вариантом — вместе с пометкой."""
    with TestClient(m.app) as tc:
        g = _cut_game(tc)
        gid = g["id"]
        with patched(tokens=["Ты остаёшься на морозе и ждёшь."], state={"xp_award": 5}):
            sse(tc.post(f"/api/games/{gid}/regenerate"))
        last = storage.load(gid)["messages"][-1]
        check("перегенерация обрывка: новый ответ на месте, обрывок — вариант 1 из 2",
              last["content"] == "Ты остаёшься на морозе и ждёшь."
              and last.get("swipes") == ["Ты входишь в таверну и вид", "Ты остаёшься на морозе и ждёшь."],
              str(last))
        check("перегенерация обрывка: новый ответ не помечен, номер обрывка помним",
              not last.get("interrupted") and last.get("interrupted_swipes") == [0], str(last.get("interrupted_swipes")))
        r = tc.post(f"/api/games/{gid}/swipe/0")
        last = storage.load(gid)["messages"][-1]
        check("возврат к обрывку: пометка вернулась вместе с ним",
              r.status_code == 200 and last["content"] == "Ты входишь в таверну и вид" and last.get("interrupted") is True)
        tc.post(f"/api/games/{gid}/swipe/1")
        check("уход с обрывка: пометка снята", "interrupted" not in storage.load(gid)["messages"][-1])
        # «Продолжить» на возвращённом обрывке — снова расчёт всего текста
        tc.post(f"/api/games/{gid}/swipe/0")
        with patched(tokens=["ишь старика."], state={"hp_change": -3}):
            sse(tc.post(f"/api/games/{gid}/continue"))
        g2 = storage.load(gid)
        last = g2["messages"][-1]
        check("продолжить возвращённый обрывок: текст склеен, пометки сняты",
              last["content"] == "Ты входишь в таверну и вид ишь старика."
              and "interrupted" not in last and "interrupted_swipes" not in last, str(last.get("interrupted_swipes")))
        check("продолжить возвращённый обрывок: состояние из всего текста",
              CALLS["state"] == [last["content"]] and g2["character"]["hp"] == 9, str(g2["character"]["hp"]))


def t_edit_clears_mark():
    with TestClient(m.app) as tc:
        g = _cut_game(tc)
        gid = g["id"]
        r = tc.patch(f"/api/games/{gid}/messages/2", json={"content": "Ты входишь в таверну и видишь пустой зал."})
        last = storage.load(gid)["messages"][-1]
        check("ручная правка обрывка снимает пометку",
              r.status_code == 200 and "interrupted" not in last and last.get("edited") is True, str(r.json())[:120])
        # правка показанного варианта не теряется при переключении вариантов туда-обратно
        with patched(tokens=["Ты остаёшься на морозе."]):
            tc.post(f"/api/games/{gid}/regenerate")
        tc.post(f"/api/games/{gid}/swipe/0")
        tc.patch(f"/api/games/{gid}/messages/2", json={"content": "Ты входишь в таверну (правка)."})
        tc.post(f"/api/games/{gid}/swipe/1")
        tc.post(f"/api/games/{gid}/swipe/0")
        last = storage.load(gid)["messages"][-1]
        check("правка обрывка-варианта переживает переключение вариантов",
              last["content"] == "Ты входишь в таверну (правка)." and "interrupted" not in last, str(last["content"]))


def t_export_marks():
    with TestClient(m.app) as tc:
        g = _cut_game(tc)
        gid = g["id"]
        md = tc.get(f"/api/games/{gid}/export").text
        html = tc.get(f"/api/games/{gid}/export/html").text
        check("экспорт Markdown: у оборванного сообщения «(оборван)»",
              "**📖 Мастер (оборван):**" in md and md.count("(оборван)") == 1, md[:300])
        check("экспорт HTML: у оборванного сообщения «(оборван)»",
              html.count("(оборван)") == 1 and "<p class='meta'>(оборван)</p>" in html)
        tc.patch(f"/api/games/{gid}/messages/2", json={"content": "Ты входишь в таверну и видишь пустой зал."})
        md, html = tc.get(f"/api/games/{gid}/export").text, tc.get(f"/api/games/{gid}/export/html").text
        check("экспорт без пометки, когда ответ доделан руками", "(оборван)" not in md and "(оборван)" not in html)


def t_rewind():
    with TestClient(m.app) as tc:
        g = _cut_game(tc)
        gid = g["id"]
        with patched(tokens=["ишь старика."], state={"hp_change": -4, "xp_award": 10, "inventory_add": ["Ключ"]}):
            tc.post(f"/api/games/{gid}/continue")
        g2 = storage.load(gid)
        check("откат: перед откатом эффекты применены", (g2["character"]["hp"], g2["xp"]) == (8, 10))
        r = tc.post(f"/api/games/{gid}/rewind/0")
        g3 = storage.load(gid)
        check("откат к прологу: оборванный ход и его эффекты сняты",
              r.status_code == 200 and len(g3["messages"]) == 1
              and (g3["character"]["hp"], g3["xp"], g3["character"].get("pending_loot", [])) == (12, 0, []),
              f"{len(g3['messages'])} {g3['character']['hp']} {g3['xp']}")


# ---------- сбои в нестандартных местах ----------
def t_settle_failure():
    """Ответ дописан целиком, но ход сломался в итогах: текст остаётся в сейве
    оборванным (эффекты применит «Продолжить»), задвоения не происходит."""
    g = _game()
    orig_apply = t._apply_state_changes

    def boom(game, state):
        raise RuntimeError("итоги сломались")

    t._apply_state_changes = boom
    try:
        with patched(tokens=["Полный рассказ.", " Вторая фраза."], state={"hp_change": -5, "xp_award": 10}):
            with TestClient(m.app) as tc:
                ev = _turn(tc, g["id"])
    finally:
        t._apply_state_changes = orig_apply
    g2 = storage.load(g["id"])
    msgs = g2["messages"]
    errs = errors_of(ev)
    check("сбой в итогах: рассказ сохранён целиком и один раз",
          [x["role"] for x in msgs] == ["assistant", "user", "assistant"]
          and msgs[2]["content"] == "Полный рассказ. Вторая фраза." and msgs[2].get("interrupted") is True,
          str([(x["role"], x["content"]) for x in msgs]))
    check("сбой в итогах: состояние не насчитано задвоенным", (g2["xp"], g2["character"]["hp"]) == (0, 12))
    check("сбой в итогах: ошибка с флагом interrupted",
          len(errs) == 1 and errs[0].get("interrupted") is True and "итоги сломались" in errs[0]["detail"])


def t_error_after_save():
    """Ход записан, сбой случился после (достижения): пометки нет, ход цел."""
    g = _game()
    orig_achv = t._check_achievements

    async def boom():
        raise RuntimeError("достижения сломались")

    t._check_achievements = boom
    try:
        with patched(tokens=["Полный рассказ."], state={"hp_change": -5, "xp_award": 10}):
            with TestClient(m.app) as tc:
                ev = _turn(tc, g["id"])
    finally:
        t._check_achievements = orig_achv
    g2 = storage.load(g["id"])
    errs = errors_of(ev)
    check("сбой после записи: ход цел и пометки нет",
          g2["messages"][-1]["content"] == "Полный рассказ." and "interrupted" not in g2["messages"][-1]
          and (g2["character"]["hp"], g2["xp"]) == (7, 10))
    check("сбой после записи: игроку ушло состояние и ошибка без interrupted",
          "state" in [e for e, _ in ev] and len(errs) == 1 and "interrupted" not in errs[0], str([e for e, _ in ev]))


def t_master_mode_cut():
    """Режим «вы ведёте»: сбой после реплики героя — сцена и реплика остаются,
    реплика помечена (продолжать её нельзя — править или перегенерировать)."""
    g = _game(master="human")
    orig = (t.pc_reply, t._apply_state_changes)

    async def pc(hero, recent, note=""):
        return "Вея вскидывает лук"

    def boom(game, state):
        raise RuntimeError("итоги сломались")

    t.pc_reply, t._apply_state_changes = pc, boom
    try:
        with patched(state={"hp_change": -1}), TestClient(m.app) as tc:
            ev = sse(tc.post(f"/api/games/{g['id']}/master-turn", json={"scene": "Дверь темницы отворяется."}))
    finally:
        t.pc_reply, t._apply_state_changes = orig
    msgs = storage.load(g["id"])["messages"]
    errs = errors_of(ev)
    check("мастер-режим: сцена и реплика героя в сейве, реплика помечена",
          [(x["role"], x.get("who")) for x in msgs][1:] == [("user", "Мастер"), ("assistant", "Вея")]
          and msgs[2].get("interrupted") is True and msgs[2]["content"] == "Вея вскидывает лук",
          str([(x["role"], x.get("who"), x.get("interrupted")) for x in msgs]))
    check("мастер-режим: ошибка с флагом interrupted",
          len(errs) == 1 and errs[0].get("interrupted") is True)
    check("мастер-режим: продолжать реплику героя по-прежнему нельзя",
          TestClient(m.app).post(f"/api/games/{g['id']}/continue").status_code == 400)


def t_mp_round_unchanged():
    """Мультиплеер не меняется: действия раунда остаются собранными, история цела."""
    g = _game()
    g["mp"] = {"invite_token": "a" * 12,
               "players": [{"player_id": "p1", "secret": "s" * 12, "name": "Ведущий",
                            "is_host": True, "hero": None, "joined_at": "1"}],
               "round": 1, "pending": [{"player_id": "p1", "action": "открываю дверь", "ts": "1"}]}
    storage.save(g)
    before = copy.deepcopy(storage.load(g["id"]))
    with patched(tokens=["Дверь "], exc=BREAK):
        res = asyncio.run(mp_mod._mp_resolve_round(g["id"]))
    g2 = storage.load(g["id"])
    check("мультиплеер: раунд с обрывом не решён", res.get("ok") is False, str(res))
    check("мультиплеер: раунд шёл через фейк (сентинель)", CALLS["stream"] == 1, str(CALLS["stream"]))
    check("мультиплеер: действия раунда остались собранными, история не изменилась", g2 == before)


def _long_game(n=23):
    g = _game()
    g["chapter_size"] = 50
    g["messages"] = [{"role": "user" if i % 2 else "assistant",
                      "content": f"Событие {i:03}", "ts": str(i)} for i in range(n)]
    storage.save(g)
    return g


def _round(g):
    g["mp"] = {"players": [{"player_id": "p1", "is_host": True, "name": "Ведущий", "secret": "host-key"},
                           {"player_id": "p2", "hero": {**_hero(), "name": "Кай"}, "name": "Гость"}],
               "pending": [{"player_id": "p1", "action": "стучу"}, {"player_id": "p2", "action": "жду"}],
               "round": 0}
    storage.save(g)
    return asyncio.run(mp_mod._mp_resolve_round(g["id"]))


def t_auto_memory():
    """Проверяем результат после настоящего перечитывания сейва, а не только в памяти."""
    tc = TestClient(m.app)
    chunks = []

    async def summarize(prev, chunk, hint):
        chunks.append(chunk)
        return "Первая сводка"

    with patch.object(t, "summarize_chunk", summarize), patched(tokens=["Рассказ."]):
        g = _long_game(22)
        _turn(tc, g["id"])
        check("ровно 22 сообщения: рано сжимать", not chunks)
        for route in ("turn", "regenerate", "continue", "mp"):
            chunks.clear()
            g = _long_game()
            gid = g["id"]
            if route == "mp":
                result = _round(g)
                ok = result.get("ok") is True
            else:
                events = _turn(tc, gid) if route == "turn" else sse(tc.post(f"/api/games/{gid}/{route}"))
                ok = bool(events) and events[-1][0] == "done"
            saved = storage.load(gid)
            marked = [i for i, msg in enumerate(saved["messages"]) if msg.get("archived")]
            check(f"{route}: сводка и ровно 15 отметок переживают запись", ok and
                  saved.get("chronicle") == "Первая сводка" and marked == list(range(15)), str(marked))
            if route == "mp":
                _round(saved)
            else:
                _turn(tc, gid)
            check(f"{route}: следующий ход не сжимает те же события", len(chunks) == 1, str(len(chunks)))

        chunks.clear()
        g = _long_game()
        called = []
        for i in range(1, 31):
            before = len(chunks)
            _turn(tc, g["id"], action=f"Шаг {i}")
            if len(chunks) != before:
                called.append(i)
        msgs = storage.load(g["id"])["messages"]
        sent = [line.split(": ", 1)[1] for chunk in chunks for line in chunk.splitlines()]
        check("30 ходов: четыре последовательные сводки без пропусков и повторов",
              called == [1, 9, 17, 25] and len(msgs) == 83 and len(sent) == 63
              and sent == [msg["content"] for msg in msgs if msg.get("archived")], str(called))

        chunks.clear()
        g = _long_game(45)
        for msg in g["messages"]:
            msg["content"] += "я" * 400
        storage.save(g)
        _turn(tc, g["id"])
        msgs = storage.load(g["id"])["messages"]
        sent = chunks[0].splitlines()
        check("длинная история: в архиве только переданные летописцу строки, остальные ещё в контексте",
              0 < len(sent) < 37 and len(chunks[0]) <= 6000 and
              [i for i, msg in enumerate(msgs) if msg.get("archived")] == list(range(len(sent)))
              and all(line.endswith(g["messages"][i]["content"][:400]) for i, line in enumerate(sent)))

    g = _long_game()
    gid = g["id"]
    with patch.object(t, "summarize_chunk", return_value=""), patched(tokens=["Рассказ."]):
        _turn(tc, gid)
    saved = storage.load(gid)
    check("пустая сводка: нет архивации", not saved.get("chronicle") and
          not any(msg.get("archived") for msg in saved["messages"]))

    def edit_first():
        fresh = storage.load(gid)
        fresh["messages"][0]["content"] = "Исправленное начало"
        storage.save(fresh)

    with patch.object(t, "summarize_chunk", summarize), patched(tokens=["Фраза"], during=edit_first):
        _turn(tc, gid)
    saved = storage.load(gid)
    check("правка сжимаемого текста: устаревшая сводка отброшена, правка в контексте",
          saved["messages"][0]["content"] == "Исправленное начало" and not saved.get("chronicle")
          and not any(msg.get("archived") for msg in saved["messages"]))

    g = _long_game()
    with patch.object(t, "summarize_chunk", summarize), patched(exc=NO_ANSWER):
        _turn(tc, g["id"])
    check("летописец ответил, мастер нет: преждевременной записи нет", storage.load(g["id"]) == g)
    with patch.object(t, "summarize_chunk", summarize), patched(tokens=["Полфразы"], exc=BREAK):
        _turn(tc, g["id"])
    saved = storage.load(g["id"])
    check("обрыв: вместе с фрагментом сохранены сводка и отметки", saved["messages"][-1].get("interrupted")
          and saved.get("chronicle") == "Первая сводка" and sum(bool(x.get("archived")) for x in saved["messages"]) == 15)


def t_live_edits():
    tc = TestClient(m.app)
    for route in ("turn", "continue", "master-turn", "mp", "settle", "cut"):
        g = _game(master="human" if route == "master-turn" else "ai")
        g["quests"] = [{"title": "Старый", "status": "active", "note": ""}]
        storage.save(g)
        gid = g["id"]

        def clear():
            headers = {"X-Mp-Secret": "host-key"} if route == "mp" else {}
            r = tc.put(f"/api/games/{gid}/quests", json={"quests": []}, headers=headers)
            assert r.status_code == 200 and r.json() == []

        async def late_edit(text):
            clear()
            return {**EMPTY, "quest_updates": [{"title": "Старый", "status": "done"}, {"title": "Новый"}]}

        async def reply(*args):
            clear()
            return "Вея кивает."

        with patched(tokens=["Дверь открыта."], exc=BREAK if route == "cut" else None,
                     during=clear if route != "settle" else None,
                     state={"npc_updates": [{"name": "Кай, маг"}, {"name": "Лариса, кузнец"}]}):
            if route == "mp":
                result = _round(g)
                ok = result.get("ok") is True
                check("раунд: герой гостя с ролью не стал НПС, кузнец записан",
                      [e["title"] for e in storage.load(gid)["lore"]] == ["Лариса"])
            else:
                if route == "master-turn":
                    with patch.object(t, "pc_reply", reply):
                        ev = sse(tc.post(f"/api/games/{gid}/master-turn", json={"scene": "Входи."}))
                elif route == "continue":
                    ev = sse(tc.post(f"/api/games/{gid}/continue"))
                elif route == "settle":
                    with patch.object(t, "extract_state", late_edit):
                        ev = _turn(tc, gid)
                else:
                    ev = _turn(tc, gid)
                ok = bool(ev) and ev[-1][0] == ("error" if route == "cut" else "done")
        saved = storage.load(gid)
        expected = ["Новый"] if route == "settle" else []
        check(f"{route}: удалённый последний квест не вернулся",
              ok and [q["title"] for q in saved["quests"]] == expected, str(saved["quests"]))
        if route != "continue":
            check(f"{route}: откат тоже не вернёт удалённый квест",
                  saved["messages"][-1].get("state_before", {}).get("quests") == [])


def t_swipe_edited_quests():
    """Из старого варианта нельзя взять награду, из новой правки нельзя потерять удаление."""
    tc = TestClient(m.app)
    g = _game()
    g["quests"] = [{"title": "Старый", "status": "active", "note": ""}]
    storage.save(g)
    with patched(tokens=["Первый вариант."], state={"quest_updates": [{"title": "Из первого"}]}):
        _turn(tc, g["id"])

    def clear_old():
        # Удалён «Старый», а «Из первого» игрок не трогал.
        tc.put(f"/api/games/{g['id']}/quests", json={"quests": [{"title": "Из первого"}]}).raise_for_status()

    with patched(tokens=["Второй вариант."], during=clear_old,
                 state={"quest_updates": [{"title": "Старый"}, {"title": "Из второго"}]}):
        ev = sse(tc.post(f"/api/games/{g['id']}/regenerate"))
    saved = storage.load(g["id"])
    check("смена варианта: ручное удаление сохранено, квест отвергнутого варианта не вернулся",
          ev[-1][0] == "done" and [q["title"] for q in saved["quests"]] == ["Из второго"]
          and saved["messages"][-1]["state_before"]["quests"] == [], str(saved["quests"]))


def t_mark_helpers():
    msg = {"content": "обрывок"}
    t._set_interrupted(msg, True)
    check("пометка: одиночное сообщение", msg.get("interrupted") is True and msg.get("interrupted_swipes") == [0])
    msg = {"content": "второй", "swipes": ["обрывок", "второй"], "swipe_id": 1}
    t._set_interrupted(msg, True)
    check("пометка: у сообщения с вариантами помечен текущий вариант", msg.get("interrupted_swipes") == [1])
    msg["swipe_id"] = 0
    t._set_interrupted(msg, False)
    check("пометка: снять с другого варианта — номер оборванного жив",
          "interrupted" not in msg and msg.get("interrupted_swipes") == [1])
    msg["swipe_id"] = 1
    t._set_interrupted(msg, False)
    check("пометка: снята с последнего — поля убраны", "interrupted" not in msg and "interrupted_swipes" not in msg)
    check("разделитель: посреди фразы — пробел, на точке — абзац",
          (t._cut_separator("…и вид"), t._cut_separator("конец."), t._cut_separator("«Стой")) == (" ", "\n\n", " "))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_cut_after_tokens()
        t_no_answer()
        t_cut_with_roll_and_companion()
        t_cut_merges_edits()
        t_client_disconnect()
        t_continue_cut()
        t_continue_cut_fails()
        t_continue_normal_fails()
        t_continue_no_tokens()
        t_continue_settle_failure()
        t_swipe_failure_keeps_answer()
        t_regen_cut_keeps_mark()
        t_edit_clears_mark()
        t_export_marks()
        t_rewind()
        t_settle_failure()
        t_error_after_save()
        t_master_mode_cut()
        t_mp_round_unchanged()
        t_auto_memory()
        t_live_edits()
        t_swipe_edited_quests()
        t_mark_helpers()
        check("тесты герметичны: ни одного настоящего вызова модели", LEAK["n"] == 0, str(LEAK["n"]))
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        config.config.auto_npc_portraits = _SNAP["auto_npc_portraits"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nСбой хода: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
