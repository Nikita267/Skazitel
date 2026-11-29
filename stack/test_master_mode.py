# -*- coding: utf-8 -*-
"""Режим «человек — мастер»: ход сценой, реакция ИИ-героя, состояние."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
import app.main as m  # noqa: E402
import app.turn as t   # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    mark = "ok" if cond is True else "FAIL"
    print(f"[{mark}] {name}" + (f" · {extra}" if extra and cond is not True else ""))
    PASS, FAIL = PASS + (cond is True), FAIL + (cond is not True)


TMP = Path(tempfile.mkdtemp(prefix="sf_master_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _hero(name: str = "Яса") -> dict:
    return {"name": name, "race": "эльф", "class": "лучник", "appearance": "",
            "personality": "молчалив",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 5,
            "level": 1, "stat_points": 0}


def _game(master: str = "human") -> dict:
    g = storage.new_game("Веду сам", "dark_fantasy", "", "classic", "normal")
    g["master_mode"] = master
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = _hero()
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    g["chapters"] = [{"id": "c1", "title": "Глава 1", "start": 0, "ts": 1}]
    return g


def t_create() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as tc:
        r = tc.post("/api/games", json={"setting_key": "dark_fantasy", "title": "Тест",
                                        "master": "human"})
        check("create: 200", r.status_code == 200, r.text[:200])
        check("create: master_mode=human", r.json().get("master_mode") == "human")
        r2 = tc.post("/api/games", json={"setting_key": "dark_fantasy", "title": "Тест2"})
        check("create: дефолт ai", r2.json().get("master_mode") == "ai")
        r3 = tc.post("/api/games", json={"setting_key": "dark_fantasy", "master": "alien"})
        check("create: мусорный master -> ai", r3.json().get("master_mode") == "ai")


def t_master_turn() -> None:
    import asyncio
    g = _game()
    storage.save(g)

    async def fake_pc(hero, recent, note=""):
        fake_pc.hero = hero.get("name")  # type: ignore[attr-defined]
        return "Яса вскидывает лук и целится в дверь"
    async def fake_stream(history, **kw):
        yield "ok"
    async def fake_state(narrative):
        return {"hp_change": -3, "gold_change": 0, "xp_award": 10,
                "inventory_add": ["Ржавый ключ"], "inventory_remove": [],
                "quest_updates": [], "npc_updates": [], "scene_en": "",
                "locations": [], "items": []}
    async def fake_choices(*a, **kw):
        return []
    orig = (t.pc_reply, m.llm.chat_stream, t.extract_state, t.generate_choices)
    t.pc_reply, m.llm.chat_stream = fake_pc, fake_stream
    t.extract_state, t.generate_choices = fake_state, fake_choices
    try:
        events = []
        import json as _json
        from fastapi.testclient import TestClient
        from app.main import app
        with TestClient(app) as tc:
            with tc.stream("POST", f"/api/games/{g['id']}/master-turn",
                           json={"scene": "Дверь темницы со скрипом отворяется."}) as resp:
                check("turn: 200", resp.status_code == 200)
                for line in resp.iter_lines():
                    if line.startswith("event: "):
                        events.append(line[7:])
                    elif line.startswith("data: ") and '"phase"' in line:
                        try:
                            events.append(_json.loads(line[6:]).get("phase", ""))
                        except Exception:
                            pass
    finally:
        t.pc_reply, m.llm.chat_stream, t.extract_state, t.generate_choices = orig
    g2 = storage.load(g["id"])
    msgs = g2["messages"]
    check("turn: сцена в истории с who=Мастер",
          any(x.get("who") == "Мастер" and "темницы" in x["content"] for x in msgs))
    check("turn: реакция героя assistant с who",
          any(x.get("role") == "assistant" and x.get("who") == "Яса"
              and "лук" in x["content"] for x in msgs))
    check("turn: состояние применено", g2["character"]["hp"] == 17
          and g2["character"]["pending_loot"] == ["Ржавый ключ"] and g2["xp"] == 10)
    check("turn: фазы и реплика героя в SSE",
          "master" in events and "hero" in events and "settle" in events,
          str(events))


def _client():
    from fastapi.testclient import TestClient
    from app.main import app
    return TestClient(app)


def t_guards() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.post(f"/api/games/{g['id']}/turn", json={"action": "иду"})
        check("guard: одиночный /turn в human-режиме — 400",
              r.status_code == 400, r.text[:200])
    g_ai = _game("ai")
    storage.save(g_ai)
    with TestClient(app) as tc:
        r2 = tc.post(f"/api/games/{g_ai['id']}/master-turn", json={"scene": "сцена"})
        check("guard: master-turn в ai-режиме — 400", r2.status_code == 400)
    # мультиплеер в human-режиме: mp_enable теперь запрещён, состав пишем руками
    g3 = _game()
    g3["mp"] = {"invite_token": "x" * 12, "players": [], "round": 0, "pending": []}
    storage.save(g3)
    with TestClient(app) as tc:
        r3 = tc.post(f"/api/games/{g3['id']}/master-turn", json={"scene": "сцена"})
        check("guard: master-turn в мультиплеере — 400", r3.status_code == 400)


def t_prompt_role() -> None:
    from app.prompts import ROLES, get_parts
    check("роль pc_reply в реестре", "pc_reply" in ROLES)
    msgs = __import__("app.gm", fromlist=["pc_reply_messages"]).pc_reply_messages(_hero(), "сейчас")
    check("сборщик: роль героя в промпте", "Яса" in msgs[1]["content"])


def t_swipe_regen() -> None:
    import asyncio
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    g["messages"].append({"role": "user", "content": "сцена", "ts": "1", "who": "Мастер"})
    g["messages"].append({"role": "assistant", "content": "старая реплика", "ts": "1",
                          "who": "Яса", "swipes": ["старая реплика"], "swipe_id": 0,
                          "state_before": {"xp": 0, "character": None, "quests": []}})
    storage.save(g)

    async def fake_pc(hero, recent, note=""):
        return "новая реплика героя"
    async def fake_state(narrative):
        return {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [],
                "inventory_remove": [], "quest_updates": [], "npc_updates": [],
                "scene_en": "", "locations": [], "items": []}
    orig = (t.pc_reply, t.extract_state)
    t.pc_reply, t.extract_state = fake_pc, fake_state
    try:
        with TestClient(app) as tc:
            r = tc.post(f"/api/games/{g['id']}/regenerate")
            check("regen: 200 в human-режиме", r.status_code == 200, r.text[:200])
    finally:
        t.pc_reply, t.extract_state = orig
    g2 = storage.load(g["id"])
    last = g2["messages"][-1]
    check("regen: старая реплика ушла в варианты",
          last["content"] == "новая реплика героя" and "старая реплика" in last.get("swipes", []))


def t_fresh_merge() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    g["character"]["pending_loot"] = ["Зелье"]
    storage.save(g)

    async def fake_pc(hero, recent, note=""):
        # пока герой «думает», игрок разбирает находку и правит квесты
        with TestClient(app) as tc2:
            tc2.post(f"/api/games/{g['id']}/loot/resolve", json={"take": ["Зелье"]})
            tc2.put(f"/api/games/{g['id']}/quests",
                    json={"quests": [{"title": "Найти выход", "status": "active", "note": ""}]})
        return "герой решает осмотреть дверь"
    async def fake_state(narrative):
        return {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [],
                "inventory_remove": [], "quest_updates": [], "npc_updates": [],
                "scene_en": "", "locations": [], "items": []}
    orig = (t.pc_reply, t.extract_state)
    t.pc_reply, t.extract_state = fake_pc, fake_state
    try:
        with TestClient(app) as tc:
            r = tc.post(f"/api/games/{g['id']}/master-turn", json={"scene": "сцена"})
            check("merge: ход прошёл", r.status_code == 200, r.text[:120])
    finally:
        t.pc_reply, t.extract_state = orig
    g2 = storage.load(g["id"])
    check("merge: находка не вернулась в pending",
          g2["character"]["pending_loot"] == [] and "Зелье" in g2["character"]["inventory"])
    check("merge: правка квестов жива",
          any(q["title"] == "Найти выход" for q in g2["quests"]))


def t_continue_guard() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    g["messages"].append({"role": "assistant", "content": "реплика", "ts": "1", "who": "Яса"})
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.post(f"/api/games/{g['id']}/continue")
        check("continue: в human-режиме 400", r.status_code == 400)
        r2 = tc.post(f"/api/games/{g['id']}/mp/enable")
        check("mp_enable: в human-режиме 400", r2.status_code == 400)


def main() -> int:
    try:
        t_create()
        t_master_turn()
        t_guards()
        t_swipe_regen()
        t_fresh_merge()
        t_continue_guard()
        t_prompt_role()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nЧеловек-мастер: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
