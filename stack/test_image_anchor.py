# -*- coding: utf-8 -*-
"""Описание-якорь внешности (сцена 3, пункт 2): у героя, спутника и НПС — короткое
описание для художника на английском. Генерируется один раз (а для нового героя —
сразу генератором героя), редактируется, подставляется в промпты сцен и портретов.

Запуск: python stack/test_image_anchor.py (движок не нужен)."""
from __future__ import annotations

import asyncio
import base64
import copy
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import anchors, config, images, storage  # noqa: E402
import app.games as games_mod  # noqa: E402
import app.gm as gm  # noqa: E402
import app.main as m  # noqa: E402
import app.turn as turn_mod  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="sf_anchor_"))
_SNAP = {"saves_dir": config.config.saves_dir, "image_provider": config.config.image_provider}
config.config.saves_dir = TMP
config.config.image_provider = "local"   # цепочка художника — только локальная ветка

_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
CAST_NOTE = "Постоянные персонажи сцены (внешность у каждого неизменна — опиши в промпте точно так, без имён): "
CAST_HEAD = "Recurring characters, same appearance as always: "
A_HERO = "young woman, long auburn braids, green eyes, scar over the left eyebrow, worn brown leather coat"
A_COMP = "tall grey-haired man, short beard, dark green cloak, wooden staff"
A_NPC = "skinny boy, fox-red hair, freckles, patched brown hoodie"
REAL = (images._gen_local, games_mod.translate_scene, turn_mod.translate_scene,
        anchors.generate_anchor, gm.llm.chat_json)
SEEN: dict = {"gen": [], "translate": [], "anchor": []}
ANSWER: dict = {}     # кому что отвечает мастер: (kind, name) -> текст; иначе default
HOOK = {"on_anchor": None}   # побочное действие во время «размышления» мастера (партию удалили…)


async def fake_local(game_id, prompt_en, mode):
    meta = images._save_png(game_id, mode, base64.b64decode(_PNG), "local")
    meta["prompt"] = prompt_en
    SEEN["gen"].append((mode, prompt_en))
    return meta


async def fake_translate(scene: str) -> str:
    SEEN["translate"].append(scene)
    return "TRANSLATED"


async def fake_anchor(who: dict) -> str:
    SEEN["anchor"].append(who)
    if HOOK["on_anchor"]:
        HOOK["on_anchor"]()
    return ANSWER.get((who.get("kind"), who.get("name")), ANSWER.get("default", A_HERO))


images._gen_local = fake_local
# переводчик у games.py и turn.py — два отдельных имени: подменяем оба, иначе запасной путь НПС уйдёт в движок
games_mod.translate_scene = turn_mod.translate_scene = fake_translate
anchors.generate_anchor = fake_anchor


def reset() -> None:
    SEEN.update(gen=[], translate=[], anchor=[])
    ANSWER.clear()
    HOOK["on_anchor"] = None


def _hero(anchor_needed: bool = True) -> dict:
    ch = {"name": "Арина", "race": "человек", "class": "следопыт", "appearance": "Рыжая, в кожаной куртке",
          "personality": "упрямая", "stats": {k: 10 for k in gm.STAT_KEYS}, "hp": 20, "max_hp": 20,
          "inventory": ["верёвка"], "abilities": ["следопыт"], "gold": 10}
    if anchor_needed:
        ch["anchor"] = A_HERO
    return ch


SCENE = "Арина выходит на рынок вместе с Ларисой. Лис наблюдает с крыши. Листва шелестит."


def _game(hero: dict | None = "default", companion: bool = False, npcs: tuple = ()) -> dict:
    g = storage.new_game("Якорь", "dark_fantasy", "", "classic", "normal")
    g["messages"] = [{"role": "user", "content": "Иду на рынок.", "ts": "1"},
                     {"role": "assistant", "content": SCENE, "ts": "2"}]
    g["character"] = _hero() if hero == "default" else copy.deepcopy(hero)
    if companion:
        g["companion"] = {"name": "Лариса", "appearance": "Высокая, в зелёном плаще", "personality": "молчаливый"}
    if npcs:
        g["lore"] = [{"title": t, "keywords": [t], "content": f"{t} — второстепенный персонаж",
                      "enabled": True, **({"anchor": a} if a else {}), **extra} for t, a, extra in npcs]
    storage.save(g)
    return g


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=m.app), base_url="http://t")


# ---------- чистые функции ----------


