# -*- coding: utf-8 -*-
"""Кампания (сцена 5): книга мира — общие знания, кодекс, летопись мира и наследие героев.

Наборы проверок растут по пунктам сцены: схема и хранилище (1), начало кампании (2),
мир в промпте (3), вклад при завершении (4), границы (7), достижение (8), мультиплеер (9).
Изоляция: saves_dir уходит во временный каталог до первого обращения к сейвам; вызовы
модели перехвачены — набор не зависит от движка и внешних API.
Запуск: python stack/test_campaign.py"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402
import app.main as m  # noqa: E402 — приложение целиком: роутер кампании подключается к app
import app.mp as mp_mod  # noqa: E402 — раунд мультиплеера держит свои ссылки на имена из gm
import app.turn as t  # noqa: E402 — конвейер хода: сюда подставляются фейки
from app.llm import LLMError  # noqa: E402
from app.templates import TEMPLATES  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


# изоляция до первого обращения к сейвами: набор пишет партии и кампании во временный каталог
TMP = Path(tempfile.mkdtemp(prefix="sf_campaign_"))
config.config.saves_dir = TMP
config.config.auto_npc_portraits = False

EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}
LEAK = {"n": 0}   # настоящие вызовы модели (мимо фейков) — в наборе их быть не должно
SEEN = []         # системные промпты, дошедшие до фейкового рассказчика
ASKS = []         # все вызовы фейкового рассказчика: (history, именованные аргументы)


@contextmanager
def patched():
    """Подменить вызовы модели в обоих доменах конвейера. Рассказчику — короткий рассказ,
    системный промпт запоминается (SEEN), весь вызов — в ASKS; всё, что мимо фейков, — утечка."""
    async def stream(history, **kw):
        SEEN.append(history[0]["content"])
        ASKS.append((history, kw))
        for tok in ("Маяк ", "горит."):
            yield tok

    async def no_check(history, action):
        return {"needs_check": False}

    async def extract(narrative):
        return dict(EMPTY)

    async def companion(recent, companion_dict):
        return ""

    async def choices(*a, **kw):
        return []

    async def leak(*a, **kw):
        LEAK["n"] += 1
        raise LLMError("настоящий вызов модели в тесте")

    saved = (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
             t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state,
             mp_mod.companion_action, mp_mod.ai_player_action)
    m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state = stream, leak, no_check, extract
    t.companion_action, t.generate_choices = companion, choices
    mp_mod.decide_check, mp_mod.extract_state = no_check, extract
    mp_mod.companion_action, mp_mod.ai_player_action = companion, choices   # раунд мультиплеера держит свои ссылки
    try:
        yield
    finally:
        (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
         t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state,
         mp_mod.companion_action, mp_mod.ai_player_action) = saved

CID = "abcdef012345"
OLD = {  # партия, записанная до кампании: без campaign_id
    "id": "0123456789ab", "title": "Старая партия",
    "setting": {"name": "Мир", "description": "Старый мир"},
    "mode": "classic", "length": "normal",
    "character": {"name": "Гер", "race": "Человек", "class": "Воин", "appearance": "", "personality": "",
                  "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                  "hp": 20, "max_hp": 20, "inventory": ["меч"], "abilities": [], "gold": 5,
                  "level": 1, "stat_points": 0},
    "messages": [{"role": "user", "content": "осмотреться", "ts": 1700000000},
                 {"role": "assistant", "content": "Ты видишь пустой зал.", "ts": 1700000001}],
    "created_at": "2026-11-01T10:00:00", "updated_at": "2026-11-01T10:00:00",
}
CAMPAIGN_KEYS = ("id", "title", "setting", "mode", "lore", "codex", "chronicle", "legacy",
                 "games", "created_at", "updated_at")
LORE = {"title": "Лариса, старшая инженер", "keywords": ["лариса", "инженер"],
        "content": "Следит за насосами.", "enabled": True, "pinned": False}


def _campaign(title: str = "Тихая гавань", hero: str = "", lore: bool = False) -> dict:
    c = storage.new_campaign(title, {"name": title, "description": "Мир тихой гавани."}, "novel")
    if lore:
        c["lore"] = [dict(LORE)]
    if hero:
        c["legacy"] = [{"game_id": "0123456789ab", "name": hero, "race": "Человек", "class": "Воин",
                        "level": 3, "fate": "завершил путь", "companions": [], "ts": "2026-12-24T12:00:00"}]
    storage.save_campaign(c)
    return c


def _mtime(path: Path, t: float) -> None:
    os.utime(path, (t, t))


PORTRAIT = "card_ab12cd34.png"   # портрет записи знаний — файл в папке картинок партии
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def _hero(name: str) -> dict:
    return {"name": name, "race": "эльф", "class": "лучник", "appearance": "", "personality": "",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 5, "level": 1, "stat_points": 0}


def _party(title: str = "Первая", setting: dict | None = None, lore: list | None = None,
           codex: list | None = None, hero: str = "Гер") -> dict:
    g = storage.new_game(title, "dark_fantasy", "", "classic", "normal")
    if setting:
        g["setting"] = dict(setting)
    g["character"] = _hero(hero)
    g["lore"] = copy.deepcopy(lore or [])
    g["codex"] = copy.deepcopy(codex or [])
    storage.save(g)
    return g


def _portrait(g: dict, name: str = PORTRAIT) -> Path:
    """Положить файл портрета в папку картинок партии — как его пишет импорт карточки."""
    img = TMP / g["id"] / "images"
    img.mkdir(parents=True, exist_ok=True)
    (img / name).write_bytes(PNG)
    return img / name


def _clean() -> None:
    """Убрать всё, что написали прежние группы: партии и кампании начинаются с чистого каталога."""
    for p in TMP.glob("*.json"):
        p.unlink()
    if (TMP / "campaigns").is_dir():
        shutil.rmtree(TMP / "campaigns")


def t1_schema() -> None:
    g = storage.new_game("Новая", "dark_fantasy", "", "classic", "normal")
    check("схема: новая партия несёт схему 2",
          g.get("schema_version") == storage.SCHEMA_VERSION == 2, str(g.get("schema_version")))
    check("схема: у новой партии кампания — пустая строка (самостоятельная)", g.get("campaign_id") == "")
    check("схема: campaign_id — поле схемы, а не запись по месту",
          "campaign_id" in storage._defaults())
    m0 = storage.migrate(copy.deepcopy(OLD))
    check("миграция: сейв схемы 0 получает пустую кампанию и схему 2",
          m0.get("campaign_id") == "" and m0.get("schema_version") == 2, str(m0.get("campaign_id")))
    v1 = {**copy.deepcopy(OLD), "schema_version": 1}
    check("миграция: сейв схемы 1 получает пустую кампанию",
          storage.migrate(copy.deepcopy(v1)).get("campaign_id") == "")
    keep = {**copy.deepcopy(v1), "campaign_id": CID}
    check("миграция: кампания партии схемы 1 сохраняется",
          storage.migrate(copy.deepcopy(keep)).get("campaign_id") == CID)
    for bad in (None, 5, ["x"], "../etc", "ABC", "abcdef01234", "abcdef0123456", "abcdef01234g"):
        m = storage.migrate({**copy.deepcopy(v1), "campaign_id": bad})
        check(f"миграция: испорченный campaign_id {bad!r} заменяется пустой строкой",
              m.get("campaign_id") == "", str(m.get("campaign_id")))
    twice = storage.migrate(copy.deepcopy(OLD))
    shot = copy.deepcopy(twice)
    check("миграция: повтор ничего не меняет", storage.migrate(twice) == shot)
    fresh = storage.new_game("Ещё", "dark_fantasy")
    shot = copy.deepcopy(fresh)
    check("миграция: партия текущей схемы не проходит шаги", storage.migrate(fresh) == shot)


def t2_store() -> None:
    c = storage.new_campaign("Тихая гавань", {"name": "Тихая гавань", "description": "Мир тихой гавани."}, "novel")
    check("кампания: id — 12 hex-символов", storage._safe_id(c.get("id", "")), str(c.get("id")))
    check("кампания: у новой записи есть каждое обязательное поле",
          all(k in c for k in CAMPAIGN_KEYS), str([k for k in CAMPAIGN_KEYS if k not in c]))
    check("кампания: новая — с пустыми каноном, летописью, наследием и списком партий",
          c["lore"] == [] and c["codex"] == [] and c["chronicle"] == [] and c["legacy"] == [] and c["games"] == [])
    check("кампания: сеттинг и режим записаны",
          c["setting"] == {"name": "Тихая гавань", "description": "Мир тихой гавани."} and c["mode"] == "novel")
    check("кампания: неизвестный режим — классика",
          storage.new_campaign("X", {"name": "X", "description": ""}, "квентессенция")["mode"] == "classic")
    check("кампания: new_campaign не пишет на диск", storage.load_campaign(c["id"]) is None)
    c["lore"] = [dict(LORE)]
    storage.save_campaign(c)
    got = storage.load_campaign(c["id"])
    check("кампания: запись и чтение — то же содержимое", got == c, str(got)[:200])
    check("кампания: файл лежит в saves/campaigns/", (TMP / "campaigns" / f"{c['id']}.json").is_file())
    check("кампания: не читается как партия", storage.load(c["id"]) is None)
    check("кампания: в списке партий и сводке её нет", storage.list_games() == [] and storage.gather_stats()["games"] == 0)
    check("кампания: неизвестный id — None", storage.load_campaign("000000000000") is None)
    # обход пути должен отклоняться сам по себе: по нему нарочно лежат настоящие файлы
    (TMP / "achievements.json").write_text('{"unlocked": {}}', encoding="utf-8")
    check("кампания: обход пути не читает чужой файл saves",
          storage.load_campaign("../achievements") is None and storage.load_campaign("../dummy") is None,
          str(storage.load_campaign("../achievements"))[:120])
    check("кампания: обход пути не читает даже настоящий файл кампании",
          storage.load_campaign(f"../campaigns/{c['id']}") is None
          and storage.load_campaign(f"./{c['id']}") is None, str(storage.load_campaign(f"./{c['id']}"))[:120])
    check("кампания: сохранение с плохим id запрещено",
          _raises(lambda: storage.save_campaign({**c, "id": "../x"})))
    # чтение терпит к пропавшим и испорченным полям — как партия к своей схеме
    c2 = _campaign("Дикий берег")
    p = TMP / "campaigns" / f"{c2['id']}.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data.update({"lore": "испорчено", "chronicle": None, "title": 7, "mode": "квентессенция",
                 "from_newer_app": True})
    del data["legacy"]
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    got = storage.load_campaign(c2["id"])
    check("кампания: испорченные значения читаются по умолчанию, отсутствующие поля — дописываются",
          isinstance(got, dict) and got["lore"] == [] and got["chronicle"] == [] and got["title"] == ""
          and got["mode"] == "classic" and got["legacy"] == [] and got["games"] == []
          and got["setting"] == {"name": "Дикий берег", "description": "Мир тихой гавани."}, str(got)[:300])
    check("кампания: поля более новой программы сохраняются при чтении",
          isinstance(got, dict) and got.get("from_newer_app") is True)
    p.write_text("[1, 2]", encoding="utf-8")
    check("кампания: файл без структуры — как битый (None)", storage.load_campaign(c2["id"]) is None)
    p.write_text("{", encoding="utf-8")
    check("кампания: битый JSON — None", storage.load_campaign(c2["id"]) is None)


def _raises(fn) -> bool:
    try:
        fn()
    except (ValueError, TypeError):
        return True
    return False


def t3_list_and_games() -> None:
    _clean()   # всё, что написала группа t2, списку мешает
    (TMP / "achievements.json").write_text('{"unlocked": {}}', encoding="utf-8")   # приманка для обхода пути
    c1 = _campaign("Тихая гавань", hero="Гер", lore=True)
    c1["games"] = [{"id": "0123456789ab", "title": "Первая", "added_at": "2026-12-24T12:00:00"}]
    c1["chronicle"] = [{"game_id": "0123456789ab", "title": "Первая", "ts": "2026-12-24T12:00:00",
                        "text": "Гер ушёл за море."}]
    c1["codex"] = [{"id": "k1", "kind": "location", "title": "Маяк", "text": "На скале."},
                   {"id": "k2", "kind": "item", "title": "Медный ключ", "text": "От люка."}]   # иначе размер кодекса неотличим от размера знаний
    storage.save_campaign(c1)
    c2 = _campaign("Дикий берег")
    _mtime(TMP / "campaigns" / f"{c1['id']}.json", time.time() - 50)
    _mtime(TMP / "campaigns" / f"{c2['id']}.json", time.time() - 10)
    rows = storage.list_campaigns()
    check("кампания: список — свежие сверху", [r["id"] for r in rows] == [c2["id"], c1["id"]], str(rows)[:200])
    row = next((r for r in rows if r["id"] == c1["id"]), {})
    check("кампания: сводка называет мир, режим, число партий, итогов, героев наследия и размер канона",
          row.get("title") == "Тихая гавань" and row.get("mode") == "novel" and row.get("games") == 1
          and row.get("chronicle") == 1 and row.get("heroes") == ["Гер"] and row.get("lore") == 1 and row.get("codex") == 2, str(row))
    fresh = rows[0]
    check("кампания: сводка свежей — с нулями",
          fresh.get("games") == 0 and fresh.get("chronicle") == 0 and fresh.get("heroes") == []
          and fresh.get("lore") == 0 and fresh.get("codex") == 0 and bool(fresh.get("updated_at")), str(fresh))
    g = storage.new_game("Первая", "dark_fantasy", "", "classic", "normal")
    g["campaign_id"] = c1["id"]
    storage.save(g)
    solo = storage.new_game("Одиночная", "dark_fantasy", "", "classic", "normal")
    storage.save(solo)
    orphan = storage.new_game("Пропавшая кампания", "dark_fantasy", "", "classic", "normal")
    orphan["campaign_id"] = "000000000000"
    storage.save(orphan)
    by_id = {r["id"]: r for r in storage.list_games()}
    check("список партий: партия кампании называет её id и мир",
          by_id.get(g["id"], {}).get("campaign_id") == c1["id"] and by_id.get(g["id"], {}).get("campaign") == "Тихая гавань",
          str(by_id.get(g["id"]))[:200])
    check("список партий: самостоятельная партия — без кампании",
          by_id.get(solo["id"], {}).get("campaign_id") == "" and by_id.get(solo["id"], {}).get("campaign") == "")
    check("список партий: у пропавшей кампании мир не называется, id сохранён",
          by_id.get(orphan["id"], {}).get("campaign_id") == "000000000000"
          and by_id.get(orphan["id"], {}).get("campaign") == "", str(by_id.get(orphan["id"])))
    check("удаление: кампания удаляется",
          storage.delete_campaign(c2["id"]) is True and storage.load_campaign(c2["id"]) is None)
    check("удаление: повторное — False", storage.delete_campaign(c2["id"]) is False)
    check("удаление: обход пути и чужие id — False, файлы целы",
          storage.delete_campaign("../achievements") is False and (TMP / "achievements.json").is_file()
          and storage.delete_campaign(f"../campaigns/{c1['id']}") is False
          and storage.load_campaign(c1["id"])["title"] == "Тихая гавань")
    check("удаление: одна кампания не трогает другую", storage.load_campaign(c1["id"])["title"] == "Тихая гавань")


# ---------- пункт 2: начало кампании — две двери и новая партия в мире ----------
CANON_LORE = [{"title": "Лариса, старшая инженер", "keywords": ["лариса", "инженер", "насосы"],
               "content": "Следит за насосами.", "enabled": True, "pinned": False,
               "portrait": PORTRAIT, "anchor": "red hair, green cloak"},
              {"title": "Насосная станция", "keywords": ["насосная", "станция"], "content": "Гудит ночью.",
               "enabled": False, "pinned": False}]
CANON_CODEX = [{"id": "c1", "kind": "location", "title": "Насосная станция", "text": "Под землёй.",
                "first_chapter": "ab12cd34", "source": "auto"}]


def t4_start_from_game(tc: TestClient) -> None:
    """Дверь 1: «Начать кампанию с этой партией» — мир партии становится каноном."""
    _clean()
    g = _party(lore=CANON_LORE, codex=CANON_CODEX)
    _portrait(g)
    r = tc.post("/api/campaigns", json={"game_id": g["id"]})
    ok = r.status_code == 200
    c = r.json().get("campaign", {}) if ok else {}
    check("старт: 200, кампания названа миром партии", ok and c.get("title") == "Тёмное фэнтези", f"{r.status_code} {r.text[:200]}")
    check("старт: сеттинг и режим — из партии",
          c.get("setting") == g["setting"] and c.get("mode") == "classic", str(c)[:240])
    canon = c.get("lore", [])
    check("старт: канон знаний — записи партии с якорем, портретом и ключами как есть",
          [e.get("title") for e in canon] == ["Лариса, старшая инженер", "Насосная станция"]
          and canon[0].get("portrait") == PORTRAIT and canon[0].get("anchor") == "red hair, green cloak"
          and canon[0].get("keywords") == ["лариса", "инженер", "насосы"]
          and canon[1].get("enabled") is False, str(canon)[:300])
    check("старт: канон кодекса — без принадлежности к главам партии",
          [e.get("title") for e in c.get("codex", [])] == ["Насосная станция"]
          and c["codex"][0].get("first_chapter") == "" and c["codex"][0].get("kind") == "location", str(c.get("codex")))
    members = c.get("games", [])
    check("старт: партия — первый член кампании",
          [x.get("id") for x in members] == [g["id"]] and members[0].get("title") == "Первая"
          and bool(members[0].get("added_at")), str(members))
    g2 = storage.load(g["id"])
    check("старт: партия сохранена с campaign_id, остальное не тронуто",
          bool(c.get("id")) and g2.get("campaign_id") == c.get("id") and g2["character"] == g["character"]
          and g2["lore"] == g["lore"] and g2["codex"] == g["codex"] and g2["title"] == "Первая")
    check("старт: кампания на диске, партией не читается и списку партий не мешает",
          storage.load_campaign(c.get("id"))["title"] == "Тёмное фэнтези" and storage.load(c.get("id")) is None
          and len(storage.list_games()) == 1)
    check("старт: в ответе только кампания и id партии — ничего лишнего",
          ok and set(r.json()) == {"campaign", "game_id"} and r.json()["game_id"] == g["id"], str(list(r.json())) if ok else "")
    r2 = tc.post("/api/campaigns", json={"game_id": g["id"]})
    check("старт: партия уже в кампании — 409, вторая не создаётся",
          r2.status_code == 409 and len(storage.list_campaigns()) == 1, f"{r2.status_code} {r2.text[:160]}")
    check("старт: чужая партия — 404", tc.post("/api/campaigns", json={"game_id": "000000000000"}).status_code == 404)
    # файл — до и после, байт в байт: в чистом checkout (CI) его нет вовсе, «на месте» значит «как был»
    real_cfg = ROOT / "config.json"
    cfg_before = real_cfg.read_bytes() if real_cfg.exists() else None
    r_trav = tc.post("/api/campaigns", json={"game_id": "../../config"})
    cfg_after = real_cfg.read_bytes() if real_cfg.exists() else None
    check("старт: обход пути вместо id — 404, файл на месте",
          r_trav.status_code == 404 and cfg_after == cfg_before,
          f"{r_trav.status_code}, config.json {'изменён' if cfg_after != cfg_before else 'как был'}")
    check("старт: без id партии — 422", tc.post("/api/campaigns", json={}).status_code == 422)
    own = _party("Хроники Рифа", setting={"name": "Свой мир", "description": "Море."})
    r3 = tc.post("/api/campaigns", json={"game_id": own["id"]})
    check("старт: у «Своего мира» кампания зовётся заголовком партии",
          r3.status_code == 200 and r3.json()["campaign"]["title"] == "Хроники Рифа", r3.text[:200])
    named = _party("Третья")
    r4 = tc.post("/api/campaigns", json={"game_id": named["id"], "title": "Круг земли"})
    check("старт: явное имя мира важнее названия сеттинга",
          r4.status_code == 200 and r4.json()["campaign"]["title"] == "Круг земли", r4.text[:200])
    bare = storage.new_game("Пустая", "custom", "Свой текст мира.")
    storage.save(bare)
    rb = tc.post("/api/campaigns", json={"game_id": bare["id"]})
    bb = rb.json()
    check("старт: партия без героя и знаний тоже начинает кампанию — с пустым каноном",
          rb.status_code == 200 and bb["campaign"]["lore"] == [] and bb["campaign"]["codex"] == []
          and [x["id"] for x in bb["campaign"]["games"]] == [bare["id"]], rb.text[:200])
    broken = _broken_party()
    rk = tc.post("/api/campaigns", json={"game_id": broken["id"]})
    bk = rk.json()
    kept = bk["campaign"]["lore"] if rk.status_code == 200 else []
    long_title = "Длинный заголовок " * 10
    check("старт: испорченные знания партии — мусор пропущен, лишнее обрезано, старт не упал",
          rk.status_code == 200 and [e["title"] for e in kept] == ["Цела", long_title[:80]]
          and kept[0]["portrait"] == "" and len(kept[1]["content"]) == 1200 and len(kept[1]["anchor"]) <= 240
          and isinstance(kept[1]["keywords"], list) and bool(kept[1]["keywords"]), rk.text[:200])


def _broken_party() -> dict:
    """Партия со знаниями, каких в сейв быть не должно: границы, мусор, лишняя длина."""
    g = storage.new_game("Испорченная", "dark_fantasy")
    g["lore"] = [{"title": "Цела", "keywords": ["цела"], "content": "Текст.", "enabled": True, "portrait": "../etc/passwd"},
                 {"title": "", "content": "Без заголовка"}, "мусор", {"title": "Без текста", "content": "  "},
                 {"title": "Длинный заголовок " * 10, "keywords": "не список", "content": "x" * 2000, "anchor": "a" * 500}]
    storage.save(g)
    return g


def t5_new_party(tc: TestClient) -> None:
    """«Новая партия в этом мире» — копия канона: знания с портретами и якорями, кодекс."""
    _clean()
    first = _party("Первый рассказ", lore=CANON_LORE + [
        {"title": "Маяк", "keywords": ["маяк"], "content": "Гаснет по ночам.", "enabled": True, "pinned": True},
        {"title": "Призрак", "keywords": ["призрак"], "content": "Файла портрета нет.", "enabled": True,
         "portrait": "card_000000ff.png"}], codex=CANON_CODEX)
    src = _portrait(first)
    c = tc.post("/api/campaigns", json={"game_id": first["id"], "title": "Последний свет"}).json()["campaign"]
    r = tc.post(f"/api/campaigns/{c['id']}/games", json={})
    ok = r.status_code == 200
    g = r.json() if ok else {}
    gid = g.get("id", "")
    check("новая партия: 200, в кампании, с миром и режимом кампании",
          ok and gid != first["id"] and g.get("campaign_id") == c["id"] and g.get("setting") == c["setting"]
          and g.get("mode") == "classic", f"{r.status_code} {r.text[:200]}")
    check("новая партия: без названия — «Мир. Рассказ N»", g.get("title") == "Последний свет. Рассказ 2", str(g.get("title")))
    by = {e["title"]: e for e in g.get("lore", [])}
    check("новая партия: канон знаний скопирован, закреплённые — вперёд",
          [e["title"] for e in g.get("lore", [])] == ["Маяк", "Лариса, старшая инженер", "Насосная станция", "Призрак"],
          str(list(by)))
    new_img = TMP / gid / "images" / PORTRAIT
    lar = by.get("Лариса, старшая инженер", {})
    check("новая партия: портрет записи перенесён файлом, якорь и ключи — вместе с записью",
          bool(gid) and new_img.is_file() and new_img.read_bytes() == src.read_bytes()
          and lar.get("anchor") == "red hair, green cloak" and lar.get("keywords") == ["лариса", "инженер", "насосы"]
          and by.get("Насосная станция", {}).get("enabled") is False, f"{new_img.is_file()} {lar}")
    check("новая партия: портрет без файла не показывается — ссылка снята, запись осталась",
          by.get("Призрак", {}).get("portrait") == "" and "Призрак" in by, str(by.get("Призрак")))
    check("новая партия: кодекс скопирован без глав партии",
          [e["title"] for e in g.get("codex", [])] == ["Насосная станция"] and g["codex"][0].get("first_chapter") == ""
          and g["codex"][0].get("text") == "Под землёй.", str(g.get("codex")))
    check("новая партия: герой ещё не создан, история пуста, на диске — с кампанией",
          ok and g.get("character") is None and g.get("messages") == [] and g.get("master_mode") == "ai"
          and storage.load(gid).get("campaign_id") == c["id"])
    saved = storage.load_campaign(c["id"])
    check("новая партия: стала членом кампании, канон и летопись мира не изменились",
          [x["id"] for x in saved["games"]] == [first["id"], gid] and saved["chronicle"] == [] and saved["legacy"] == []
          and [e["title"] for e in saved["lore"]] == ["Маяк", "Лариса, старшая инженер", "Насосная станция", "Призрак"]
          and len([e for e in saved["lore"] if e["portrait"] == PORTRAIT]) == 1, str(saved["games"]))
    check("новая партия: список партий называет мир обеим", [x["campaign"] for x in storage.list_games()] == ["Последний свет"] * 2,
          str([(x["title"], x["campaign"]) for x in storage.list_games()]))
    r2 = tc.post(f"/api/campaigns/{c['id']}/games", json={"title": "Возвращение", "mode": "novel", "length": "long", "master": "human"})
    b2 = r2.json()
    check("новая партия: явные название, режим, длина и ведущий",
          r2.status_code == 200 and b2.get("title") == "Возвращение" and b2.get("mode") == "novel"
          and b2.get("length") == "long" and b2.get("master_mode") == "human", r2.text[:200])
    r3 = tc.post(f"/api/campaigns/{c['id']}/games", json={})
    check("новая партия: четвёртая по счёту и без названия — «Мир. Рассказ 4»",
          r3.status_code == 200 and r3.json().get("title") == "Последний свет. Рассказ 4", r3.text[:200])
    check("новая партия: неизвестная кампания — 404", tc.post("/api/campaigns/000000000000/games", json={}).status_code == 404)
    check("новая партия: id не той формы — 404, ничего не создано",
          tc.post("/api/campaigns/zzz/games", json={}).status_code == 404 and len(storage.list_games()) == 4)
    big = storage.new_campaign("Большой мир", {"name": "Большой мир", "description": ""}, "classic")
    big["lore"] = [{"title": f"Знать {i}", "keywords": [f"знать {i}"], "content": "Текст.", "enabled": True,
                    "pinned": i == 54} for i in range(55)]
    big["codex"] = [{"id": f"k{i}", "kind": "item", "title": f"Вещь {i}", "text": "", "first_chapter": "", "source": "manual"}
                    for i in range(70)]
    storage.save_campaign(big)
    g3 = tc.post(f"/api/campaigns/{big['id']}/games", json={}).json()
    titles3 = [e["title"] for e in g3.get("lore", [])]
    check("новая партия: канон больше предела партии — входят 50 знаний, закреплённое первое",
          len(titles3) == 50 and titles3[0] == "Знать 54" and "Знать 53" not in titles3 and "Знать 0" in titles3, str(titles3[:3]))
    check("новая партия: кодекс обрезан до предела партии в 60 записей", len(g3.get("codex", [])) == 60, str(len(g3.get("codex", []))))


def t6_wizard_flag(tc: TestClient) -> None:
    """Дверь 2: переключатель «Кампания» в мастере новой партии — флажок у POST /api/games."""
    _clean()
    r = tc.post("/api/games", json={"title": "Одиночная"})
    check("мастер: без флажка кампании партия самостоятельна и файл кампании не появился",
          r.status_code == 200 and r.json().get("campaign_id") == "" and "campaign_title" not in r.json()
          and storage.list_campaigns() == [], r.text[:200])
    r2 = tc.post("/api/games", json={"title": "Первая", "campaign": True})
    b2 = r2.json()
    check("мастер: флажок кампании — кампания создана, партия в ней, мир назван по названию партии",
          r2.status_code == 200 and bool(b2.get("campaign_id")) and b2.get("campaign_title") == "Первая"
          and storage.load_campaign(b2.get("campaign_id"))["title"] == "Первая", r2.text[:240])
    tpl = TEMPLATES[0]
    r3 = tc.post("/api/games", json={"template_id": tpl["id"], "campaign": True})
    b3 = r3.json()
    c3 = storage.load_campaign(b3.get("campaign_id")) if r3.status_code == 200 else {}
    check("мастер: кампания из готового мира названа по шаблону, канон — его лор, режим — его",
          r3.status_code == 200 and b3.get("campaign_title") == tpl["title"] and c3.get("setting", {}).get("name") == tpl["title"]
          and c3.get("mode") == tpl["mode"] and [e["title"] for e in c3.get("lore", [])] == [e["title"] for e in b3.get("lore", [])]
          and len(c3.get("lore", [])) == len(tpl.get("lore", [])), r3.text[:240])
    check("мастер: кампания из готового мира — стоп-темы остаются у партии, в канон не идут",
          "taboos" not in c3, str(sorted(c3)))
    own = tc.post("/api/games", json={"title": "Без названия мира", "setting_key": "custom",
                                      "custom_desc": "Мир из соли и ветра.", "campaign": True})
    check("мастер: свой мир — кампания получает его описание",
          own.status_code == 200 and storage.load_campaign(own.json().get("campaign_id"))["setting"]["description"] == "Мир из соли и ветра.",
          own.text[:200])
    check("мастер: неизвестный шаблон — 400, кампания не создана",
          tc.post("/api/games", json={"template_id": "zzz", "campaign": True}).status_code == 400
          and len(storage.list_campaigns()) == 3)


# ---------- пункт 3: мир в промпте — летопись мира и наследие прошлых героев ----------
PAST = "aaaaaaaaaaaa"   # id прошлой партии кампании


def _entry(gid: str, text: str, title: str = "Прошлая") -> dict:
    return {"game_id": gid, "title": title, "ts": "2026-12-20T12:00:00", "text": text}


def _legacy(gid: str, name: str, **extra) -> dict:
    return {"game_id": gid, "name": name, "race": "эльф", "class": "лучник", "level": 3,
            "fate": "ушёл за море", "companions": [], "ts": "2026-12-20T12:00:00", **extra}


def _world(title: str = "Круг земли", chronicle: list | None = None, legacy: list | None = None) -> dict:
    c = storage.new_campaign(title, {"name": title, "description": "Мир круга."}, "classic")
    c["chronicle"] = copy.deepcopy(chronicle or [])
    c["legacy"] = copy.deepcopy(legacy or [])
    c["games"] = [{"id": PAST, "title": "Старая", "added_at": "2026-12-20T12:00:00"}]
    storage.save_campaign(c)
    return c


def _join_world(g: dict, c: dict) -> dict:
    cur = storage.load(g["id"])
    cur["campaign_id"] = c["id"]
    storage.save(cur)
    return cur


def _system(g: dict, action: str = "") -> str:
    return m._history(storage.load(g["id"]), action)[0]["content"]


def _block(text: str, start: str) -> str:
    """Блок промпта от заголовка до следующего блока (пустая строка) или конца; нет заголовка — пусто."""
    a = text.find(start)
    return text[a:].split("\n\n", 1)[0] if a >= 0 else ""


def t7_world_in_prompt(tc: TestClient) -> None:
    _clean()
    solo = _party("Одиночная")
    sys0 = _system(solo)
    check("промпт: самостоятельная партия — без летописи мира и наследия",
          "ЛЕТОПИСЬ МИРА" not in sys0 and "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ" not in sys0 and "СЕТТИНГ" in sys0, sys0[:160])
    orphan = _party("Пропавшая")
    cur = storage.load(orphan["id"])
    cur["campaign_id"] = "000000000000"
    storage.save(cur)
    sys1 = _system(orphan)
    check("промпт: кампания пропала (удалена, архив) — блока нет, промпт как у самостоятельной",
          "ЛЕТОПИСЬ МИРА" not in sys1 and "НАСЛЕДИЕ" not in sys1 and "СЕТТИНГ" in sys1, sys1[:160])

    mine = _party("Третий рассказ")
    c = _world(chronicle=[_entry(PAST, "Маяк погас, гавань закрылась.", title="Вторая"),
                          _entry(mine["id"], "Итог этой же партии — в промпт не попадает.", title="Своя")],
               legacy=[_legacy(PAST, "Гер"), _legacy(mine["id"], "СамГерой")])
    cur = _join_world(mine, c)
    cur["chronicle"] = "Своя летопись партии."
    cur["lore"] = [dict(LORE)]
    storage.save(cur)
    sysn = _system(mine, "иду к Ларисе")   # действие задевает запись знаний — блок «ЗНАНИЯ МИРА» на месте
    marks = ("ЛЕТОПИСЬ (сжатая память", "ЛЕТОПИСЬ МИРА", "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ", "ЗНАНИЯ МИРА")
    pos = [sysn.find(x) for x in marks]
    check("промпт: летопись мира и наследие — после летописи партии и до знаний мира",
          all(p >= 0 for p in pos) and pos == sorted(pos), f"{dict(zip(marks, pos))}")
    block = _block(sysn, "ЛЕТОПИСЬ МИРА")
    check("промпт: итог прошлой партии назван по её заголовку; итог самой партии — не в блоке",
          "Вторая" in block and "Маяк погас, гавань закрылась." in block and "Итог этой же партии" not in sysn, block)
    heirs = _block(sysn, "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ")
    check("промпт: наследие — по строке на героя прошлых партий (имя, раса, класс, уровень, судьба); своё — не попадает",
          "- Гер (эльф, лучник, 3 ур.) — ушёл за море" in heirs and "СамГерой" not in sysn, heirs)
    check("промпт: блоки мира требуют относиться к ним как к фактам, а не пересказывать",
          "установленные факты" in block and "не пересказывай" in block, block)

    fresh = storage.load_campaign(c["id"])
    fresh["chronicle"].append(_entry("bbbbbbbbbbbb", "Гавань снова открыта.", title="Третья"))
    storage.save_campaign(fresh)
    sysn2 = _system(mine)
    check("промпт: новая запись летописи мира видна уже следующим ходом — кампания читается с диска",
          "Гавань снова открыта." in _block(sysn2, "ЛЕТОПИСЬ МИРА") and "Третья" in _block(sysn2, "ЛЕТОПИСЬ МИРА"),
          _block(sysn2, "ЛЕТОПИСЬ МИРА"))

    big = storage.load_campaign(c["id"])
    big["chronicle"] = [_entry(f"{i:012x}", f"Итог {i}: " + "д" * 800, title=f"Партия {i}") for i in range(8)]
    storage.save_campaign(big)
    block3 = _block(_system(mine), "ЛЕТОПИСЬ МИРА")
    check("промпт: летопись мира — в бюджете, свежие итоги важнее старых",
          "Итог 7" in block3 and "Итог 6" in block3 and "Итог 5" not in block3 and "Итог 0" not in block3
          and len(block3) <= 2700, f"{len(block3)} знаков, итогов: {block3.count('Итог')}")

    many = storage.load_campaign(c["id"])
    many["chronicle"] = []
    many["legacy"] = [_legacy(f"{i:012x}", f"Герой {i}") for i in range(15)]
    storage.save_campaign(many)
    sysn4 = _system(mine)
    heirs4 = _block(sysn4, "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ")
    check("промпт: без летописи мира блока о ней нет; наследие — до 12 героев, последние важнее первых",
          "ЛЕТОПИСЬ МИРА" not in sysn4 and heirs4.count("Герой ") == 12
          and "Герой 14" in heirs4 and "Герой 3" in heirs4 and "Герой 2" not in heirs4, heirs4)

    bare = storage.load_campaign(c["id"])
    bare["legacy"] = [{"game_id": PAST, "name": "Лиш", "race": "", "class": "", "level": 1, "fate": "",
                       "companions": [], "ts": "2026-12-20T12:00:00"}]
    storage.save_campaign(bare)
    heirs5 = _block(_system(mine), "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ")
    check("промпт: у наследия без расы, класса и судьбы — строка из того, что есть",
          "- Лиш (1 ур.)" in heirs5 and "()" not in heirs5 and "—\n" not in heirs5, heirs5)
    empty = storage.load_campaign(c["id"])
    empty["legacy"] = []
    storage.save_campaign(empty)
    sysn6 = _system(mine)
    check("промпт: пустая кампания (только канон) — ни одного блока мира",
          "ЛЕТОПИСЬ МИРА" not in sysn6 and "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ" not in sysn6 and "СЕТТИНГ" in sysn6, "")

    full = _world(chronicle=[_entry(PAST, "Маяк погас."), "мусор", {"title": "Без текста"}],
                  legacy=[_legacy(PAST, "Гер", companions=["Яса", "Ким"]), {"name": "Без id"}])
    cur = _join_world(mine, full)
    used_with = m._ctx_usage(cur)["used"]
    cur["campaign_id"] = ""
    used_without = m._ctx_usage(cur)["used"]
    sysn7 = _system(_join_world(mine, full))
    check("промпт: испорченные записи мира пропущены, спутники героя — в строке наследия",
          "Маяк погас." in _block(sysn7, "ЛЕТОПИСЬ МИРА")
          and "- Гер (эльф, лучник, 3 ур.) — ушёл за море · спутники: Яса, Ким" in _block(sysn7, "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ")
          and "Без id" not in sysn7, sysn7[sysn7.find("ЛЕТОПИСЬ МИРА"):][:500] if "ЛЕТОПИСЬ МИРА" in sysn7 else sysn7[-300:])
    check("контекст: мир кампании считается в заполнении контекста",
          used_with - used_without >= 20, f"{used_with} - {used_without}")


def t8_world_reaches_model(tc: TestClient) -> None:
    """Сквозной прогон: блок мира доходит до вызова рассказчика — в одиночном ходе и в раунде."""
    _clean()
    SEEN.clear()
    c = _world(chronicle=[_entry(PAST, "Маяк погас, гавань закрылась.")], legacy=[_legacy(PAST, "Гер")])
    solo = _party("Одиночный рассказ")
    solo = _join_world(solo, c)
    r = tc.post(f"/api/games/{solo['id']}/turn", json={"action": "иду к маяку"})
    check("ход: один вызов рассказчика, и в его промпте — летопись мира и наследие",
          r.status_code == 200 and len(SEEN) == 1 and "Маяк погас, гавань закрылась." in SEEN[0]
          and "Гер (эльф" in SEEN[0], f"{r.status_code}, вызовов {len(SEEN)} {r.text[:200]}")
    check("ход: рассказ записан в партию", any(x["role"] == "assistant" for x in storage.load(solo["id"])["messages"]))

    _clean()
    SEEN.clear()
    c = _world(chronicle=[_entry(PAST, "Гавань открыта.")])
    g = storage.new_game("Раунд", "dark_fantasy", "", "classic", "normal")
    g["character"] = _hero("Вед")
    g["campaign_id"] = c["id"]
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна.", "ts": 1}]
    storage.save(g)
    token = tc.post(f"/api/games/{g['id']}/mp/enable").json()["player"]["secret"]
    player = tc.post(f"/api/mp/join/{storage.load(g['id'])['mp']['invite_token']}", json={"name": "Лена"}).json()["player"]
    tc.post(f"/api/games/{g['id']}/mp/character", json={"secret": player["secret"], "character": _hero("Яса")})
    tc.post(f"/api/games/{g['id']}/mp/action", json={"secret": token, "action": "открываю дверь"})
    r = tc.post(f"/api/games/{g['id']}/mp/action", json={"secret": player["secret"], "action": "следую за ведущим"})
    check("раунд мультиплеера: тот же промпт с миром кампании — у рассказчика",
          r.status_code == 200 and len(SEEN) == 1 and "Гавань открыта." in SEEN[0], f"{r.status_code}, вызовов {len(SEEN)} {r.text[:200]}")
    check("кампания: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


# ---------- пункт 4: вклад в мир при завершении партии ----------
@contextmanager
def model(stream):
    """Подменить рассказчика (итог партии вызывает его же) на время блока; вызовы считаются в ASKS."""
    async def recording(history, **kw):
        ASKS.append((history, kw))
        async for tok in stream(history, **kw):
            yield tok

    saved = m.llm.chat_stream
    m.llm.chat_stream = recording
    try:
        yield
    finally:
        m.llm.chat_stream = saved


def _story_party(title: str = "Рассказ о маяке", hp: int = 20, level: int = 3, hero: str = "Вея") -> dict:
    g = _party(title, hero=hero, lore=[
        {"title": "Лариса, старшая инженер", "keywords": ["лариса"], "content": "Следит за насосами.", "enabled": True},
        {"title": "Трактирщик", "keywords": ["трактирщик"], "content": "Хмурый хозяин «Соломы».", "enabled": True, "pinned": True}],
        codex=[{"id": "k1", "kind": "location", "title": "Маяк", "text": "На скале.", "first_chapter": "", "source": "auto"},
               {"id": "k2", "kind": "item", "title": "Медный ключ", "text": "Открывает люк.", "first_chapter": "", "source": "auto"}])
    cur = storage.load(g["id"])
    if cur["character"]:
        cur["character"]["hp"] = hp
        cur["character"]["level"] = level
    cur["chronicle"] = "Старая хроника: гер пришёл в гавань."
    cur["messages"] = [{"role": "user", "content": "иду к маяку", "ts": 1},
                       {"role": "assistant", "content": "Маяк погас.", "ts": 2},
                       {"role": "user", "content": "зажигаю", "ts": 3},
                       {"role": "assistant", "content": "Огонь вспыхнул.", "ts": 4}]
    cur["quests"] = [{"title": "Зажечь маяк", "status": "done", "note": ""},
                     {"title": "Найти ключ", "status": "active", "note": ""}]
    storage.save(cur)
    return cur


def _world_for(g: dict, lore: list | None = None, codex: list | None = None) -> dict:
    from app import campaign as camp
    c = storage.new_campaign("Тихая гавань", {"name": "Тихая гавань", "description": "Мир гавани."}, "classic")
    c["lore"] = camp.canon_lore(lore or [])
    c["codex"] = camp.canon_codex(codex or [])
    c["games"] = [{"id": g["id"], "title": g["title"], "added_at": "2026-12-24T12:00:00"}]
    storage.save_campaign(c)
    cur = storage.load(g["id"])
    cur["campaign_id"] = c["id"]
    storage.save(cur)
    return c


def _finish(tc: TestClient, g: dict, finished: bool = True):
    """Завершить партию, как это делает клиент: в мультиплеере — с секретом ведущего."""
    cur = storage.load(g["id"]) or {}
    body: dict = {"finished": finished}
    if cur.get("mp"):
        body["secret"] = next((p.get("secret") for p in cur["mp"].get("players", []) if p.get("is_host")), "")
    return tc.put(f"/api/games/{g['id']}/finish", json=body)


def t9_contribute(tc: TestClient) -> None:
    from app import campaign as camp
    from app import gm
    from app.prompts import ROLES, get_parts
    _clean()
    ASKS.clear()
    g = _story_party()
    cid = _world_for(g, lore=[{"title": "Трактирщик", "keywords": ["трактирщик"], "content": "Хмур.", "enabled": True}],
                     codex=[{"id": "k9", "kind": "item", "title": "Медный ключ", "text": "Ключ.", "first_chapter": "", "source": "manual"},
                            {"id": "k8", "kind": "location", "title": "Гавань", "text": "Порт.", "first_chapter": "", "source": "manual"}])["id"]
    r = _finish(tc, g)
    ok = r.status_code == 200
    body = r.json() if ok else {}
    contrib = body.get("campaign") or {}
    check("завершение: 200, статус и достижения как раньше, плюс вклад мира с его размером",
          ok and body.get("status") == "finished" and "achievements" in body
          and contrib.get("id") == cid and contrib.get("title") == "Тихая гавань"
          and (contrib.get("lore_added"), contrib.get("lore_updated"), contrib.get("codex_added"), contrib.get("codex_updated")) == (1, 1, 1, 1),
          r.text[:400])
    check("завершение: итог подводит один вызов мастера с ролью «итог партии» и запасом токенов",
          len(ASKS) == 1 and ASKS[0][1].get("role") == "legacy" and ASKS[0][1].get("max_tokens", 0) >= 350,
          str([(k.get("role"), k.get("max_tokens")) for _, k in ASKS]))
    check("завершение: летописец мира пишет итог без рассуждений (reasoning=False) — думающая модель "
          "не сжигает запас и время на размышления, как якорь и переводчик",
          bool(ASKS) and ASKS[0][1].get("reasoning") is False, str(ASKS[0][1]) if ASKS else "вызовов не было")
    if ASKS:
        user = ASKS[0][0][1]["content"]
        check("завершение: летописцу мира даны герой с судьбой, прежняя хроника и последние события",
              "Вея" in user and "завершил путь" in user and "Старая хроника: гер пришёл в гавань." in user
              and "Огонь вспыхнул." in user and "иду к маяку" in user, user[:300])
    check("завершение: промпт итога — редактируемая роль реестра, сборщик берёт её текст",
          ROLES.get("legacy", {}).get("name") == "Летописец: итог партии"
          and gm.legacy_messages("Вея", "хроника", "события")[0]["content"] == get_parts("legacy")["system"]
          and gm.legacy_messages("Вея", "", "события")[1]["content"].count("Вея") == 1, str(ROLES.get("legacy")))
    saved = storage.load_campaign(cid)
    entry = saved["chronicle"][0] if len(saved["chronicle"]) == 1 else {}
    check("завершение: итог мастера записан в летопись мира под заголовком партии",
          len(saved["chronicle"]) == 1 and entry.get("game_id") == g["id"] and entry.get("title") == "Рассказ о маяке"
          and entry.get("text") == "Маяк горит." and entry.get("source") == "model" and bool(entry.get("ts")), str(saved["chronicle"]))
    check("завершение: вклад в ответе называет итог и его источник",
          contrib.get("summary") == "Маяк горит." and contrib.get("summary_source") == "model", str(contrib)[:300])
    hero = saved["legacy"][0] if len(saved["legacy"]) == 1 else {}
    check("завершение: наследие героя — имя, раса, класс, уровень, судьба",
          {k: hero.get(k) for k in ("game_id", "name", "race", "class", "level", "fate", "companions")}
          == {"game_id": g["id"], "name": "Вея", "race": "эльф", "class": "лучник", "level": 3, "fate": "завершил путь", "companions": []}
          and bool(hero.get("ts")) and contrib.get("legacy", {}).get("name") == "Вея", str(saved["legacy"]))
    by = {e["title"]: e for e in saved["lore"]}
    check("завершение: канон знаний — новая запись добавлена, у совпавшей остался более длинный текст; флаги канона не тронуты",
          [e["title"] for e in saved["lore"]] == ["Трактирщик", "Лариса, старшая инженер"]
          and by["Трактирщик"]["content"] == "Хмурый хозяин «Соломы»." and by["Трактирщик"]["pinned"] is False
          and by["Лариса, старшая инженер"]["pinned"] is False, str(saved["lore"]))
    kc = {e["title"]: e for e in saved["codex"]}
    check("завершение: канон кодекса — новая запись добавлена, у совпавшей остался более длинный текст",
          [e["title"] for e in saved["codex"]] == ["Медный ключ", "Гавань", "Маяк"]
          and kc["Медный ключ"]["text"] == "Открывает люк." and kc["Гавань"]["text"] == "Порт.", str(saved["codex"]))
    loaded = storage.load(g["id"])
    check("завершение: партия не тронута, кроме статуса",
          loaded["status"] == "finished" and len(loaded["messages"]) == 4 and [e["title"] for e in loaded["lore"]] == ["Лариса, старшая инженер", "Трактирщик"]
          and loaded["chronicle"] == "Старая хроника: гер пришёл в гавань." and loaded["campaign_id"] == cid, "")
    row = storage.list_campaigns()[0]
    check("завершение: сводка кампании называет героя и считает итог",
          row["heroes"] == ["Вея"] and row["chronicle"] == 1 and row["games"] == 1, str(row))

    # возврат в игру не трогает мир; повторное завершение обновляет записи, а не дублирует
    shot = storage.load_campaign(cid)
    r2 = _finish(tc, g, finished=False)
    check("возврат в игру: как раньше — без вклада, мир не изменился",
          r2.status_code == 200 and "campaign" not in r2.json() and storage.load_campaign(cid) == shot, r2.text[:200])

    async def second(history, **kw):
        yield "ВТОРОЙ ИТОГ"

    asks = len(ASKS)
    with model(second):
        r3 = _finish(tc, g)
    again = storage.load_campaign(cid)
    check("повторное завершение: итог, наследие и канон обновлены по id партии — без дублей",
          r3.status_code == 200 and len(ASKS) == asks + 1 and len(again["chronicle"]) == 1
          and again["chronicle"][0]["text"] == "ВТОРОЙ ИТОГ" and len(again["legacy"]) == 1
          and len(again["lore"]) == 2 and len(again["codex"]) == 3
          and r3.json()["campaign"]["lore_added"] == 0 and r3.json()["campaign"]["lore_updated"] == 0,
          f"итогов {len(again['chronicle'])} {again['chronicle']}, наследие {len(again['legacy'])}, знаний {len(again['lore'])}, "
          f"кодекс {len(again['codex'])}, вызовов {len(ASKS) - asks}, вклад {r3.json().get('campaign')}"[:700])

    async def broken(history, **kw):
        raise LLMError("движок лёг")
        yield  # noqa: B901 — делающий генератор

    asks = len(ASKS)
    dead = _story_party("Гибель героя", hp=0, hero="Тим")
    _world_for(dead)
    with model(broken):
        r4 = _finish(tc, dead)
    c4 = storage.load_campaign(storage.load(dead["id"])["campaign_id"])
    fb = r4.json().get("campaign", {})
    check("сбой модели: партия всё равно завершена, итог записан кратко и помечен запасным",
          r4.status_code == 200 and fb.get("summary_source") == "fallback" and len(ASKS) == asks + 1
          and bool(c4["chronicle"]) and c4["chronicle"][0]["source"] == "fallback"
          and "Тим" in fb.get("summary", "") and fb.get("summary") == c4["chronicle"][0]["text"],
          f"{r4.status_code} {str(fb)[:300]} {c4['chronicle']}")
    check("сбой модели: запасной итог говорит о ходе дел без мастера — квесты и ходы",
          "выполнено 1" in fb.get("summary", "") and "Ходов: 2" in fb.get("summary", ""), fb.get("summary"))
    check("погибший герой (здоровье 0) оставляет наследие «пал»",
          bool(c4["legacy"]) and c4["legacy"][0]["fate"] == "пал" and c4["legacy"][0]["name"] == "Тим", str(c4["legacy"]))

    async def slow(history, **kw):
        await asyncio.sleep(1.0)
        yield "поздно"

    asks = len(ASKS)
    late = _story_party("Долий итог")
    _world_for(late)
    keep = camp.LEGACY_TIMEOUT
    camp.LEGACY_TIMEOUT = 0.05
    try:
        with model(slow):
            r5 = _finish(tc, late)
    finally:
        camp.LEGACY_TIMEOUT = keep
    check("таймаут модели: мастер думает дольше лимита — краткий итог, партия завершена",
          r5.status_code == 200 and r5.json()["campaign"]["summary_source"] == "fallback", r5.text[:200])
    check("лимит ожидания итога — с запасом к живому замеру (итог без рассуждений пишется 43–57 с на Qwen3.8-27B)",
          camp.LEGACY_TIMEOUT >= 60, f"LEGACY_TIMEOUT={camp.LEGACY_TIMEOUT}")

    def stalling(part: str):
        """Мастер начал писать и умолк: слова приходят, потом тишина до самого лимита."""
        async def gen(history, **kw):
            for word in part.split(" "):
                yield word + " "
            await asyncio.sleep(1.0)
        return gen

    # живой замер 25.12.2026: на думающей модели итог пишется дольше лимита — написанное
    # до обрыва не выбрасывается, если в нём есть целые предложения
    head = "Вея, капитан полуэльф, зажгла маяк Рифа и отремонтировала насосы."
    for part, want, src in ((head + " Ключ так и не найден.", head + " Ключ так и не найден.", "cut"),
                            (head + " Ключ лежал под лестни", head, "cut"),
                            (head.replace(".", "…") + " Ключ лежал под лестни", head.replace(".", "…"), "cut"),
                            ("«" + head + "» Ключ лежал под лестни", "«" + head + "»", "cut"),
                            ("Маяк горит. Дальше мастер умолк на с", "", "fallback"),
                            ("Вея зажгла маяк и вернулась в гавань. Ключ лежал под лестни", "", "fallback"),   # 37 знаков — ниже порога
                            ("Вея пришла в гавань и осмотрелась, но", "", "fallback")):
        late = _story_party(f"Обрыв итога: {part[:12]}")
        _world_for(late)
        camp.LEGACY_TIMEOUT = 0.05
        try:
            with model(stalling(part)):
                r7 = _finish(tc, late)
        finally:
            camp.LEGACY_TIMEOUT = keep
        got = (r7.json().get("campaign") or {}) if r7.status_code == 200 else {}
        book = storage.load_campaign(storage.load(late["id"])["campaign_id"])
        same = bool(book["chronicle"]) and book["chronicle"][0]["source"] == got.get("summary_source") \
            and book["chronicle"][0]["text"] == got.get("summary")
        check(f"таймаут, мастер не договорил («{part[-14:]}»): "
              + ("написанное сохранено целыми предложениями с источником cut" if src == "cut" else "целых предложений нет — запасной итог"),
              r7.status_code == 200 and got.get("summary_source") == src
              and (got.get("summary") == want if src == "cut" else "Вея" in got.get("summary", "") and "Ходов: 2" in got.get("summary", ""))
              and same, f"{got.get('summary_source')} | {str(got.get('summary'))[:200]} | {book['chronicle']}")

    async def blank(history, **kw):
        yield "   "

    asks = len(ASKS)
    quiet = _story_party("Пустой ответ")
    _world_for(quiet)
    with model(blank):
        r6 = _finish(tc, quiet)
    check("пустой ответ модели (лимит ушёл на рассуждения) — краткий итог",
          r6.status_code == 200 and r6.json()["campaign"]["summary_source"] == "fallback"
          and bool(r6.json()["campaign"]["summary"]), r6.text[:200])

    async def huge(history, **kw):
        yield "я" * 5000

    asks = len(ASKS)
    big = _story_party("Длинный итог")
    _world_for(big)
    with model(huge):
        r7 = _finish(tc, big)
    check("итог длиннее предела обрезан",
          r7.status_code == 200 and len(r7.json()["campaign"]["summary"]) == camp.LEGACY_MAX, str(len(r7.json().get("campaign", {}).get("summary", ""))))

    bare = storage.new_game("Без героя", "dark_fantasy")
    storage.save(bare)   # new_game на диск не пишет
    _world_for(bare)
    asks = len(ASKS)
    r8 = _finish(tc, bare)
    check("партия без героя и истории: вклад только каноном, модель не зовётся, наследия и итога нет",
          r8.status_code == 200 and len(ASKS) == asks and r8.json()["campaign"]["legacy"] is None
          and r8.json()["campaign"]["summary"] == "" and r8.json()["campaign"]["summary_source"] == "none"
          and storage.load_campaign(storage.load(bare["id"])["campaign_id"])["chronicle"] == [], r8.text[:300])

    together = _story_party("Вместе", hero="Вед")
    together["companion"] = {"name": "Тим", "personality": "ворчит"}
    together["mp"] = {"invite_token": "токен-1", "round": 3, "pending": [], "players": [
        {"player_id": "p1", "secret": "s1", "name": "Вед", "is_host": True, "hero": None},
        {"player_id": "p2", "secret": "s2", "name": "Лена", "is_host": False, "hero": {"name": "Яса"}},
        {"player_id": "p3", "secret": "s3", "name": "Зритель", "is_host": False, "hero": None, "spectator": True}]}
    storage.save(together)
    _world_for(together)
    r9 = _finish(tc, together)
    heirs = storage.load_campaign(storage.load(together["id"])["campaign_id"])["legacy"]
    check("спутники героя — в наследии: герои гостей мультиплеера и спутник партии, без ведущего и наблюдателей",
          r9.status_code == 200 and heirs[0]["name"] == "Вед" and heirs[0]["companions"] == ["Тим", "Яса"], str(heirs))

    alone = _story_party("Одиночная")
    asks = len(ASKS)
    r10 = _finish(tc, alone)
    check("самостоятельная партия: завершение как раньше — без вклада и вызова модели",
          r10.status_code == 200 and "campaign" not in r10.json() and len(ASKS) == asks, r10.text[:200])
    lost = _story_party("Пропавший мир")
    lost["campaign_id"] = "000000000000"
    storage.save(lost)
    r11 = _finish(tc, lost)
    check("мир кампании пропал: партия завершается как самостоятельная",
          r11.status_code == 200 and "campaign" not in r11.json() and len(ASKS) == asks, r11.text[:200])

    keep_lore, keep_codex = camp.CAMPAIGN_LORE, camp.CAMPAIGN_CODEX
    camp.CAMPAIGN_LORE, camp.CAMPAIGN_CODEX = 3, 3
    try:
        full = _story_party("Полный мир")
        _world_for(full, lore=[{"title": f"Старое {i}", "keywords": [f"старое {i}"], "content": "Текст."} for i in range(3)],
                    codex=[{"id": f"o{i}", "kind": "item", "title": f"Старая вещь {i}", "text": "Текст."} for i in range(3)])
        r12 = _finish(tc, full)
        c12 = storage.load_campaign(storage.load(full["id"])["campaign_id"])
        check("канон полон: новые записи сверх предела не добавляются, совпавшие обновляются",
              r12.status_code == 200 and len(c12["lore"]) == 3 and len(c12["codex"]) == 3
              and r12.json()["campaign"]["lore_added"] == 0 and r12.json()["campaign"]["codex_added"] == 0
              and len(c12["chronicle"]) == 1, f"{r12.status_code} {len(c12['lore'])} {len(c12['codex'])}")
    finally:
        camp.CAMPAIGN_LORE, camp.CAMPAIGN_CODEX = keep_lore, keep_codex
    check("вклад: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


# ---------- пункт 5: экран кампании — чтение книги мира и правка ----------
GONE = "bbbbbbbbbbbb"   # член кампании, файл партии которого удалён


def _screen_world() -> tuple[str, dict, dict, dict]:
    """Кампания с двумя живыми партиями (одна вне журнала — как после восстановления из бэкапа),
    одним пропавшим членом, итогами, наследием и каноном."""
    from app import campaign as camp
    live = _story_party("Первый рассказ", hero="Вея")
    cid = _world_for(live)["id"]
    c = storage.load_campaign(cid)
    c["games"] = [{"id": live["id"], "title": "Первый рассказ", "added_at": "2026-12-24T12:00:00"},
                  {"id": GONE, "title": "Удалённый рассказ", "added_at": "2026-12-24T12:00:00"}]
    c["chronicle"] = [_entry(live["id"], "Старый итог.", title="Первый рассказ"),
                      _entry(GONE, "Итог удалённой партии.", title="Удалённый рассказ")]
    c["legacy"] = [_legacy(live["id"], "Вея"), _legacy(GONE, "Тим")]
    c["lore"] = camp.canon_lore([{"title": "Лариса", "keywords": ["лариса"], "content": "Следит за насосами."}])
    c["codex"] = camp.canon_codex([{"id": "k1", "kind": "location", "title": "Маяк", "text": "На скале."}])
    storage.save_campaign(c)
    stray = _join_world(_story_party("Возвращённый рассказ", hero="Яса"), c)
    return cid, storage.load(live["id"]), stray, c


def t10_screen_api(tc: TestClient) -> None:
    from app import campaign as camp
    _clean()
    cid, live, stray, c = _screen_world()
    r = tc.get(f"/api/campaigns/{cid}")
    body = r.json() if r.status_code == 200 else {}
    parts = body.get("parties", [])
    check("экран: 200 и три части — кампания, живые партии, пропавшие члены",
          r.status_code == 200 and set(body) == {"campaign", "parties", "missing"}, f"{r.status_code} {list(body)} {r.text[:200]}")
    check("экран: партии — живые сведения из самих партий (заголовок, герой, статус, ходы), включая ту, что вне журнала",
          sorted(p["id"] for p in parts) == sorted([live["id"], stray["id"]])
          and {p["hero"] for p in parts} == {"Вея", "Яса"} and {p["status"] for p in parts} == {"active"}
          and {p["messages"] for p in parts} == {4} and {p["title"] for p in parts} == {"Первый рассказ", "Возвращённый рассказ"}
          and all(set(p) == {"id", "title", "hero", "status", "messages", "updated_at"} for p in parts), str(parts)[:400])
    check("экран: член без файла партии назван пропавшим — по заголовку из журнала",
          body.get("missing") == [{"id": GONE, "title": "Удалённый рассказ"}], str(body.get("missing")))
    check("экран: книга мира отдаётся целиком — канон, летопись, наследие",
          body.get("campaign", {}).get("chronicle") == c["chronicle"] and body["campaign"].get("legacy") == c["legacy"]
          and len(body["campaign"].get("lore", [])) == 1 and len(body["campaign"].get("codex", [])) == 1, str(body.get("campaign", {}))[:300])
    check("экран: неизвестная кампания и id не той формы — 404",
          tc.get("/api/campaigns/000000000000").status_code == 404 and tc.get("/api/campaigns/zzz").status_code == 404)

    # канон знаний — весь списком, как знания партии
    r = tc.put(f"/api/campaigns/{cid}/lore", json={"lore": [
        {"title": "Маяк", "keywords": ["маяк"], "content": "Гаснет по ночам.", "enabled": True, "pinned": True}, "мусор",
        {"title": "", "content": "пусто"},
        {"title": "Лариса", "keywords": ["лариса"], "content": "Следит за насосами и насосами.", "enabled": False,
         "pinned": False, "portrait": "card_ab12cd34.png", "anchor": "braid, green cloak"}]})
    saved = storage.load_campaign(cid)
    check("канон знаний: сохраняется нормализованным — закреплённые первыми, с портретом и якорем, мусор пропущен",
          r.status_code == 200 and [e["title"] for e in saved["lore"]] == ["Маяк", "Лариса"]
          and saved["lore"][1]["portrait"] == "card_ab12cd34.png" and saved["lore"][1]["anchor"] == "braid, green cloak"
          and saved["lore"][1]["enabled"] is False and saved["lore"][0]["pinned"] is True, f"{r.status_code} {r.text[:200]}")
    fresh = tc.post(f"/api/campaigns/{cid}/games", json={}).json()
    check("канон знаний: правка доходит до новой партии — закреплённая запись у неё всегда в контексте",
          "Гаснет по ночам." in m._history(storage.load(fresh["id"]))[0]["content"], "")
    keep = camp.CAMPAIGN_LORE
    camp.CAMPAIGN_LORE = 3
    try:
        r2 = tc.put(f"/api/campaigns/{cid}/lore", json={"lore": [{"title": f"Знать {i}", "keywords": [f"знать {i}"], "content": "Текст."} for i in range(6)]})
    finally:
        camp.CAMPAIGN_LORE = keep
    check("канон знаний: сверх предела не растёт", r2.status_code == 200 and len(storage.load_campaign(cid)["lore"]) == 3, str(len(storage.load_campaign(cid)["lore"])))
    check("канон знаний: неизвестная кампания — 404, тело без списка — 422",
          tc.put("/api/campaigns/000000000000/lore", json={"lore": []}).status_code == 404
          and tc.put(f"/api/campaigns/{cid}/lore", json={}).status_code == 422)

    r = tc.put(f"/api/campaigns/{cid}/codex", json={"codex": [
        {"id": "k1", "kind": "location", "title": "Маяк", "text": "На скале, над гаванью.", "first_chapter": "ab12cd34"},
        {"kind": "item", "title": "Медный ключ", "text": "От люка."}, {"kind": "чушь", "title": "мусор"}]})
    saved = storage.load_campaign(cid)
    check("канон кодекса: сохраняется нормализованным — без глав партии, новые записи получают id, мусор пропущен",
          r.status_code == 200 and [(e["title"], e["text"], e["first_chapter"]) for e in saved["codex"]]
          == [("Маяк", "На скале, над гаванью.", ""), ("Медный ключ", "От люка.", "")] and len(saved["codex"][1]["id"]) == 8, str(saved["codex"])[:300])

    r = tc.put(f"/api/campaigns/{cid}/chronicle/{live['id']}", json={"text": "  Поправленный итог: маяк горит.  "})
    ent = next((e for e in storage.load_campaign(cid)["chronicle"] if e["game_id"] == live["id"]), {})
    check("летопись мира: итог правится, обрезается по краям и помечается ручным",
          r.status_code == 200 and ent.get("text") == "Поправленный итог: маяк горит." and ent.get("source") == "manual"
          and ent.get("title") == "Первый рассказ", f"{r.status_code} {ent}")
    check("летопись мира: правленый итог виден в промпте других партий мира",
          "Поправленный итог: маяк горит." in m._history(storage.load(stray["id"]))[0]["content"], "")
    long = tc.put(f"/api/campaigns/{cid}/chronicle/{live['id']}", json={"text": "я" * 5000})
    check("летопись мира: пустой итог — 400, чужая запись — 404, длинный режется до предела",
          tc.put(f"/api/campaigns/{cid}/chronicle/{live['id']}", json={"text": "   "}).status_code == 400
          and tc.put(f"/api/campaigns/{cid}/chronicle/000000000000", json={"text": "x"}).status_code == 404
          and long.status_code == 200 and len(long.json()["chronicle"][0]["text"]) == camp.LEGACY_MAX, f"{long.status_code} {long.text[:160]}")
    r = tc.delete(f"/api/campaigns/{cid}/chronicle/{live['id']}")
    check("летопись мира: запись убирается; повторно — 404",
          r.status_code == 200 and [e["game_id"] for e in storage.load_campaign(cid)["chronicle"]] == [GONE]
          and tc.delete(f"/api/campaigns/{cid}/chronicle/{live['id']}").status_code == 404, r.text[:200])

    r = tc.put(f"/api/campaigns/{cid}/legacy/{live['id']}", json={"name": " Вея Гаванская ", "race": "полуэльф", "class": "капитан",
                                                                   "level": "7", "fate": "стала смотрительницей маяка"})
    hero = next((h for h in storage.load_campaign(cid)["legacy"] if h["game_id"] == live["id"]), {})
    check("наследие: правится по полям (class — как в листе героя), уровень читается из строки",
          r.status_code == 200 and (hero.get("name"), hero.get("race"), hero.get("class"), hero.get("level"), hero.get("fate"))
          == ("Вея Гаванская", "полуэльф", "капитан", 7, "стала смотрительницей маяка") and hero.get("companions") == [], f"{r.status_code} {hero}")
    hi = tc.put(f"/api/campaigns/{cid}/legacy/{live['id']}", json={"level": 500})
    bad = tc.put(f"/api/campaigns/{cid}/legacy/{live['id']}", json={"level": "abc"})
    check("наследие: уровень выше предела обрезается до 99, не число — не трогается",
          hi.status_code == 200 and hi.json()["legacy"][0]["level"] == 99 and bad.status_code == 200
          and bad.json()["legacy"][0]["level"] == 99, f"{hi.text[:160]} {bad.text[:160]}")
    check("наследие: пустое имя — 400, чужой герой — 404",
          tc.put(f"/api/campaigns/{cid}/legacy/{live['id']}", json={"name": "  "}).status_code == 400
          and tc.put(f"/api/campaigns/{cid}/legacy/000000000000", json={"name": "x"}).status_code == 404)
    r = tc.delete(f"/api/campaigns/{cid}/legacy/{live['id']}")
    check("наследие: запись убирается; повторно — 404",
          r.status_code == 200 and [h["game_id"] for h in storage.load_campaign(cid)["legacy"]] == [GONE]
          and tc.delete(f"/api/campaigns/{cid}/legacy/{live['id']}").status_code == 404, r.text[:200])

    r = tc.patch(f"/api/campaigns/{cid}", json={"title": "  Круг земли  ", "description": "Мир соли и ветра."})
    saved = storage.load_campaign(cid)
    check("мир: имя и описание правятся, имя мира — и в сеттинге для новых партий",
          r.status_code == 200 and saved["title"] == "Круг земли"
          and saved["setting"] == {"name": "Круг земли", "description": "Мир соли и ветра."}, f"{r.status_code} {r.text[:200]}")
    check("мир: новое имя видно в лобби — в сводках кампаний и в списке партий",
          storage.list_campaigns()[0]["title"] == "Круг земли" and {x["campaign"] for x in storage.list_games()} == {"Круг земли"}, "")
    long = tc.patch(f"/api/campaigns/{cid}", json={"description": "д" * 3000})
    later = tc.post(f"/api/campaigns/{cid}/games", json={}).json()
    check("мир: пустое имя — 400, описание режется до 2000 и уходит новым партиям, пустое тело — 422",
          tc.patch(f"/api/campaigns/{cid}", json={"title": "  "}).status_code == 400 and long.status_code == 200
          and len(long.json()["setting"]["description"]) == 2000 and later["setting"] == {"name": "Круг земли", "description": "д" * 2000}
          and tc.patch(f"/api/campaigns/{cid}", json={}).status_code == 422, f"{long.status_code} {str(later.get('setting'))[:120]}")
    check("экран: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


# ---------- пункт 6: карточка мира кампании ----------
def t11_card(tc: TestClient) -> None:
    from urllib.parse import quote
    from app import campaign as camp
    _clean()
    c = _world_for(_story_party("Рассказ первый", hero="Вея"))
    cid = c["id"]
    c["title"] = "Тихая гавань"
    c["setting"] = {"name": "Тихая гавань", "description": "Мир гавани: соль, ветер и маяк."}
    c["mode"] = "novel"
    c["lore"] = camp.canon_lore([
        {"title": "Лариса", "keywords": ["лариса"], "content": "Следит за насосами.", "portrait": "card_ab12cd34.png", "anchor": "braid, green cloak"},
        {"title": "Маяк", "keywords": ["маяк"], "content": "Гаснет по ночам.", "enabled": False, "pinned": True},
        {"title": "Тим", "keywords": ["тим"], "content": "Кроткий вор."}])
    c["codex"] = camp.canon_codex([{"id": "k1", "kind": "location", "title": "Маяк", "text": "На скале."},
                                   {"kind": "item", "title": "Медный ключ", "text": "От люка."}])
    c["chronicle"] = [_entry(c["games"][0]["id"], "Итог первого рассказа.")]
    c["legacy"] = [_legacy(c["games"][0]["id"], "Вея")]
    storage.save_campaign(c)
    r = tc.get(f"/api/campaigns/{cid}/export/card")
    card = r.json() if r.status_code == 200 else {}
    lore = card.get("lore") if isinstance(card.get("lore"), list) else []
    check("карточка мира: формат skazitel-card-1 — имя, описание, режим и весь канон знаний",
          r.status_code == 200 and card.get("format") == "skazitel-card-1" and card.get("title") == "Тихая гавань"
          and card.get("description") == "Мир гавани: соль, ветер и маяк." and card.get("mode") == "novel"
          and len(lore) == 3, f"{r.status_code} {str(card)[:300]}")
    check("карточка мира: знания — переносимой формы (заголовок, ключи, текст, флаги), закреплённые первыми; портрет и якорь не уходят — файлы остаются на своей машине",
          len(lore) == 3 and lore[0] == {"title": "Маяк", "keywords": ["маяк"], "content": "Гаснет по ночам.", "enabled": False, "pinned": True}
          and set(lore[1]) == {"title", "keywords", "content", "enabled", "pinned"}
          and lore[1]["title"] == "Лариса" and lore[1]["enabled"] is True and lore[1]["pinned"] is False, str(lore)[:300])
    check("карточка мира: кодекс — род, название и описание; без глав партии и пометок источника",
          card.get("codex") == [{"kind": "location", "title": "Маяк", "text": "На скале."},
                                {"kind": "item", "title": "Медный ключ", "text": "От люка."}], str(card.get("codex")))
    check("карточка мира: уходит мир, а не его история — только шесть полей, без летописи, наследия, членов и стоп-тем",
          set(card) == {"format", "title", "description", "mode", "lore", "codex"}, str(sorted(card)))
    cd = r.headers.get("content-disposition", "")
    check("карточка мира отдаётся файлом — имя из названия мира, кириллица — в filename*",
          cd.startswith("attachment;") and f"filename*=UTF-8''card-{quote('Тихая-гавань')}.json" in cd, cd)
    c["codex"] = []
    storage.save_campaign(c)
    card2 = tc.get(f"/api/campaigns/{cid}/export/card").json()
    check("карточка мира: пустой кодекс — поля codex нет (оно необязательное)", "codex" not in card2, str(sorted(card2)))
    check("карточка мира: неизвестная кампания — 404", tc.get("/api/campaigns/000000000000/export/card").status_code == 404)

    # импорт с флажком «начать кампанию» (карточка — та же, что даёт экспорт, с мусором в кодексе)
    big = [{"title": f"Знать {i}", "keywords": [f"знать {i}"], "content": f"Факт {i}.", "pinned": i == 59} for i in range(60)]
    r = tc.post("/api/import/card", json={"card": {
        "format": "skazitel-card-1", "title": "Круг земли", "description": "Мир соли и ветра.", "mode": "hardcore",
        "lore": big, "codex": [{"kind": "location", "title": "Маяк", "text": "На скале."}, {"kind": "item", "title": "Медный ключ", "text": "От люка."},
                               {"kind": "чушь", "title": "мусор"}, "мусор"]}, "campaign": True})
    g = r.json()
    world = storage.load_campaign(g.get("campaign_id") or "") or {}
    check("импорт с флажком: партия создана, названа миром и вписана в новую кампанию; ответ называет мир",
          r.status_code == 200 and g.get("campaign_title") == "Круг земли" and world.get("title") == "Круг земли"
          and g.get("setting", {}).get("name") == "Круг земли" and g.get("mode") == "hardcore"
          and [m["id"] for m in world.get("games", [])] == [g.get("id")], f"{r.status_code} {str(g)[:200]}")
    check("…канон кампании берёт из карточки всё — 60 знаний (партия столько не вмещает) и кодекс без мусора",
          len(world.get("lore", [])) == 60 and world["lore"][0]["title"] == "Знать 59" and world["lore"][0]["pinned"] is True
          and [e["title"] for e in world.get("codex", [])] == ["Маяк", "Медный ключ"]
          and set(world["codex"][0]) == {"id", "kind", "title", "text", "first_chapter", "source"} and world["codex"][0]["first_chapter"] == ""
          and world.get("setting", {}).get("description") == "Мир соли и ветра.", str(world.get("codex"))[:200])
    check("…партия — первый рассказ с копией канона: 50 знаний, закреплённые первыми; кодекс — копия канона",
          len(g.get("lore", [])) == 50 and g["lore"][0]["title"] == "Знать 59" and g["lore"][0]["pinned"] is True
          and len(g.get("codex", [])) == 2, f"{len(g.get('lore', []))} {str(g.get('lore', [])[:1])[:120]}")
    check("…у копии знаний те же поля, что у любой партии кампании — портрет и якорь пусты",
          set(g["lore"][0]) == {"title", "keywords", "content", "enabled", "pinned", "portrait", "anchor"}
          and g["lore"][0]["portrait"] == "" and g["lore"][0]["anchor"] == "", str(g.get("lore", [{}])[0]))
    check("…в промпте первой партии мира ещё нет летописи и наследия — блок мира пуст",
          "ЛЕТОПИСЬ МИРА" not in m._history(storage.load(g["id"]))[0]["content"], "")
    r = tc.post("/api/import/card", json={"card": {"title": "Эльдория", "description": "описание мира тут", "lore": {
        "entries": {"0": {"title": "Эльдория", "content": "королевство"}, "1": {"title": "Тень", "content": "гильдия"}}}}, "campaign": True})
    g2 = r.json()
    w2 = storage.load_campaign(g2.get("campaign_id") or "") or {}
    check("…лорбук внешнего формата в поле lore — канон из его записей",
          r.status_code == 200 and [e["title"] for e in w2.get("lore", [])] == ["Эльдория", "Тень"] and len(g2.get("lore", [])) == 2,
          str(w2.get("lore"))[:200])
    r = tc.post("/api/import/card", json={"card": {"title": "Сам", "description": "самостоятельный мир без кампании", "codex": "не список"}})
    g3 = r.json()
    check("без флажка партия самостоятельная, как прежде: campaign_id пуст, ответ без мира, испорченное поле codex пропущено",
          r.status_code == 200 and g3.get("campaign_id") == "" and "campaign_title" not in g3 and g3.get("codex", []) == []
          and len(storage.list_campaigns()) == 3, f"{r.status_code} {str(g3)[:160]}")
    r = tc.post("/api/import/card", json={"card": {"title": "Одиночный", "description": "мир с кодексом, но без кампании",
                                                   "codex": [{"kind": "item", "title": "Ключ", "text": "От люка."}]}})
    g4 = r.json()
    check("самостоятельной партии кодекс карточки тоже достаётся — необязательное поле читается в обоих путях",
          r.status_code == 200 and [e["title"] for e in g4.get("codex", [])] == ["Ключ"] and g4.get("campaign_id") == "", str(g4.get("codex"))[:160])
    check("кривая карточка с флажком — тот же отказ, кампания не заводится",
          tc.post("/api/import/card", json={"card": {"title": "x", "description": "мало"}, "campaign": True}).status_code == 400
          and len(storage.list_campaigns()) == 3, "")

    # туда и обратно
    back = tc.post("/api/import/card", json={"card": card, "campaign": True}).json()
    w = storage.load_campaign(back.get("campaign_id") or "") or {}
    check("туда и обратно: карточка кампании, импортированная с флажком, даёт тот же мир — имя, описание, режим, знания с флагами, кодекс; история не переносится",
          w.get("title") == "Тихая гавань" and w["setting"]["description"] == "Мир гавани: соль, ветер и маяк." and w["mode"] == "novel"
          and [(e["title"], e["content"], e["enabled"], e["pinned"]) for e in w.get("lore", [])]
          == [("Маяк", "Гаснет по ночам.", False, True), ("Лариса", "Следит за насосами.", True, False), ("Тим", "Кроткий вор.", True, False)]
          and [(e["kind"], e["title"], e["text"]) for e in w.get("codex", [])]
          == [("location", "Маяк", "На скале."), ("item", "Медный ключ", "От люка.")]
          and not w["chronicle"] and not w["legacy"], str(w)[:300])
    check("карточка: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


# ---------- пункт 7: границы — архив, удаление партии, удаление кампании ----------
def t12_bounds(tc: TestClient) -> None:
    from app import campaign as camp
    _clean()
    live = _story_party("Первый рассказ", hero="Вея")
    cid = _world_for(live)["id"]
    c = storage.load_campaign(cid)
    c["chronicle"] = [_entry(live["id"], "Итог первого рассказа.")]
    c["legacy"] = [_legacy(live["id"], "Вея")]
    c["lore"] = camp.canon_lore([{"title": "Маяк", "keywords": ["маяк"], "content": "Гаснет по ночам.", "pinned": True}])
    storage.save_campaign(c)
    ZIP = {"Content-Type": "application/zip"}

    # архив: партия из архива самостоятельная, кампания остаётся дома
    r = tc.post("/api/import/archive", content=tc.get(f"/api/games/{live['id']}/export/archive").content, headers=ZIP)
    got = r.json()
    check("архив: партия из архива кампании импортируется самостоятельной — campaign_id пуст, ответ помечает отрыв",
          r.status_code == 200 and got.get("campaign_id") == "" and got.get("campaign_detached") is True and got.get("id") != live["id"],
          f"{r.status_code} {str(got)[:200]}")
    check("архив: книга мира не затронута — новый id в члены не вписан, в списке партий мира нет",
          [x["id"] for x in storage.load_campaign(cid)["games"]] == [live["id"]]
          and next((x for x in storage.list_games() if x["id"] == got.get("id")), {}).get("campaign", "есть") == "", "")
    check("архив: в промпте импортированной партии нет летописи чужого мира", "Итог первого рассказа." not in _system(storage.load(got["id"])) if r.status_code == 200 else False, "")
    solo = _story_party("Одиночная", hero="Тим")
    r = tc.post("/api/import/archive", content=tc.get(f"/api/games/{solo['id']}/export/archive").content, headers=ZIP)
    check("архив самостоятельной партии: отрывать нечего — пометки нет", r.status_code == 200 and r.json().get("campaign_detached") is False, r.text[:160])

    # удаление партии: наследие и итог остаются в книге мира
    r = tc.delete(f"/api/games/{live['id']}")
    book = storage.load_campaign(cid)
    screen = tc.get(f"/api/campaigns/{cid}").json()
    check("удаление партии не трогает книгу мира — итог, наследие и канон на месте",
          r.status_code == 200 and [e["text"] for e in book["chronicle"]] == ["Итог первого рассказа."]
          and [h["name"] for h in book["legacy"]] == ["Вея"] and [e["title"] for e in book["lore"]] == ["Маяк"], str(book)[:200])
    check("удалённая партия названа пропавшей на экране мира — по журналу, без живых сведений",
          screen.get("parties") == [] and screen.get("missing") == [{"id": live["id"], "title": "Первый рассказ"}], str(screen)[:200])
    check("удаление единственной партии не удаляет кампанию — мир ждёт новых героев",
          [x["id"] for x in storage.list_campaigns()] == [cid], "")
    fresh = tc.post(f"/api/campaigns/{cid}/games", json={}).json()
    system = _system(storage.load(fresh["id"]))
    check("итог и наследие удалённой партии по-прежнему в промпте новых партий мира",
          "Итог первого рассказа." in system and "Вея" in system, system[-300:])

    # удаление кампании: партии отвязываются, но остаются
    second = _join_world(_story_party("Второй рассказ", hero="Тим"), c)
    stray = _join_world(_story_party("Восстановленный", hero="Яса"), c)   # вне журнала — как после бэкапа
    picture = _portrait(second, "portrait_000000_000001.png")
    r = tc.delete(f"/api/campaigns/{cid}")
    check("удаление кампании: книга удалена, все её партии — и вне журнала — стали самостоятельными; ответ называет мир и число партий",
          r.status_code == 200 and r.json() == {"ok": True, "title": "Тихая гавань", "detached": 3}
          and storage.load_campaign(cid) is None
          and [storage.load(x["id"])["campaign_id"] for x in (second, stray, fresh)] == ["", "", ""], f"{r.status_code} {r.text[:160]}")
    check("удаление кампании: партии целы — файлы, знания, кодекс и картинки на месте",
          all(storage.load(x["id"]) for x in (second, stray, fresh)) and [e["title"] for e in storage.load(fresh["id"])["lore"]] == ["Маяк"]
          and picture.is_file(), "")
    system = _system(storage.load(fresh["id"]))
    check("после удаления кампании в промпте бывших партий нет ни летописи мира, ни наследия",
          "Итог первого рассказа." not in system and "Вея" not in system and "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ" not in system, system[-300:])
    check("бывшие партии в списке — самостоятельные, без названия мира; сводок кампаний больше нет",
          {x["campaign"] for x in storage.list_games() if x["id"] in {second["id"], stray["id"], fresh["id"]}} == {""}
          and storage.list_campaigns() == [], "")
    check("удаление кампании: экран мира и выгрузка карточки отвечают 404; повторно и с id не той формы — 404",
          tc.get(f"/api/campaigns/{cid}").status_code == 404 and tc.get(f"/api/campaigns/{cid}/export/card").status_code == 404
          and tc.delete(f"/api/campaigns/{cid}").status_code == 404 and tc.delete("/api/campaigns/zzz").status_code == 404)
    r = tc.put(f"/api/games/{fresh['id']}/finish", json={"finished": True})
    check("завершение партии, чью кампанию удалили, проходит как у самостоятельной — мир не воскресает",
          r.status_code == 200 and "campaign" not in r.json() and storage.load_campaign(cid) is None, r.text[:160])
    check("границы: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


# ---------- пункт 8: достижение «Наследник» — две завершённые партии в одной кампании ----------
def t13_heir(tc: TestClient) -> None:
    from app import achievements as achv
    _clean()

    def stat() -> int:
        return storage.gather_stats().get("campaign_finished", -1)

    def ids(resp) -> list[str]:
        return [x["id"] for x in (resp.json().get("achievements") or [])]

    check("метрика «завершённые партии одного мира»: без кампаний — 0", stat() == 0, str(stat()))
    a = _story_party("Первый рассказ", hero="Вея")
    cid = _world_for(a)["id"]
    c = storage.load_campaign(cid)
    b = _join_world(_story_party("Второй рассказ", hero="Тим"), c)
    third = _join_world(_story_party("Третий рассказ", hero="Лен"), c)   # не завершается
    solo = _story_party("Одиночная", hero="Яса")
    d = _story_party("Рассказ другого мира", hero="Пётр")
    other = _world_for(d)["id"]
    check("метрика: незавершённые партии мира не считаются", stat() == 0, str(stat()))
    r = tc.put(f"/api/games/{a['id']}/finish", json={"finished": True})
    check("первая завершённая партия мира «Наследника» не открывает — приходят прежние вехи; метрика — 1",
          "heir" not in ids(r) and "first_finish" in ids(r) and "heir" not in storage.load_unlocked() and stat() == 1, f"{ids(r)} {stat()}")
    tc.put(f"/api/games/{solo['id']}/finish", json={"finished": True})
    check("метрика: завершённая самостоятельная партия её не поднимает", stat() == 1 and "heir" not in storage.load_unlocked(), str(stat()))
    tc.put(f"/api/games/{d['id']}/finish", json={"finished": True})
    check("метрика: завершённые партии разных миров не складываются — берётся лучший мир (1, а не 2)",
          stat() == 1 and "heir" not in storage.load_unlocked(), str(stat()))
    r = tc.put(f"/api/games/{b['id']}/finish", json={"finished": True})
    entry = next((x for x in achv.ACHIEVEMENTS if x["id"] == "heir"), None)
    check("вторая завершённая партия того же мира открывает «Наследника» — в ответе на завершение и в открытых",
          "heir" in ids(r) and storage.load_unlocked().get("heir") is not None
          and achv.evaluate(storage.gather_stats(), storage.load_unlocked()) == [] and stat() == 2, f"{ids(r)} {stat()}")
    check("веха описана по роадмапу: название, условие, метрика, порог 2",
          isinstance(entry, dict) and (entry.get("title"), entry.get("desc"), entry.get("metric"), entry.get("goal"))
          == ("Наследник", "завершить две партии в одной кампании", "campaign_finished", 2), str(entry))
    icons = (ROOT / "app" / "static" / "icons.js").read_text(encoding="utf-8")
    check("иконка вехи есть в наборе — экран достижений рисует её через ic()",
          isinstance(entry, dict) and isinstance(entry.get("icon"), str) and entry["icon"] in icons, str(entry))
    screen = tc.get("/api/achievements").json()["achievements"]
    row = next((x for x in screen if x["id"] == "heir"), {})
    check("экран достижений: «Наследник» на месте — с прогрессом 2 из 2 и датой открытия; следом за «Сагой закрыта»",
          row.get("progress") == 2 and row.get("goal") == 2 and isinstance(row.get("unlocked"), str) and row["unlocked"]
          and [x["id"] for x in screen].index("heir") == [x["id"] for x in screen].index("saga_closed") + 1, str(row))
    r = tc.put(f"/api/games/{b['id']}/finish", json={"finished": False})
    tc.put(f"/api/games/{b['id']}/finish", json={"finished": True})
    check("возврат в игру и повторное завершение не выдают веху дважды", "heir" not in ids(r) and ids(tc.put(f"/api/games/{b['id']}/finish", json={"finished": True})) == [])
    tc.delete(f"/api/campaigns/{cid}")
    check("кампанию удалили: метрика падает до 1 (партии самостоятельные), но открытая веха остаётся открытой",
          stat() == 1 and storage.load_unlocked().get("heir") is not None and third.get("id") is not None, str(stat()))
    check("«Наследник»: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


# ---------- пункт 9: мультиплеер в кампании ----------
HOST = "host-secret"


def _mp_party(cid: str = "", title: str = "Ночь у маяка") -> dict:
    """Партия мультиплеера: ведущий с героем Вед, гость Лена, ИИ-игрок Яса и спутник Берта."""
    g = _story_party(title, hero="Вед")
    if cid:
        g = _join_world(g, storage.load_campaign(cid))
    else:
        _world_for(g)
    g = storage.load(g["id"])
    g["companion"] = {"name": "Берта", "appearance": "старая лучница", "personality": "ворчливая"}
    g["mp"] = {"invite_token": "abcdef012345", "round": 0, "pending": [],
               "players": [{"player_id": "host01", "name": "Вед", "is_host": True, "secret": HOST},
                           {"player_id": "guest1", "name": "Лена", "is_host": False, "secret": "guest-secret",
                            "hero": _hero("Лена")},
                           {"player_id": "ai0001", "name": "Робот", "is_host": False, "ai": True, "hero": _hero("Яса-ИИ")}]}
    storage.save(g)
    return g


def t14_mp(tc: TestClient) -> None:
    from app import campaign as camp
    _clean()
    past = _story_party("Прошлый рассказ", hero="Вея")
    cid = _world_for(past)["id"]
    c = storage.load_campaign(cid)
    c["chronicle"] = [_entry(past["id"], "Маяк погас в ту ночь.")]
    c["legacy"] = [_legacy(past["id"], "Вея")]
    storage.save_campaign(c)
    g = _mp_party(cid)

    # блок мира в раундах — общий _history
    def round_of(pid: str, action: str) -> dict:
        cur = storage.load(g["id"])
        cur["mp"]["pending"] = [{"player_id": pid, "action": action, "ts": len(cur["messages"])}]
        storage.save(cur)
        SEEN.clear()
        return asyncio.run(mp_mod._mp_resolve_round(g["id"]))

    res = round_of("host01", "иду к маяку")
    check("раунд мультиплеера в кампании решён — без настоящей модели", res.get("ok") is True and LEAK["n"] == 0, str(res)[:200])
    check("блок мира доходит до мастера в раунде мультиплеера — общий _history",
          len(SEEN) == 1 and "Маяк погас в ту ночь." in SEEN[0] and "Вея" in SEEN[0] and "НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ" in SEEN[0], str(SEEN)[:200])
    c = storage.load_campaign(cid)
    c["chronicle"][0]["text"] = "Маяк зажгли вновь."
    storage.save_campaign(c)
    res = round_of("guest1", "ищу лодку")
    check("летопись мира читается с диска на каждом раунде: правка между раундами — уже в следующем промпте",
          res.get("ok") is True and len(SEEN) == 1 and "Маяк зажгли вновь." in SEEN[0] and "Маяк погас в ту ночь." not in SEEN[0], str(SEEN)[:200])

    # завершение — действием ведущего
    fin = f"/api/games/{g['id']}/finish"
    codes = [tc.put(fin, json=body).status_code for body in
             ({"finished": True}, {"finished": True, "secret": "guest-secret"}, {"finished": True, "secret": "чужой-секрет"})]
    check("завершение партии мультиплеера — только ведущий: без секрета, с секретом гостя и с чужим — 403, партия в игре",
          codes == [403, 403, 403] and storage.load(g["id"])["status"] == "active", str(codes))

    async def summary(history, **kw):
        yield "Вед и его спутники покинули гавань."

    ASKS.clear()
    with model(summary):
        r = tc.put(fin, json={"finished": True, "secret": HOST})
    body = r.json()
    book = storage.load_campaign(cid)
    hero = next((h for h in book["legacy"] if h["game_id"] == g["id"]), {})
    check("ведущий завершает: партия завершена, мастер подвёл итог партии, мир получил вклад",
          r.status_code == 200 and body.get("status") == "finished" and len(ASKS) == 1
          and body.get("campaign", {}).get("summary") == "Вед и его спутники покинули гавань.", f"{r.status_code} {len(ASKS)} {str(body)[:200]}")
    check("наследие — герой ведущего, а спутники в нём — спутник партии и герои гостей (человек и ИИ)",
          (hero.get("name"), hero.get("companions")) == ("Вед", ["Берта", "Лена", "Яса-ИИ"])
          and "Вед и его спутники покинули гавань." in (hero and str([e["text"] for e in book["chronicle"] if e["game_id"] == g["id"]])), str(hero)[:200])
    other = tc.post(f"/api/campaigns/{cid}/games", json={}).json()
    system = _system(storage.load(other["id"]))
    check("следующий герой мира видит наследие партии мультиплеера — герой ведущего со спутниками-героями гостей",
          "- Вед (эльф, лучник, 3 ур.) — завершил путь · спутники: Берта, Лена, Яса-ИИ" in system, system[-400:])
    check("вернуть в игру тоже может только ведущий: гость — 403, ведущий — партия снова в игре",
          tc.put(fin, json={"finished": False, "secret": "guest-secret"}).status_code == 403
          and tc.put(fin, json={"finished": False, "secret": HOST}).json().get("status") == "active", "")
    check("мультиплеер: настоящая модель не звана ни разу", LEAK["n"] == 0, str(LEAK))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    tc = TestClient(m.app)   # без контекста: lifespan и примиритель движка не поднимаются
    try:
        t1_schema()
        t2_store()
        t3_list_and_games()
        with patched():      # API-группы герметичны: настоящая модель — провал
            t4_start_from_game(tc)
            t5_new_party(tc)
            t6_wizard_flag(tc)
            t7_world_in_prompt(tc)
            t8_world_reaches_model(tc)
            t9_contribute(tc)
            t10_screen_api(tc)
            t11_card(tc)
            t12_bounds(tc)
            t13_heir(tc)
            t14_mp(tc)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКампания: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
