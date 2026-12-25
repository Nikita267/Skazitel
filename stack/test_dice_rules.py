# -*- coding: utf-8 -*-
"""Кубики: преимущество и помеха, критические 20 и 1 как включаемое правило.

Преимущество и помеха — два d20, берём старший или младший: у ручного броска (панель
кубиков) и у проверки, где их назначает судья по обстоятельствам. Правило
критических включается на партию: натуральная 20 — автоматический успех,
натуральная 1 — автоматический провал.
Запуск: python stack/test_dice_rules.py (движок не нужен)."""
from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

from app import config, gm, storage  # noqa: E402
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


# изоляция до первого обращения к сейвам: партии пишутся во временный каталог,
# вызовы модели подменяются в обоих доменах конвейера (turn и mp держат свои ссылки)
TMP = Path(tempfile.mkdtemp(prefix="sf_dice_"))
config.config.saves_dir = TMP
config.config.auto_npc_portraits = False   # фоновые портреты набору не нужны

EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}
LEAK = {"n": 0}                      # настоящие вызовы модели (мимо фейков)
_real_randint = random.randint


@contextmanager
def forced(*values: int):
    """Кубик d20 падает как задано: по значению на каждый бросок randint(1, 20)."""
    queue = list(values)

    def fake(a: int, b: int, *args):
        if (a, b) != (1, 20) or not queue:
            return _real_randint(a, b, *args)
        return queue.pop(0)

    random.randint = fake
    try:
        yield
    finally:
        random.randint = _real_randint


@contextmanager
def patched(*, tokens=(), judge=None):
    """Подменить вызовы модели: стрим мастера, судья, экстрактор состояния,
    спутник и варианты — в обоих доменах конвейера. Набор герметичен без движка
    и без сети; вызов мимо фейков считается и падает."""
    async def stream(history, **kw):
        for tok in tokens:
            yield tok

    async def decide(history, action):
        return {"needs_check": False} if judge is None else dict(judge)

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
    m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state = stream, leak, decide, extract
    t.companion_action, t.generate_choices = companion, choices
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