def t_clean() -> None:
    check("якорь: рассуждения модели до </think> отрезаются, кавычки и переносы убираются",
          anchors.clean_anchor('<think>думаю…</think>\n  "young woman, long auburn braids"\n') == "young woman, long auburn braids",
          repr(anchors.clean_anchor('<think>думаю…</think>\n  "young woman, long auburn braids"\n')))
    check("якорь: незакрытый <think> не утекает в промпт",
          anchors.clean_anchor("<think>молодая женщина, рыжие косы") == "молодая женщина, рыжие косы",
          repr(anchors.clean_anchor("<think>молодая женщина, рыжие косы")))
    long = " ".join(f"word{i}" for i in range(80))
    cut = anchors.clean_anchor(long)
    check("якорь: длиннее предела обрезается по границе слова",
          len(cut) <= anchors.ANCHOR_MAX and long.startswith(cut) and not cut.endswith((" ", ",", ";", ".")), repr(cut[-20:]))
    check("якорь: мусор и пусто — пустая строка, а не «None»",
          anchors.clean_anchor(None) == "" and anchors.clean_anchor("  «»  ") == "" and anchors.clean_anchor("<think></think>") == "",
          repr(anchors.clean_anchor(None)))
    check("якорь: упоминание в тексте — по формам слов (Ларисой → Лариса; «Листва» — не Лис; пустое имя — нет)",
          (anchors.mentioned(SCENE, "Лариса"), anchors.mentioned(SCENE, "лис"), anchors.mentioned("Листва шелестит.", "Лис"),
           anchors.mentioned(SCENE, "Бром"), anchors.mentioned(SCENE, ""), anchors.mentioned("", "Лис"))
          == (True, True, False, False, False, False))
    check("якорь с точкой на конце (так отвечает живой мастер): в промпте не получается «gloves..» и «gloves.;»",
          anchors.with_cast("TRANSLATED", [A_HERO + ".", A_NPC + " !"]) == f"TRANSLATED {CAST_HEAD}{A_HERO}; {A_NPC}."
          and anchors.cast_note([A_HERO + "."], SCENE) == f"{CAST_NOTE}{A_HERO}" + chr(10) * 2 + f"Сцена: {SCENE}",
          repr((anchors.with_cast("TRANSLATED", [A_HERO + ".", A_NPC + " !"]), anchors.cast_note([A_HERO + "."], SCENE))))


async def t_character() -> None:
    real_json = gm.llm.chat_json

    async def with_anchor(*a, **k):
        return {"name": "Яр", "race": "гном", "class": "кузнец", "appearance": "Бородат",
                "anchor": '  "stocky dwarf, braided red beard, scarred forearms, leather apron"  ', "max_hp": 14}

    async def without_anchor(*a, **k):
        return {"name": "Яр", "race": "гном", "class": "кузнец", "appearance": "Бородат", "max_hp": 14}

    setting = {"name": "Тёмное фэнтези", "description": "мрачный мир"}
    gm.llm.chat_json = with_anchor
    ch = await gm.generate_character("хочу гнома", setting)
    gm.llm.chat_json = without_anchor
    ch2 = await gm.generate_character("хочу гнома", setting)
    gm.llm.chat_json = real_json
    check("генератор героя: якорь из ответа мастера сохранён и почищен",
          ch.get("anchor") == "stocky dwarf, braided red beard, scarred forearms, leather apron", str(ch.get("anchor")))
    check("генератор героя: старый/свой промпт без anchor — поле пустое, лист цел",
          ch2.get("anchor") == "" and ch2["name"] == "Яр" and ch2["max_hp"] == 14, str(ch2.get("anchor")))
    from app.prompts import ROLES
    check("роль «Якорь внешности» есть в реестре промптов — текст правится в редакторе",
          isinstance(ROLES.get("anchor", {}).get("parts", {}).get("system"), str) and ROLES["anchor"]["vars"]["user"] == ["who"])
    msgs = anchors.anchor_messages({"kind": "hero", "name": "Арина", "race": "человек", "class": "следопыт",
                                    "appearance": "Рыжая", "personality": "Упрямая", "setting": "Тёмное фэнтези"})
    check("запрос якоря: система роли + карточка персонажа одним сообщением",
          msgs[0]["role"] == "system" and "АНГЛИЙСКОМ" in msgs[0]["content"]
          and msgs[1]["role"] == "user" and "Арина" in msgs[1]["content"] and "Рыжая" in msgs[1]["content"]
          and "Упрямая" in msgs[1]["content"] and "Тёмное фэнтези" in msgs[1]["content"], str(msgs))


