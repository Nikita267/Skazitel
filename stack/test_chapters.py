# -*- coding: utf-8 -*-
"""Главы, тома памяти: юнит- и API-тесты Волны 1.

Изоляция: saves_dir во временный каталог, конфиг снапшотится/восстанавливается.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
import app.turn as t   # noqa: E402 — патчи конвейера хода
import app.games as games_mod   # noqa: E402 — том памяти живёт тут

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


def t2_maybe_new_chapter() -> None:
    import app.main as m
    g = _new_game()
    g["messages"] = [{"role": "user", "content": "a", "ts": "1"}]
    # 8 ходов мастера уже есть — новый ход откроет главу 2
    for i in range(8):
        g["messages"].append({"role": "assistant", "content": f"n{i}", "ts": "1",
                              "chapter": "ab12cd34"})
    g["chapters"] = [{"id": "ab12cd34", "title": "Глава 1", "start": 1, "ts": 1}]
    g["messages"].append({"role": "assistant", "content": "новый ход", "ts": "1"})
    m._maybe_new_chapter(g, "новый ход")
    check("maybe: глава 2 создана", len(g["chapters"]) == 2)
    check("maybe: start указывает на новое сообщение", g["chapters"][1]["start"] == 9)
    check("maybe: заголовок-фолбэк по номеру", g["chapters"][1]["title"] == "Глава 2")
    check("maybe: новое сообщение помечено chapter",
          g["messages"][9].get("chapter") == g["chapters"][1]["id"])
    # порог не достигнут — новых глав нет, текущее сообщение маркируется
    g2 = _new_game()
    g2["messages"] = [{"role": "user", "content": "a", "ts": "1"},
                      {"role": "assistant", "content": "n", "ts": "1", "chapter": "ab12cd34"}]
    g2["chapters"] = [{"id": "ab12cd34", "title": "Глава 1", "start": 1, "ts": 1}]
    m._maybe_new_chapter(g2, "n")
    check("maybe: ниже порога — без новой главы", len(g2["chapters"]) == 1)
    # глава без пометки доезжает до активной
    g3 = _new_game()
    g3["messages"] = [{"role": "user", "content": "a", "ts": "1"},
                      {"role": "assistant", "content": "n", "ts": "1"}]
    g3["chapters"] = [{"id": "ab12cd34", "title": "Глава 1", "start": 1, "ts": 1}]
    m._maybe_new_chapter(g3, "n")
    check("maybe: непомеченное сообщение получает chapter",
          g3["messages"][1].get("chapter") == "ab12cd34")


def t3_rewind_chapter() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    g = _new_game()
    g["messages"] = [{"role": "user", "content": "a", "ts": "1"}]
    # глава 1 (start=1): два хода мастера; глава 2 (start=3): ещё ход
    for i, (cid, snap) in enumerate([("c1", None),
                                     ("c1", {"xp": 0, "character": None, "quests": []}),
                                     ("c2", {"xp": 5, "character": None, "quests": []})]):
        m = {"role": "assistant", "content": f"n{i}", "ts": "1", "chapter": cid}
        if snap:
            m["state_before"] = snap
        g["messages"].append(m)
    g["chapters"] = [{"id": "c1", "title": "Глава 1", "start": 1, "ts": 1},
                     {"id": "c2", "title": "Глава 2", "start": 3, "ts": 2}]
    g["xp"] = 9
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.post(f"/api/games/{g['id']}/rewind-chapter/c2")
        check("rewind: 200", r.status_code == 200, r.text[:200])
        check("rewind: сообщения обрезаны до start=3", r.json()["messages"] == 3)
        g2 = storage.load(g["id"])
        check("rewind: главы после целевой удалены", [c["id"] for c in g2["chapters"]] == ["c1"])
        check("rewind: xp откачен к состоянию до главы 2", g2["xp"] == 5)
        check("rewind: бэкап создан", len(storage.list_backups(g["id"])) >= 1)
        r404 = tc.post(f"/api/games/{g['id']}/rewind-chapter/zz")
        check("rewind: 404 на чужой id", r404.status_code == 404)


def t4_memory() -> None:
    from fastapi.testclient import TestClient
    import app.main as m
    from app.main import app
    g = _new_game()
    g["messages"] = [{"role": "user", "content": "a", "ts": "1"}] + [
        {"role": "assistant", "content": f"n{i}", "ts": "1", "chapter": "c1"} for i in range(10)]
    g["chapters"] = [{"id": "c1", "title": "Глава 1", "start": 1, "ts": 1}]
    storage.save(g)
    with TestClient(app) as tc:
        r = tc.put(f"/api/games/{g['id']}/memory", json={"memory_prompt": "сохранить клятву героя"})
        check("memory: PUT 200", r.status_code == 200, r.text[:200])
        check("memory: сохранено", storage.load(g["id"])["memory_prompt"] == "сохранить клятву героя")
        check("memory: клэмп 600 символов",
              tc.put(f"/api/games/{g['id']}/memory",
                     json={"memory_prompt": "x" * 900}).json()["memory_prompt"] == "x" * 600)

        async def fake_summarize(prev: str, chunk: str, memory_hint: str = "") -> str:
            fake_summarize.hint = memory_hint  # type: ignore[attr-defined]
            return "СВОДКА"
        # том создаёт эндпоинт в main — у него собственный биндинг летописца
        orig = games_mod.summarize_chunk
        games_mod.summarize_chunk = fake_summarize
        try:
            rv = tc.post(f"/api/games/{g['id']}/memory/volume")
            check("volume: 200", rv.status_code == 200, rv.text[:200])
            check("volume: memory_hint передан в сжатие",
                  getattr(fake_summarize, "hint", None) == "x" * 600)
            g2 = storage.load(g["id"])
            check("volume: chronicle записан", g2["chronicle"] == "СВОДКА")
            check("volume: том в списках", len(g2["volumes"]) == 1)
            check("volume: диапазон ходов корректен",
                  g2["volumes"][0]["turns"][0] == 0 and g2["volumes"][0]["turns"][1] == 10 - m.CHRONICLE_KEEP)
            check("volume: всё кроме свежих архивируется",
                  sum(1 for x in g2["messages"] if x.get("archived")) == 11 - m.CHRONICLE_KEEP)
        finally:
            games_mod.summarize_chunk = orig


def t5_volume_edits() -> None:
    """Пока летописец работает, ручной том не должен затирать живую партию."""
    from fastapi.testclient import TestClient
    from app.main import app
    tc = TestClient(app)
    for changed in (False, True):
        g = _new_game()
        g["messages"] = [{"role": "user", "content": f"Сцена {i} " + "я" * 400} for i in range(40)]
        storage.save(g)
        sent = []

        async def edit(prev, chunk, hint):
            sent.extend(chunk.splitlines())
            fresh = storage.load(g["id"])
            fresh["authors_note"] = "Наступает зима"
            if changed:
                fresh["messages"].pop(0)
            storage.save(fresh)
            return "Сводка"

        with patch.object(games_mod, "summarize_chunk", edit):
            r = tc.post(f"/api/games/{g['id']}/memory/volume")
        saved = storage.load(g["id"])
        check("том не затёр заметку", saved.get("authors_note") == "Наступает зима")
        if changed:
            check("отрывок удалён во время сжатия: старый том и сдвинутые отметки не записаны",
                  r.status_code == 409 and len(saved["messages"]) == 39 and not saved["volumes"]
                  and not saved.get("chronicle") and not any(m.get("archived") for m in saved["messages"]))
        else:
            check("диапазон тома и пометки точно соответствуют отправленным выдержкам",
                  r.status_code == 200 and 0 < len(sent) < 32 and r.json()["archived"] == len(sent)
                  and saved["volumes"][0]["turns"] == [0, len(sent) - 1]
                  and [i for i, m in enumerate(saved["messages"]) if m.get("archived")] == list(range(len(sent))))


def main() -> int:
    try:
        t1_fields()
        t2_maybe_new_chapter()
        t3_rewind_chapter()
        t4_memory()
        t5_volume_edits()
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nГлавы: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
