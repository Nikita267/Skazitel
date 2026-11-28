# -*- coding: utf-8 -*-
"""Находки с подтверждением: pending_loot вместо автоскладывания."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
import app.main as m  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    mark = "ok" if cond is True else "FAIL"
    print(f"[{mark}] {name}" + (f" · {extra}" if extra and cond is not True else ""))
    PASS, FAIL = PASS + (cond is True), FAIL + (cond is not True)


TMP = Path(tempfile.mkdtemp(prefix="sf_loot_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _game() -> dict:
    g = storage.new_game("Находки", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Гер", "race": "", "class": "", "appearance": "",
                      "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 20, "max_hp": 20, "inventory": [], "abilities": [],
                      "gold": 0, "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "assistant", "content": "первый ход", "ts": "1", "chapter": "c1"}]
    g["chapters"] = [{"id": "c1", "title": "Глава 1", "start": 0, "ts": 1}]
    return g


def t3_pending() -> None:
    g = _game()
    state = {"inventory_add": ["Ржавый ключ", "Мешок золота", "Ржавый ключ"],
             "inventory_remove": []}
    m._apply_state_changes(g, state)
    c = g["character"]
    check("loot: находки в pending, не в инвентаре",
          c.get("pending_loot") == ["Ржавый ключ", "Мешок золота"] and c["inventory"] == [])
    # повторное появление того же предмета не дублируется
    m._apply_state_changes(g, {"inventory_add": ["Ржавый ключ"], "inventory_remove": []})
    check("loot: дубликат не создаётся", c["pending_loot"] == ["Ржавый ключ", "Мешок золота"])
    # кап pending 10
    m._apply_state_changes(g, {"inventory_add": [f"предмет {i}" for i in range(15)],
                               "inventory_remove": []})
    check("loot: кап pending 10", len(c["pending_loot"]) == 10)


def t3_resolve() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    g["character"]["pending_loot"] = ["Ржавый ключ", "Мешок золота", "Свиток"]
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.post(f"/api/games/{g['id']}/loot/resolve",
                    json={"take": ["Ржавый ключ", "Свиток"], "drop": ["Мешок золота"]})
        check("resolve: 200", r.status_code == 200, r.text[:200])
        body = r.json()
        check("resolve: принято в инвентарь",
              body["inventory"] == ["Ржавый ключ", "Свиток"])
        check("resolve: отброшенное исчезло", body["pending_loot"] == [])
        # не упомянутое остаётся
        g1 = storage.load(g["id"])
        g1["character"]["pending_loot"] = ["Фляга", "Верёвка"]
        storage.save(g1)
        rt = tc.post(f"/api/games/{g['id']}/loot/resolve", json={"take": ["Фляга"]})
        check("resolve: неупомянутое ждёт", rt.json()["pending_loot"] == ["Верёвка"])
        # почти нет места (str=10 -> склад 10): 9 предметов, влезет только один
        g2 = storage.load(g["id"])
        g2["character"]["inventory"] = [f"х{i}" for i in range(9)]
        g2["character"]["pending_loot"] = ["Меч", "Щит"]
        storage.save(g2)
        r2 = tc.post(f"/api/games/{g['id']}/loot/resolve", json={"take": ["Меч", "Щит"]})
        body2 = r2.json()
        check("resolve: не влезающее остаётся в pending",
              "Меч" in body2["inventory"] and body2["pending_loot"] == ["Щит"]
              and body2.get("skipped") == ["Щит"], str(body2)[:200])


def t3_norm() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    m._apply_state_changes(g, {"inventory_add": ["   Клинок с длинным-длинным-длинным-длинным названием, которое не влезает в лимит   ", "", 42],
                               "inventory_remove": []})
    check("norm: strip+клэмп 60 при записи", g["character"]["pending_loot"]
          == ["Клинок с длинным-длинным-длинным-длинным названием, которое "]
          + ["42"])
    # дубль в инвентаре: повторное взятие не дублирует
    g["character"]["inventory"] = ["Зелье"]
    g["character"]["pending_loot"] = ["Зелье"]
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.post(f"/api/games/{g['id']}/loot/resolve", json={"take": ["Зелье"]})
        check("norm: дубль склада не размножается",
              r.json()["inventory"].count("Зелье") == 1 and r.json()["pending_loot"] == [])
    # снимание при полном складе больше не блокирует сетку
    g2 = _game()
    g2["character"]["inventory"] = [f"х{i}" for i in range(12)]
    g2["character"]["equipment"] = [{"name": "Меч", "stat": "str", "mod": 2}]
    storage.save(g2)
    with TestClient(app) as tc:
        r2 = tc.put(f"/api/games/{g2['id']}/equipment",
                    json={"inventory": [f"х{i}" for i in range(12)] + ["Меч"], "slots": []})
        check("equip: снятие при складе сверх капа — 200", r2.status_code == 200, r2.text[:200])


def main() -> int:
    try:
        t3_pending()
        t3_resolve()
        t3_norm()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nНаходки: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