async def t_reasoning_off() -> None:
    """Живой замер 24.12.2026: думающий мастер на карточке НПС израсходовал все 400 токенов
    на рассуждения — якоря не было (502). Якорь и переводчик промпта — короткие ответы, где
    рассуждения только жгут лимит: оба просят у локальной модели ответ без них."""
    seen: list[dict] = []
    real_stream = gm.llm.chat_stream

    async def fake_stream(messages, **kw):
        seen.append(dict(kw))
        for t in (["<think>думаю</think>", "young woman, auburn braids"] if kw.get("role") == "anchor"
                  else ["a campfire at night"]):
            yield t

    gm.llm.chat_stream = fake_stream
    try:
        made = await REAL[3]({"kind": "hero", "name": "Арина"})
        translated = await REAL[1]("Арина у костра.")
    finally:
        gm.llm.chat_stream = real_stream
    check("якорь и переводчик промпта: ответ без рассуждений (reasoning=False), роли подписаны",
          made == "young woman, auburn braids" and translated == "a campfire at night"
          and [(k.get("reasoning"), k.get("role")) for k in seen] == [(False, "anchor"), (False, "translator")],
          str((made, translated, [(k.get("reasoning"), k.get("role")) for k in seen])))
    check("якорю — запас ANCHOR_TOKENS, переводчику — TRANSLATE_TOKENS",
          seen[0].get("max_tokens") == anchors.ANCHOR_TOKENS and seen[1].get("max_tokens") == gm.TRANSLATE_TOKENS,
          str([k.get("max_tokens") for k in seen]))


# ---------- сцена и портреты ----------


async def _scene_and_portraits() -> dict:
    out: dict = {}
    async with _client() as ac:
        g = _game(hero=_hero(anchor_needed=False), companion=True,
                  npcs=(("Лис", None, {}), ("Бром", "bald stocky blacksmith, braided beard", {})))
        gid = g["id"]
        reset()
        ANSWER.update({("hero", "Арина"): A_HERO, ("companion", "Лариса"): A_COMP, ("npc", "Лис"): A_NPC})
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene"})
        out["first"] = (r.status_code, r.json().get("prompt"))
        out["asked"] = sorted((w.get("kind"), w.get("name")) for w in SEEN["anchor"])
        out["translator_in"] = list(SEEN["translate"])
        fresh = storage.load(gid)
        out["stored"] = (fresh["character"].get("anchor"), fresh["companion"].get("anchor"),
                         {e["title"]: e.get("anchor") for e in fresh["lore"]})
        out["saved_image"] = storage.load(gid)["images"][0]["mode"]
        out["setting"] = g["setting"].get("name", "")

        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene", "auto": True})
        out["second"] = (r.status_code, r.json().get("prompt"))
        out["second_asked"] = list(SEEN["anchor"])

        # в сцене ни спутника, ни НПС — только герой
        fresh["messages"].append({"role": "assistant", "content": "Арина одна идёт по лесу.", "ts": "3"})
        storage.save(fresh)
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene"})
        out["alone"] = r.json().get("prompt")

        # сцена, где нет героя (партия без листа) — как раньше, без блока персонажей
        g2 = _game(hero=None)
        reset()
        r = await ac.post(f"/api/games/{g2['id']}/image", json={"mode": "scene"})
        out["nohero"] = (r.status_code, r.json().get("prompt"), list(SEEN["anchor"]))

        # портрет героя: без переводчика, из якоря
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["portrait"] = (r.status_code, r.json().get("prompt"), SEEN["translate"], list(SEEN["anchor"]))

        # якорь с точкой на конце (мастер так и отвечает): портрет без «..»
        fresh["character"]["anchor"] = A_HERO + "."
        storage.save(fresh)
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["portrait_dot"] = r.json().get("prompt")

        # герой без якоря, мастер молчит — портрет по-старому (через переводчика), ничего не сохранено
        g3 = _game(hero=_hero(anchor_needed=False))
        reset()
        ANSWER["default"] = ""
        r = await ac.post(f"/api/games/{g3['id']}/image", json={"mode": "portrait"})
        out["fallback"] = (r.status_code, r.json().get("prompt"), len(SEEN["translate"]), len(SEEN["gen"]),
                           storage.load(g3["id"])["character"].get("anchor"))

        # свой промпт не трогаем: ни якорей, ни блока персонажей
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "custom", "prompt": "замок на холме"})
        out["custom"] = (r.json().get("prompt"), SEEN["anchor"], SEEN["translate"])

        # партию удалили, пока мастер сочинял якорь, — не воскрешаем
        g4 = _game(hero=_hero(anchor_needed=False))
        gid4 = g4["id"]
        reset()
        ANSWER["default"] = A_HERO

        def _delete() -> None:
            storage.delete(gid4)
        HOOK["on_anchor"] = _delete
        r = await ac.post(f"/api/games/{gid4}/image", json={"mode": "portrait"})
        out["deleted"] = (r.status_code, r.json().get("deleted"), storage.load(gid4))
    return out


