# -*- coding: utf-8 -*-
"""ИИ-игроки в слотах мультиплеера: создание, ростер, раунд."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
import app.main as m  # noqa: E402
import app.mp as mp   # noqa: E402 — MP-домен после расщепления

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    mark = "ok" if cond is True else "FAIL"
    print(f"[{mark}] {name}" + (f" · {extra}" if extra and cond is not True else ""))
    PASS, FAIL = PASS + (cond is True), FAIL + (cond is not True)


TMP = Path(tempfile.mkdtemp(prefix="sf_ai_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _hero(name: str = "Яса") -> dict:
    return {"name": name, "race": "эльф", "class": "лучник", "appearance": "",
            "personality": "молчалив", "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 5,
            "level": 1, "stat_points": 0}


def _mp_game() -> dict:
    g = storage.new_game("ИИ-слоты", "dark_fantasy", "", "classic", "normal")
    g["character"] = _hero("Вед")
    g["setting"] = {"name": "Мир", "description": ""}
    storage.save(g)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as tc:
        r = tc.post(f"/api/games/{g['id']}/mp/enable")
        tok = r.json()
    g = storage.load(g["id"])
    return g, tok["player"]["secret"]


def t1_create() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g, host_secret = _mp_game()
    with TestClient(app) as tc:
        # аноним/чужой секрет — 403
        r403 = tc.post(f"/api/games/{g['id']}/mp/ai", json={"secret": "nope", "hint": ""})
        check("ai: не-хосту 403", r403.status_code == 403)

        async def fake_gen(answers, setting):
            return _hero("Яса-ИИ")
        orig = mp.generate_character
        mp.generate_character = fake_gen
        try:
            r = tc.post(f"/api/games/{g['id']}/mp/ai", json={"secret": host_secret, "hint": "лучник"})
        finally:
            mp.generate_character = orig
        check("ai: хосту 200", r.status_code == 200, r.text[:200])
        body = r.json()
        check("ai: флаг ai в ответе", body.get("ai") is True)
        check("ai: секретов у ИИ нет", not body.get("secret"))
        g2 = storage.load(g["id"])
        ai = [p for p in g2["mp"]["players"] if p.get("ai")]
        check("ai: игрок в сейве с героем", len(ai) == 1 and ai[0]["hero"]["name"] == "Яса-ИИ")
        roster = mp._mp_roster_public(g2)
        check("ai: ростер несёт ai", any(p.get("ai") for p in roster))
        check("ai: ожидание не ждёт ИИ", mp._mp_waiting_names(g2) == ["Вед"])
        ai_row = next((p for p in roster if p.get("ai")), None)
        check("ai: в ростере готов без pending", bool(ai_row and ai_row["ready"] is True))
        # удалить ИИ может хост
        rrm = tc.post(f"/api/games/{g['id']}/mp/remove-ai",
                      json={"secret": host_secret, "player_id": ai[0]["player_id"]})
        check("ai: удаление хостом 200", rrm.status_code == 200 and rrm.json()["ok"] is True)
        # человека удалить нельзя
        host_id = next(p["player_id"] for p in storage.load(g["id"])["mp"]["players"])
        rbad = tc.post(f"/api/games/{g['id']}/mp/remove-ai",
                       json={"secret": host_secret, "player_id": host_id})
        check("ai: человека удалить 400", rbad.status_code == 400)
        # во время рассказа состав менять нельзя (409)
        mp._MP_RUNNING.add(g["id"])
        try:
            rb = tc.post(f"/api/games/{g['id']}/mp/ai", json={"secret": host_secret, "hint": ""})
            check("ai: во время рассказа 409", rb.status_code == 409)
        finally:
            mp._MP_RUNNING.discard(g["id"])


def t1_round() -> None:
    import asyncio
    g, host_secret = _mp_game()

    async def fake_gen(answers, setting):
        return _hero("Тири")
    orig_gen = mp.generate_character
    mp.generate_character = fake_gen
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as tc:
        tc.post(f"/api/games/{g['id']}/mp/ai", json={"secret": host_secret, "hint": ""})
    mp.generate_character = orig_gen
    g = storage.load(g["id"])
    g["mp"]["pending"] = [{"player_id": g["mp"]["players"][0]["player_id"],
                           "action": "иду к воротам", "ts": "1"}]
    storage.save(g)

    async def fake_ai_act(recent, hero):
        fake_ai_act.hero = hero.get("name")  # type: ignore[attr-defined]
        return "целясь из лука, прикрывает ведущего"
    async def fake_decide(history, action):
        return {"needs_check": False}
    async def fake_stream(history, **kw):
        yield "Мастер отвечает."
    async def fake_state(narrative):
        return {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [],
                "inventory_remove": [], "quest_updates": [], "npc_updates": [],
                "scene_en": "", "locations": [], "items": []}
    orig = (mp.ai_player_action, mp.decide_check, mp.llm.chat_stream, mp.extract_state)
    mp.ai_player_action, mp.decide_check = fake_ai_act, fake_decide
    mp.llm.chat_stream, mp.extract_state = fake_stream, fake_state
    try:
        res = asyncio.run(mp._mp_resolve_round(g["id"]))
    finally:
        mp.ai_player_action, mp.decide_check, mp.llm.chat_stream, mp.extract_state = orig
    check("round: раунд решён", res.get("ok") is True, str(res)[:200])
    g2 = storage.load(g["id"])
    ai_msg = [x for x in g2["messages"] if x.get("who") == "Тири"]
    check("round: действие ИИ в истории с who", len(ai_msg) == 1 and "прикрывает" in ai_msg[0]["content"])
    check("round: ИИ виден в промпте мастера", fake_ai_act.hero == "Тири")  # type: ignore[attr-defined]


def main() -> int:
    try:
        t1_create()
        t1_round()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nИИ-игроки: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
