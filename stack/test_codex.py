# -*- coding: utf-8 -*-
"""Кодекс: локации и предметы из состояния хода, CRUD, вливание в промпт."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
from app.main import _apply_codex, _history  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    mark = "ok" if cond is True else "FAIL"
    print(f"[{mark}] {name}" + (f" · {extra}" if extra and cond is not True else ""))
    PASS, FAIL = PASS + (cond is True), FAIL + (cond is not True)


TMP = Path(tempfile.mkdtemp(prefix="sf_codex_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _game() -> dict:
    g = storage.new_game("Кодекс", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Гер", "race": "", "class": "", "appearance": "",
                      "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 0,
                      "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "user", "content": "Иду в Таверну «Ржавый якорь»", "ts": "1"},
                     {"role": "assistant", "content": "Таверна «Ржавый якорь» встречает теплом. Бармен протирает кружку.", "ts": "1", "chapter": "c1"}]
    g["chapters"] = [{"id": "c1", "title": "Глава 1", "start": 1, "ts": 1}]
    return g


def t5_apply() -> None:
    g = _game()
    state = {"locations": ["Таверна «Ржавый якорь»", "Порт", ""], "items": ["Ключ от склада"]}
    new = _apply_codex(g, state)
    check("apply: 2 локации + 1 предмет",
          sorted(new) == sorted(["Таверна «Ржавый якорь»", "Порт", "Ключ от склада"]), str(new))
    check("apply: kind присвоен", {e["kind"] for e in g["codex"]} == {"location", "item"})
    check("apply: first_chapter проставлен", all(e["first_chapter"] == "c1" for e in g["codex"]))
    new2 = _apply_codex(g, {"locations": ["порт"], "items": []})  # регистронезависимость
    check("apply: дубликат не создаётся", new2 == [])
    check("apply: всего 3 записи", len(g["codex"]) == 3)
    g["character"]["inventory"] = ["Ключ от склада"]
    new3 = _apply_codex(g, {"locations": [], "items": ["Ключ от склада"]})
    check("apply: предметы из инвентаря героя не дублируются", new3 == [])


def t5_prompt() -> None:
    g = _game()
    _apply_codex(g, {"locations": ["Таверна «Ржавый якорь»"], "items": []})
    hist = _history(g)
    system = hist[0]["content"]
    check("prompt: блок КОДЕКС МИРА есть", "КОДЕКС МИРА" in system)
    check("prompt: локация в контексте", "Таверна «Ржавый якорь»" in system)


def main() -> int:
    try:
        t5_apply()
        t5_prompt()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКодекс: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