async def t_scenes() -> None:
    out = await _scene_and_portraits()
    want_first = (f"TRANSLATED {CAST_HEAD}{A_HERO}; {A_COMP}; {A_NPC}.")
    check("сцена: герой, названные спутник и НПС — в промпте с якорями; не названный НПС (Бром) — нет",
          out["first"] == (200, want_first), str(out["first"]))
    check("сцена: якорь просили ровно у героя, Ларисы и Лиса (не у Брома)",
          out["asked"] == [("companion", "Лариса"), ("hero", "Арина"), ("npc", "Лис")], str(out["asked"]))
    check("сцена: переводчик получил и персонажей с их внешностью, и текст сцены",
          len(out["translator_in"]) == 1 and out["translator_in"][0] == f"{CAST_NOTE}{A_HERO}; {A_COMP}; {A_NPC}\n\nСцена: {SCENE}",
          str(out["translator_in"]))
    check("сцена: якоря сохранены в сейв — у героя, спутника и записи НПС",
          out["stored"] == (A_HERO, A_COMP, {"Лис": A_NPC, "Бром": "bald stocky blacksmith, braided beard"}), str(out["stored"]))
    check("сцена: картинка как раньше дописана в сейв", out["saved_image"] == "scene", str(out["saved_image"]))
    check("сцена: второй раз мастера о внешности не спрашивают, промпт тот же",
          out["second"] == (200, want_first) and out["second_asked"] == [], str(out["second"]))
    check("сцена: герой один — только его якорь",
          out["alone"] == f"TRANSLATED {CAST_HEAD}{A_HERO}.", str(out["alone"]))
    check("сцена: партия без героя — промпт без персонажей, как раньше",
          out["nohero"] == (200, "TRANSLATED", []), str(out["nohero"]))
    check("портрет героя: собран из якоря без вызова переводчика (раса, класс, сеттинг)",
          out["portrait"][0:2] == (200, f"character portrait of the recurring hero: {A_HERO}. человек, следопыт, {out['setting']}"),
          str(out["portrait"][0:2]))
    check("портрет героя: мастер не зван, переводчик не зван", out["portrait"][2] == [] and out["portrait"][3] == [], str(out["portrait"][2:]))
    check("портрет героя: якорь с точкой на конце не даёт «..»",
          out["portrait_dot"] == f"character portrait of the recurring hero: {A_HERO}. человек, следопыт, {out['setting']}",
          str(out["portrait_dot"]))
    check("портрет героя: мастер не смог описать — по-старому через переводчика, рисунок есть, пустой якорь не сохранён",
          out["fallback"][0] == 200 and out["fallback"][1] == "TRANSLATED" and out["fallback"][2:] == (1, 1, None),
          str(out["fallback"]))
    check("свой промпт: без якорей и блока персонажей",
          out["custom"] == ("TRANSLATED", [], ["замок на холме"]), str(out["custom"]))
    check("партию удалили за время сочинения якоря — не воскрешена",
          out["deleted"][0] == 200 and out["deleted"][2] is None, str(out["deleted"]))


# ---------- редактирование ----------


