# -*- coding: utf-8 -*-
"""Главы, тома памяти: юнит- и API-тесты Волны 1.

Изоляция: saves_dir во временный каталог, конфиг снапшотится/восстанавливается.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    mark = "ok" if cond is True else "FAIL"
    print(f"[{mark}] {name}" + (f" · {extra}" if extra and cond is not True else ""))
    PASS, FAIL = PASS + (cond is True), FAIL + (cond is not True)


TMP = Path(tempfile.mkdtemp(prefix="sf_chapters_"))
_SNAP = {"saves_dir": config.config.saves_dir}
config.config.saves_dir = TMP


def _new_game() -> dict:
    g = storage.new_game("Тест", "dark_fantasy", "", "classic", "normal")
    g["character"] = {"name": "Гер", "race": "", "class": "", "appearance": "",
                      "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 20, "max_hp": 20, "inventory": [], "abilities": [],
                      "gold": 10, "level": 1, "stat_points": 0}
    return g


def t1_fields() -> None:
    from app.main import _ensure_chapters
    g = _new_game()
    for key in ("chapters", "volumes", "codex", "taboos"):
        check(f"new_game: {key}=[]", g.get(key) == [])
    check("new_game: chapter_size=8", g.get("chapter_size") == 8)
    check("new_game: memory_prompt=''", g.get("memory_prompt") == "")

    g["messages"] = [{"role": "assistant", "content": "Давным-давно…", "ts": "2026"}]
    ch = _ensure_chapters(g)
    check("ensure: создана Глава 1", len(ch) == 1 and ch[0]["title"] == "Глава 1")
    check("ensure: start=0", ch[0]["start"] == 0)
    check("ensure: id — hex8", len(ch[0]["id"]) == 8)
    g2 = _new_game()
    g2["messages"] = []
    ch2 = _ensure_chapters(g2)
    check("ensure: пустая игра — глава не создаётся", ch2 == [])
    g3 = _new_game()
    g3["chapters"] = [{"id": "ab12cd34", "title": "Своя", "start": 0, "ts": 1}]
    ch3 = _ensure_chapters(g3)
    check("ensure: существующие главы не трогаются", ch3 == g3["chapters"])


def main() -> int:
    try:
        t1_fields()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nГлавы: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