def _hero() -> dict:
    return {"name": "Вея", "race": "человек", "class": "следопыт", "appearance": "", "personality": "",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": 15, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5, "level": 1, "stat_points": 0}


def _game(**extra) -> dict:
    g = storage.new_game("Кубики", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = _hero()
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    g.update(extra)
    storage.save(g)
    return g


def _roll_events(resp) -> list[dict]:
    return [d for e, d in sse(resp) if e == "roll"]


def t_roll_d20() -> None:
    with forced(14):
        r = t._roll_d20(2)
    check("обычный бросок: один кубик, без пометок",
          r == {"die": 14, "modifier": 2, "total": 16, "mode": "", "dice": [14], "crit": ""}, str(r))
    with forced(20):
        r = t._roll_d20(0)
    check("правило выключено: натуральная 20 — не критическая", r["crit"] == "", str(r))
    with forced(7, 14):
        r = t._roll_d20(2, "advantage")
    check("преимущество: два кубика, взят старший",
          r["die"] == 14 and r["dice"] == [14, 7] and r["total"] == 16 and r["mode"] == "advantage", str(r))
    with forced(11, 3):
        r = t._roll_d20(2, "disadvantage")
    check("помеха: два кубика, взят младший",
          r["die"] == 3 and r["dice"] == [11, 3] and r["total"] == 5 and r["mode"] == "disadvantage", str(r))
    with forced(5):
        r = t._roll_d20(0, "lucky")
    check("незнакомый режим — обычный бросок", r["die"] == 5 and r["mode"] == "" and r["dice"] == [5], str(r))
    with forced(20):
        nat20 = t._roll_d20(0, crit=True)
    with forced(1):
        nat1 = t._roll_d20(0, crit=True)
    with forced(10):
        plain = t._roll_d20(0, crit=True)
    with forced(3, 20):
        adv = t._roll_d20(0, "advantage", crit=True)
    with forced(1, 15):
        dis = t._roll_d20(0, "disadvantage", crit=True)
    check("правило включено: натуральная 20 — критический успех, 1 — критический провал, прочее — как обычно",
          nat20["crit"] == "success" and nat1["crit"] == "fail" and plain["crit"] == "", str((nat20, nat1, plain)))
    check("два кубика: 20 хотя бы на одном — критический успех, 1 хотя бы на одном — критический провал",
          adv["crit"] == "success" and dis["crit"] == "fail", str((adv, dis)))


def t_roll_info() -> None:
    st = gm.STAT_RU["dex"]
    with forced(14):
        info, text = t._roll_info("dex", {"dc": 12, "reason": ""}, t._roll_d20(2))
    check("обычная проверка: текст такой же, как был до этого пункта",
          text == f"[БРОСОК: {st}, сложность 12. На кубике 14 +2 = 16 — УСПЕХ]", text)
    check("обычная проверка: сведения для клиента дополнены режимом, кубиками и критом",
          info["success"] is True and info["mode"] == "" and info["dice"] == [14] and info["crit"] == ""
          and info["die"] == 14 and info["total"] == 16 and info["dc"] == 12 and info["stat_key"] == "dex", str(info))
    with forced(7, 14):
        _, text = t._roll_info("dex", {"dc": 12, "reason": ""}, t._roll_d20(2, "advantage"))
    check("преимущество: в тексте оба кубика и взятый",
          text == f"[БРОСОК: {st}, сложность 12, с преимуществом. На кубиках 14 и 7, берём 14 +2 = 16 — УСПЕХ]", text)
    with forced(11, 3):
        _, text = t._roll_info("dex", {"dc": 12, "reason": ""}, t._roll_d20(2, "disadvantage"))
    check("помеха: в тексте оба кубика и взятый",
          text == f"[БРОСОК: {st}, сложность 12, с помехой. На кубиках 11 и 3, берём 3 +2 = 5 — ПРОВАЛ]", text)
    with forced(14):
        _, text = t._roll_info("dex", {"dc": 20, "reason": ""}, t._roll_d20(-1))
    check("отрицательный модификатор пишется как раньше", text == f"[БРОСОК: {st}, сложность 20. На кубике 14 -1 = 13 — ПРОВАЛ]", text)
    with forced(20):
        info, text = t._roll_info("dex", {"dc": 30, "reason": ""}, t._roll_d20(0, crit=True))
    check("критический успех: натуральная 20 проходит любую сложность",
          info["success"] is True and info["crit"] == "success"
          and text == f"[БРОСОК: {st}, сложность 30. На кубике 20 +0 = 20 — КРИТИЧЕСКИЙ УСПЕХ (натуральная 20)]", text)
    with forced(1):
        info, text = t._roll_info("dex", {"dc": 5, "reason": ""}, t._roll_d20(10, crit=True))
    check("критический провал: натуральная 1 не спасается модификатором",
          info["success"] is False and info["crit"] == "fail"
          and text == f"[БРОСОК: {st}, сложность 5. На кубике 1 +10 = 11 — КРИТИЧЕСКИЙ ПРОВАЛ (натуральная 1)]", text)
    with forced(20):
        info, text = t._roll_info("dex", {"dc": 30, "reason": ""}, t._roll_d20(0))
    check("правило выключено: натуральная 20 против сложности 30 — по сумме, как раньше",
          info["success"] is False and text.endswith("= 20 — ПРОВАЛ]"), text)
    g = _game(dice_crit=True)
    with forced(4, 20):
        info, text = t._check_roll(g, {"stat": "dex", "dc": 15, "reason": "", "mode": "advantage"})
    check("проверка партии: преимущество из решения судьи и правило партии применены вместе",
          info["mode"] == "advantage" and info["dice"] == [20, 4] and info["crit"] == "success" and info["success"] is True
          and "КРИТИЧЕСКИЙ УСПЕХ" in text, str((info, text)))


def t_decide() -> None:
    answers = [{"needs_check": True, "stat": "str", "dc": 15, "reason": "риск", "mode": "disadvantage"},
               {"needs_check": True, "stat": "dex", "dc": 12, "reason": "", "mode": "lucky"},
               {"needs_check": True, "stat": "dex", "dc": 12, "reason": ""}]
    real = m.llm.chat_json
    out: list[dict] = []

    async def fake_json(messages, **kw):
        return answers[len(out)]

    m.llm.chat_json = fake_json
    try:
        for _ in answers:
            out.append(asyncio.run(gm.decide_check([], "прыгнуть через пропасть")))
    finally:
        m.llm.chat_json = real
    check("судья: помеха из его решения проходит в проверку",
          out[0].get("mode") == "disadvantage" and out[0]["stat"] == "str" and out[0]["dc"] == 15, str(out[0]))
    check("судья: незнакомое значение режима и отсутствие поля — обычный бросок",
          out[1].get("mode") == "" and out[2].get("mode") == "", str(out[1:]))
    msgs = gm.check_decision_messages([], "действие")
    check("промпт судьи просит решить преимущество или помеху по обстоятельствам",
          any(x["role"] == "system" and '"mode"' in x["content"] and "advantage" in x["content"]
              and "disadvantage" in x["content"] for x in msgs), str(msgs)[:300])


def t_manual_dice(tc: TestClient) -> None:
    g = _game()
    url = f"/api/games/{g['id']}/dice"
    r = tc.post(url, json={"expr": "2d6+3"}).json()
    check("ручной бросок без режима отвечает прежним набором полей",
          set(r) == {"expr", "rolls", "mod", "total"} and len(r["rolls"]) == 2, str(r))
    with forced(7, 14):
        r = tc.post(url, json={"expr": "1d20", "mode": "advantage"}).json()
    check("ручной бросок с преимуществом: два кубика, взят старший",
          r["dice"] == [14, 7] and r["rolls"] == [14] and r["total"] == 14 and r["mode"] == "advantage", str(r))
    with forced(11, 3):
        r = tc.post(url, json={"expr": "1d20+3", "mode": "disadvantage"}).json()
    check("ручной бросок с помехой и модификатором", r["dice"] == [11, 3] and r["rolls"] == [3] and r["total"] == 6, str(r))
    check("преимущество имеет смысл только для d20",
          tc.post(url, json={"expr": "2d6", "mode": "advantage"}).status_code == 400)
    check("незнакомый режим отклоняется", tc.post(url, json={"expr": "1d20", "mode": "lucky"}).status_code == 400)
    check("неверный формат выражения отклоняется, как раньше", tc.post(url, json={"expr": "абракадабра"}).status_code == 400)


def t_rule_endpoint(tc: TestClient) -> None:
    g = _game()
    check("в новой партии правило выключено (поля нет)", "dice_crit" not in storage.new_game("Новая", "dark_fantasy"))
    url = f"/api/games/{g['id']}/dice"
    r = tc.put(url, json={"crit": True})
    check("правило включается на партию", r.status_code == 200 and r.json() == {"crit": True}, f"{r.status_code} {r.text[:100]}")
    check("правило хранится в сейве и приходит с партией",
          storage.load(g["id"])["dice_crit"] is True and tc.get(f"/api/games/{g['id']}").json()["dice_crit"] is True)
    r = tc.put(url, json={"crit": False})
    check("правило выключается обратно", r.json() == {"crit": False} and storage.load(g["id"])["dice_crit"] is False, r.text[:100])
    check("неизвестная партия — 404", tc.put("/api/games/000000000000/dice", json={"crit": True}).status_code == 404)


def t_pipeline_single(tc: TestClient) -> None:
    judge = {"needs_check": True, "stat": "dex", "dc": 30, "reason": "", "mode": "advantage"}
    g = _game(dice_crit=True)
    with patched(tokens=["Ты перелетаешь пропасть."], judge=judge), forced(3, 20):
        rolls = _roll_events(tc.post(f"/api/games/{g['id']}/turn", json={"action": "прыгнуть через пропасть"}))
    saved = [x for x in storage.load(g["id"])["messages"] if x["role"] == "system_roll"]
    check("ход: событие броска несёт преимущество, оба кубика и критический успех",
          len(rolls) == 1 and rolls[0]["mode"] == "advantage" and rolls[0]["dice"] == [20, 3]
          and rolls[0]["crit"] == "success" and rolls[0]["success"] is True, str(rolls)[:300])
    check("ход: в сейв легло сообщение броска с теми же сведениями и текстом критического успеха",
          len(saved) == 1 and saved[0]["roll"] == rolls[0] and "КРИТИЧЕСКИЙ УСПЕХ" in saved[0]["content"], str(saved)[:300])
    roll_lines = [x["content"] for x in t._history(storage.load(g["id"])) if x["role"] == "user" and "БРОСОК" in x["content"]]
    check("история для моделей: маркер броска один, а не «[БРОСОК: [БРОСОК: …]]»",
          len(roll_lines) == 1 and roll_lines[0].startswith("[БРОСОК: ") and roll_lines[0].count("БРОСОК") == 1,
          str(roll_lines)[:240])
    g = _game()
    with patched(tokens=["Ты срываешься вниз."], judge=judge), forced(3, 20):
        rolls = _roll_events(tc.post(f"/api/games/{g['id']}/turn", json={"action": "прыгнуть через пропасть"}))
    check("ход: правило выключено — та же 20 против сложности 30 остаётся провалом по сумме",
          len(rolls) == 1 and rolls[0]["crit"] == "" and rolls[0]["success"] is False and rolls[0]["mode"] == "advantage",
          str(rolls)[:300])


def t_pipeline_mp() -> None:
    g = _game()
    g["mp"] = {"invite_token": "a" * 12,
               "players": [{"player_id": "p1", "secret": "s" * 12, "name": "Ведущий",
                            "is_host": True, "hero": None, "joined_at": "1"}],
               "round": 1, "pending": [{"player_id": "p1", "action": "прыгнуть через пропасть", "ts": "1"}]}
    storage.save(g)
    judge = {"needs_check": True, "stat": "dex", "dc": 12, "reason": "", "mode": "disadvantage"}
    with patched(tokens=["Ты срываешься вниз."], judge=judge), forced(11, 3):
        res = asyncio.run(mp_mod._mp_resolve_round(g["id"]))
    saved = [x for x in storage.load(g["id"])["messages"] if x["role"] == "system_roll"]
    check("мультиплеер: раунд решён", res.get("ok") is True, str(res))
    check("мультиплеер: помеха из решения судьи — два кубика, взят младший",
          len(saved) == 1 and saved[0]["roll"]["mode"] == "disadvantage" and saved[0]["roll"]["dice"] == [11, 3]
          and saved[0]["roll"]["die"] == 3 and saved[0]["roll"]["success"] is False, str(saved)[:300])
    check("мультиплеер: текст броска — с помехой",
          len(saved) == 1 and "с помехой. На кубиках 11 и 3, берём 3" in saved[0]["content"], str(saved)[:300])


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    tc = TestClient(m.app)   # без контекста: lifespan и примиритель движка не поднимаются
    try:
        t_roll_d20()
        t_roll_info()
        t_decide()
        t_manual_dice(tc)
        t_rule_endpoint(tc)
        t_pipeline_single(tc)
        t_pipeline_mp()
        check("настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКубики: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