async def _editing() -> dict:
    out: dict = {}
    async with _client() as ac:
        g = _game(companion=True, npcs=(("Лис", A_NPC, {}),))
        gid = g["id"]
        reset()
        r = await ac.patch(f"/api/games/{gid}/character", json={"anchor": "  red-haired warrior,\nsword on the back  "})
        out["patch"] = (r.status_code, r.json().get("anchor"), storage.load(gid)["character"].get("anchor"))
        r = await ac.patch(f"/api/games/{gid}/character", json={"hp_delta": -1})
        out["patch_other"] = (r.json().get("hp"), r.json().get("anchor"))
        r = await ac.patch(f"/api/games/{gid}/character", json={"anchor": "x" * 500})
        out["patch_long"] = len(r.json().get("anchor") or "")

        # спутник: якорь сохраняется; в payload его нет — прежний остаётся
        r = await ac.put(f"/api/games/{gid}/companion", json={"companion": {"name": "Лариса", "appearance": "Высокая",
                                                                           "personality": "", "anchor": " " + A_COMP + " "}})
        out["comp_set"] = (r.status_code, r.json()["companion"].get("anchor"))
        r = await ac.put(f"/api/games/{gid}/companion", json={"companion": {"name": "Лариса", "appearance": "Высокая"}})
        out["comp_keep"] = r.json()["companion"].get("anchor")

        # знания мира: правка описания не стирает якорь (клиент присылает весь список)
        lore = storage.load(gid)["lore"]
        lore[0]["content"] = "Информатор с рынка"
        r = await ac.put(f"/api/games/{gid}/lore", json={"lore": lore})
        out["lore_keep"] = r.json()[0].get("anchor")
        lore2 = copy.deepcopy(lore)
        del lore2[0]["anchor"]
        lore2[0]["anchor"] = " " + A_NPC + " "
        r = await ac.put(f"/api/games/{gid}/lore", json={"lore": lore2})
        out["lore_set"] = r.json()[0].get("anchor")

        # сочинить заново по кнопке
        reset()
        ANSWER["default"] = "NEW " + A_HERO
        r = await ac.post(f"/api/games/{gid}/anchor", json={"who": "hero"})
        out["regen_hero"] = (r.status_code, r.json().get("anchor"), storage.load(gid)["character"].get("anchor"))
        r = await ac.post(f"/api/games/{gid}/anchor", json={"who": "companion"})
        out["regen_comp"] = (r.status_code, r.json().get("anchor"), storage.load(gid)["companion"].get("anchor"))
        ANSWER[("npc", "Лис")] = "NEW " + A_NPC
        r = await ac.post(f"/api/games/{gid}/anchor", json={"who": "npc", "name": "Лис"})
        out["regen_npc"] = (r.status_code, r.json().get("anchor"),
                            next(e.get("anchor") for e in storage.load(gid)["lore"] if e["title"] == "Лис"))
        r = await ac.post(f"/api/games/{gid}/anchor", json={"who": "npc", "name": "Никого"})
        out["npc_missing"] = r.status_code
        r = await ac.post(f"/api/games/{gid}/anchor", json={"who": "banana"})
        out["who_bad"] = r.status_code
        ANSWER["default"] = ""
        r = await ac.post(f"/api/games/{gid}/anchor", json={"who": "hero"})
        out["regen_fail"] = (r.status_code, storage.load(gid)["character"].get("anchor"))
        r = await ac.post(f"/api/games/000000000000/anchor", json={"who": "hero"})
        out["game_missing"] = r.status_code
    return out


async def t_editing() -> None:
    out = await _editing()
    check("правка листа: якорь сохраняется почищенным (без переносов, по краям)",
          out["patch"] == (200, "red-haired warrior, sword on the back", "red-haired warrior, sword on the back"), str(out["patch"]))
    check("правка листа: прочие правки (урон) якорь не трогают", out["patch_other"] == (19, "red-haired warrior, sword on the back"), str(out["patch_other"]))
    check("правка листа: якорь длиннее предела обрезан", out["patch_long"] <= anchors.ANCHOR_MAX, str(out["patch_long"]))
    check("спутник: якорь из формы сохраняется почищенным", out["comp_set"] == (200, A_COMP), str(out["comp_set"]))
    check("спутник: в форме якоря нет — прежний остаётся", out["comp_keep"] == A_COMP, str(out["comp_keep"]))
    check("знания мира: правка записи сохраняет якорь; новый якорь почищен",
          out["lore_keep"] == A_NPC and out["lore_set"] == A_NPC, str((out["lore_keep"], out["lore_set"])))
    check("сочинить заново: герой", out["regen_hero"] == (200, "NEW " + A_HERO, "NEW " + A_HERO), str(out["regen_hero"]))
    check("сочинить заново: спутник", out["regen_comp"] == (200, "NEW " + A_HERO, "NEW " + A_HERO), str(out["regen_comp"]))
    check("сочинить заново: НПС по имени", out["regen_npc"] == (200, "NEW " + A_NPC, "NEW " + A_NPC), str(out["regen_npc"]))
    check("сочинить заново: неизвестный НПС — 404; неизвестная роль — 400; партия не найдена — 404",
          (out["npc_missing"], out["who_bad"], out["game_missing"]) == (404, 400, 404),
          str((out["npc_missing"], out["who_bad"], out["game_missing"])))
    check("сочинить заново: мастер не смог — 502, прежний якорь на месте",
          out["regen_fail"] == (502, "NEW " + A_HERO), str(out["regen_fail"]))


