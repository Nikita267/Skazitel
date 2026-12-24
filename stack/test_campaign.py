# -*- coding: utf-8 -*-
"""Кампания (сцена 5): книга мира — общие знания, кодекс, летопись мира и наследие героев.

Наборы проверок растут по пунктам сцены: схема и хранилище (1), начало кампании (2),
мир в промпте (3), вклад при завершении (4), границы (7), достижение (8), мультиплеер (9).
Изоляция: saves_dir уходит во временный каталог до первого обращения к сейвам; вызовы
модели перехвачены — набор не зависит от движка и внешних API.
Запуск: python stack/test_campaign.py"""
from __future__ import annotations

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


@contextmanager
def patched():
    """Подменить вызовы модели в обоих доменах конвейера. Рассказчику — короткий рассказ,
    системный промпт запоминается (SEEN); всё, что мимо фейков, — утечка и провал."""
    async def stream(history, **kw):
        SEEN.append(history[0]["content"])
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
             t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state)
    m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state = stream, leak, no_check, extract
    t.companion_action, t.generate_choices = companion, choices
    mp_mod.decide_check, mp_mod.extract_state = no_check, extract
    try:
        yield
    finally:
        (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
         t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state) = saved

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
    storage.save_campaign(c1)
    c2 = _campaign("Дикий берег")
    _mtime(TMP / "campaigns" / f"{c1['id']}.json", time.time() - 50)
    _mtime(TMP / "campaigns" / f"{c2['id']}.json", time.time() - 10)
    rows = storage.list_campaigns()
    check("кампания: список — свежие сверху", [r["id"] for r in rows] == [c2["id"], c1["id"]], str(rows)[:200])
    row = next((r for r in rows if r["id"] == c1["id"]), {})
    check("кампания: сводка называет мир, режим, число партий, итогов и героев наследия",
          row.get("title") == "Тихая гавань" and row.get("mode") == "novel" and row.get("games") == 1
          and row.get("chronicle") == 1 and row.get("heroes") == ["Гер"] and row.get("lore") == 1, str(row))
    fresh = rows[0]
    check("кампания: сводка свежей — с нулями",
          fresh.get("games") == 0 and fresh.get("chronicle") == 0 and fresh.get("heroes") == []
          and fresh.get("lore") == 0 and bool(fresh.get("updated_at")), str(fresh))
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
    check("старт: обход пути вместо id — 404, файл на месте",
          tc.post("/api/campaigns", json={"game_id": "../../config"}).status_code == 404 and (ROOT / "config.json").exists())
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
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКампания: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
