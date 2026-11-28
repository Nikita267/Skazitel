# -*- coding: utf-8 -*-
"""Стоп-темы: хранение, клэмпы, промпт, шаблоны."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
from app.gm import build_system_prompt  # noqa: E402
from app.templates import template_by_id  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    mark = "ok" if cond is True else "FAIL"
    print(f"[{mark}] {name}" + (f" · {extra}" if extra and cond is not True else ""))
    PASS, FAIL = PASS + (cond is True), FAIL + (cond is not True)


TMP = Path(tempfile.mkdtemp(prefix="sf_taboos_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _game() -> dict:
    g = storage.new_game("Табу", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Гер", "race": "", "class": "", "appearance": "",
                      "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 0,
                      "level": 1, "stat_points": 0}
    return g


def t7_prompt() -> None:
    g = _game()
    check("промпт: без табу секции нет", "ИЗБЕГАТЬ" not in build_system_prompt(g))
    g["taboos"] = [{"id": "t1", "title": "Сюжет", "items": ["межвременные линии", "культисты"]}]
    sysp = build_system_prompt(g)
    check("промпт: секция ИЗБЕГАТЬ есть", "ИЗБЕГАТЬ В СЮЖЕТЕ" in sysp)
    check("промпт: элементы перечислены", "межвременные линии" in sysp and "культисты" in sysp)


def t7_api() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _game()
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.put(f"/api/games/{g['id']}/taboos",
                   json={"taboos": [{"title": "Темы", "items": ["политика", ""]}]})
        check("taboos: PUT 200", r.status_code == 200, r.text[:200])
        body = r.json()
        check("taboos: пустые строки отсеяны", body[0]["items"] == ["политика"])
        check("taboos: id присвоен", len(body[0]["id"]) == 8)
        big = [{"title": f"g{i}", "items": [f"x{i}"] * 25} for i in range(8)]
        r2 = tc.put(f"/api/games/{g['id']}/taboos", json={"taboos": big})
        check("taboos: клэмп групп 6", len(r2.json()) == 6)
        check("taboos: клэмп строк 20", len(r2.json()[0]["items"]) == 20)


def t7_templates() -> None:
    tpl = template_by_id("last_light")
    check("шаблон: last_light несёт табу", bool(tpl.get("taboos")))


def main() -> int:
    try:
        t7_prompt()
        t7_api()
        t7_templates()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nСтоп-темы: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