# ---------- портрет НПС в фоне ----------


async def _npc() -> dict:
    out: dict = {}
    g = _game(npcs=(("Лис", None, {}),))
    gid = g["id"]
    reset()
    ANSWER[("npc", "Лис")] = A_NPC
    await turn_mod._npc_portrait(gid, "Лис")
    fresh = storage.load(gid)
    out["made"] = (SEEN["anchor"], SEEN["translate"], SEEN["gen"],
                   next(e.get("anchor") for e in fresh["lore"] if e["title"] == "Лис"),
                   next(e.get("portrait") for e in fresh["lore"] if e["title"] == "Лис"), fresh["setting"].get("name", ""))
    reset()
    await turn_mod._npc_portrait(gid, "Лис")
    out["again"] = (SEEN["anchor"], SEEN["gen"])
    g2 = _game(npcs=(("Бром", None, {}),))
    reset()
    ANSWER[("npc", "Бром")] = "NEW " + A_NPC
    await turn_mod._npc_portrait(g2["id"], "Бром")
    out["second_npc"] = (SEEN["anchor"], storage.load(g2["id"])["lore"][0].get("anchor"))
    reset()
    reset()
    ANSWER[("npc", "Тим")] = ""
    g3 = _game(npcs=(("Тим", None, {}),))
    await turn_mod._npc_portrait(g3["id"], "Тим")
    out["npc_fail"] = (SEEN["translate"], SEEN["gen"], storage.load(g3["id"])["lore"][0].get("anchor"))
    reset()
    await turn_mod._npc_portrait(g3["id"], "Никого")
    out["npc_unknown"] = SEEN["gen"]
    g4 = _game(npcs=(("Ян", None, {}),))
    reset()
    ANSWER[("npc", "Ян")] = A_NPC + "."
    await turn_mod._npc_portrait(g4["id"], "Ян")
    out["npc_dot"] = SEEN["gen"]
    return out


async def t_npc() -> None:
    out = await _npc()
    setting = out["made"][5]
    check("портрет НПС: якорь сочинён один раз, промпт из якоря без переводчика, портрет прикреплён",
          out["made"][0:5] == ([{"kind": "npc", "name": "Лис", "title": "Лис", "content": "Лис — второстепенный персонаж",
                                  "setting": setting}], [],
                               [("npc", f"fantasy portrait of a recurring character: {A_NPC}. {setting}")], A_NPC, out["made"][4])
          and out["made"][4].startswith("npc_"), str(out["made"])[:500])
    check("портрет НПС: второй раз уже есть — никого не зовёт", out["again"] == ([], []), str(out["again"]))
    check("портрет НПС: у каждого НПС свой якорь", out["second_npc"] == ([w for w in out["second_npc"][0] if w["name"] == "Бром"], "NEW " + A_NPC)
          and len(out["second_npc"][0]) == 1, str(out["second_npc"]))
    check("портрет НПС: мастер не смог — по-старому через переводчика, пустой якорь не сохранён",
          len(out["npc_fail"][0]) == 1 and len(out["npc_fail"][1]) == 1 and out["npc_fail"][2] is None, str(out["npc_fail"]))
    check("портрет НПС: неизвестный — ничего не рисует", out["npc_unknown"] == [], str(out["npc_unknown"]))
    check("портрет НПС: якорь с точкой на конце не даёт «..»",
          out["npc_dot"] == [("npc", f"fantasy portrait of a recurring character: {A_NPC}. {setting}")], str(out["npc_dot"]))


def run(coro):
    return asyncio.run(coro)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_clean()
        run(t_character())
        run(t_reasoning_off())
        run(t_scenes())
        run(t_editing())
        run(t_npc())
    finally:
        (images._gen_local, games_mod.translate_scene, turn_mod.translate_scene,
         anchors.generate_anchor, gm.llm.chat_json) = REAL
        config.config.saves_dir = _SNAP["saves_dir"]
        config.config.image_provider = _SNAP["image_provider"]
        shutil.rmtree(TMP, ignore_errors=True)
    print("\n" + ("ПРОВАЛОВ: %d" % FAIL if FAIL else "Все проверки пройдены") + f" (ok={PASS})")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
