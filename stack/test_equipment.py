# -*- coding: utf-8 -*-
"""Снаряжение: сетка слотов с бонусами к броскам, атомарный PUT со складом."""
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


TMP = Path(tempfile.mkdtemp(prefix="sf_equip_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _game(level: int = 1, str_: int = 10) -> dict:
    g = storage.new_game("Снаряжение", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Гер", "race": "", "class": "", "appearance": "",
                      "personality": "",
                      "stats": {"str": str_, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
                      "hp": 20, "max_hp": 20, "inventory": [], "abilities": [],
                      "gold": 0, "level": level, "stat_points": 0}
    return g


def t2_bonus() -> None:
    from app.gm import modifier
    g = _game()
    check("bonus: без снаряжения 0", m._equip_bonus(g["character"], "str") == 0)
    g["character"]["equipment"] = [{"name": "Меч", "stat": "str", "mod": 2},
                                   {"name": "Плащ", "stat": "dex", "mod": 1}]
    check("bonus: сила +2", m._equip_bonus(g["character"], "str") == 2)
    check("bonus: ловкость +1", m._equip_bonus(g["character"], "dex") == 1)
    check("bonus: чужая характеристика 0", m._equip_bonus(g["character"], "int") == 0)
    check("bonus: слотов открыто на 1 уровне 3", m._equip_slots(1) == 3)
    check("bonus: слотов на 6+ уровнях кап 6", m._equip_slots(9) == 6)
    check("bonus: вместимость склада 10+mod(str)",
          m._inventory_cap({"stats": {"str": 16}}) == 13
          and m._inventory_cap({"stats": {"str": 8}}) == 10)


def t2_prompt() -> None:
    from app.gm import build_system_prompt
    g = _game()
    g["character"]["equipment"] = [{"name": "Меч зари", "stat": "str", "mod": 2}]
    sysp = build_system_prompt(g)
    check("промпт: снаряжение в листе", "Снаряжение (активное" in sysp and "Меч зари" in sysp)


def t2_api() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game(level=1)
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.put(f"/api/games/{g['id']}/equipment",
                   json={"inventory": ["зелье"],
                         "slots": [{"name": "Меч", "stat": "str", "mod": 2},
                                   {"name": "Щит", "stat": "con", "mod": 1},
                                   {"name": "Плащ", "stat": "dex", "mod": 1}]})
        check("equip: PUT 200", r.status_code == 200, r.text[:200])
        g2 = storage.load(g["id"])
        check("equip: списки атомарно записаны",
              g2["character"]["inventory"] == ["зелье"] and len(g2["character"]["equipment"]) == 3)
        # четвёртый слот на 1 уровне — 400
        r4 = tc.put(f"/api/games/{g['id']}/equipment",
                    json={"inventory": ["зелье"],
                          "slots": [{"name": "a", "stat": "str", "mod": 1},
                                    {"name": "b", "stat": "str", "mod": 1},
                                    {"name": "c", "stat": "str", "mod": 1},
                                    {"name": "d", "stat": "str", "mod": 1}]})
        check("equip: слотов больше открытых — 400", r4.status_code == 400)
        # mod клэмпится ±3, чужой stat — 400
        rc = tc.put(f"/api/games/{g['id']}/equipment",
                    json={"inventory": [],
                          "slots": [{"name": "Перчатки", "stat": "str", "mod": 9}]})
        check("equip: mod клэмп 3", rc.status_code == 200 and rc.json()["equipment"][0]["mod"] == 3)
        rb = tc.put(f"/api/games/{g['id']}/equipment",
                    json={"inventory": [],
                          "slots": [{"name": "Х", "stat": "power", "mod": 1}]})
        check("equip: чужой stat — 400", rb.status_code == 400)
        # склад может быть больше капа (наследие старых сейвов/редактора):
        # кап действует только на взятие находок — сетка не окирпичивается
        big = [f"предмет {i}" for i in range(12)]
        ri = tc.put(f"/api/games/{g['id']}/equipment", json={"inventory": big, "slots": []})
        check("equip: склад сверх капа допускается (кап — только в loot)", ri.status_code == 200)


def t2_rollback() -> None:
    import copy
    g = _game()
    snap_char = copy.deepcopy(g["character"])   # как _state_snapshot: полная копия
    snap_char["inventory"] = ["x"]
    snap_char["equipment"] = []
    g["character"]["equipment"] = [{"name": "Меч", "stat": "str", "mod": 2}]
    msg = {"role": "assistant", "content": "ход",
           "state_before": {"xp": 0, "character": snap_char, "quests": []}}
    m._rollback_state(g, msg)
    check("откат: снаряжение вернулось по снапшоту",
          g["character"].get("equipment") == [] and g["character"]["inventory"] == ["x"])


def main() -> int:
    try:
        t2_bonus()
        t2_prompt()
        t2_api()
        t2_rollback()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nСнаряжение: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
