# -*- coding: utf-8 -*-
"""Привязка картинки к ходу (сцена 3, пункт 4): сцена, нарисованная после реплики мастера,
получает в метаданных метку этого хода — `turn`, время реплики. По ней новелла берёт для
каждого хода свой фон (клиент — stack/test_vn_turns.js).

Метка берётся на момент запроса — какой ход был последним, когда игрок нажал «нарисовать»
или пришёл авто-арт, — и не переезжает на новый ход, случившийся за время рисунка.
Портреты и свой промпт метки не получают: фоном новеллы служат только сцены.
Запуск: python stack/test_image_turn.py (движок не нужен)."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import anchors as anchors_mod  # noqa: E402
from app import config, images, storage  # noqa: E402
import app.games as games_mod  # noqa: E402
import app.main as m  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="sf_imgturn_"))
_SNAP = {"saves_dir": config.config.saves_dir, "image_provider": config.config.image_provider}
config.config.saves_dir = TMP
config.config.image_provider = "local"   # цепочка художника — только локальная ветка

_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
REAL = (images.httpx, images._gen_external, images._gen_local, games_mod.translate_scene,
        anchors_mod.generate_anchor)


async def no_model(*args, **kwargs):
    raise AssertionError("набор не зовет модель: якорь героя задан в партии")


async def fake_translate(text: str) -> str:
    return "TRANSLATED: " + text[:40]


def handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"images": [_PNG]})


images.httpx = SimpleNamespace(Timeout=httpx.Timeout, AsyncClient=lambda **kw: httpx.AsyncClient(
    transport=httpx.MockTransport(handler), **kw))
games_mod.translate_scene = fake_translate
anchors_mod.generate_anchor = no_model

GAMES: list[str] = []


def new_game(title: str, replies: list[str]) -> dict:
    """Партия с героем (внешность уже описана) и репликами мастера — по одной в секунду,
    как в настоящем сейве."""
    g = storage.new_game(title, "dark_fantasy", "", "classic", "normal")
    g["character"] = {"name": "Арина", "race": "человек", "class": "следопыт", "anchor": "young woman, auburn braids",
                      "appearance": "", "personality": "", "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 0}
    g["messages"] = [{"role": "assistant", "content": text, "ts": f"2026-12-24T20:00:{n:02d}"}
                     for n, text in enumerate(replies, 1)]
    storage.save(g)
    GAMES.append(g["id"])
    return g


def last_turn(gid: str) -> str:
    replies = [x for x in storage.load(gid)["messages"] if x.get("role") == "assistant"]
    return replies[-1]["ts"]


async def run() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=m.app), base_url="http://t") as ac:
        g = new_game("Ходы", ["Таверна.", "Лес.", "Замок."])
        gid = g["id"]

        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene", "auto": True})
        out = r.json()
        yield_out = {}
        yield_out["auto"] = (r.status_code, out.get("turn"), out.get("mode"),
                             [im.get("turn") for im in storage.load(gid)["images"]])
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene"})
        yield_out["manual"] = (r.status_code, r.json().get("turn"))

        # за время рисунка пришёл новый ход: метка остаётся у того хода, для которого рисовали
        real_local = images._gen_local

        async def slow_local(game_id, prompt_en, mode):
            fresh = storage.load(game_id)
            fresh["messages"].append({"role": "user", "content": "иду дальше", "ts": "2026-12-24T20:00:10"})
            fresh["messages"].append({"role": "assistant", "content": "Подземелье.", "ts": "2026-12-24T20:00:11"})
            storage.save(fresh)
            return await real_local(game_id, prompt_en, mode)

        images._gen_local = slow_local
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene", "auto": True})
        images._gen_local = real_local
        saved = storage.load(gid)["images"]
        yield_out["race"] = (r.status_code, r.json().get("turn"), last_turn(gid),
                             saved[-1].get("turn"), len(saved))

        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        yield_out["portrait"] = (r.status_code, "turn" in r.json())
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "custom", "prompt": "маяк"})
        yield_out["custom"] = (r.status_code, "turn" in r.json())
        yield_out["saved_turns"] = [(im["mode"], im.get("turn")) for im in storage.load(gid)["images"]]

        # реплик мастера ещё нет — привязывать не к чему
        g2 = new_game("Тишина", [])
        g2["messages"] = [{"role": "system", "content": "Начало.", "ts": "2026-12-24T20:00:01"}]
        storage.save(g2)
        r = await ac.post(f"/api/games/{g2['id']}/image", json={"mode": "scene"})
        yield_out["silent"] = (r.status_code, "turn" in r.json())

        # картинка, нарисованная после хода, остаётся у него, когда партию перечитали
        r = await ac.get(f"/api/games/{gid}")
        yield_out["reload"] = [im.get("turn") for im in r.json()["images"]]
    return yield_out


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        out = asyncio.run(run())
    finally:
        (images.httpx, images._gen_external, images._gen_local, games_mod.translate_scene,
         anchors_mod.generate_anchor) = REAL
        config.config.saves_dir = _SNAP["saves_dir"]
        config.config.image_provider = _SNAP["image_provider"]
        shutil.rmtree(TMP, ignore_errors=True)

    st, turn, mode, saved = out["auto"]
    check("авто-арт после хода: в ответе и в сейве у сцены метка этого хода (время реплики мастера)",
          st == 200 and turn == "2026-12-24T20:00:03" and mode == "scene" and saved == [turn], str(out["auto"]))
    check("ручная сцена: метка того же хода — последний на момент запроса",
          out["manual"] == (200, "2026-12-24T20:00:03"), str(out["manual"]))
    st, turn, now, saved_turn, n = out["race"]
    check("за время рисунка пришёл новый ход: метка остаётся у хода, для которого рисовали",
          st == 200 and turn == "2026-12-24T20:00:03" and now == "2026-12-24T20:00:11"
          and saved_turn == turn and n == 3, str(out["race"]))
    check("портрет и свой промпт метки не получают — фоном новеллы служат только сцены",
          out["portrait"] == (200, False) and out["custom"] == (200, False), str((out["portrait"], out["custom"])))
    check("в сейв попадает только метка сцены, у остальных картинок поля turn нет",
          out["saved_turns"] == [("scene", "2026-12-24T20:00:03")] * 3 + [("portrait", None), ("custom", None)],
          str(out["saved_turns"]))
    check("реплик мастера ещё нет: сцена рисуется, метки нет",
          out["silent"] == (200, False), str(out["silent"]))
    check("метка хранится в сейве: после перечитывания партии картинка знает свой ход",
          out["reload"] == ["2026-12-24T20:00:03"] * 3 + [None, None], str(out["reload"]))

    print("\n" + ("ПРОВАЛОВ: %d" % FAIL if FAIL else "Все проверки пройдены") + f" (ok={PASS})")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
