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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

from app import config, storage  # noqa: E402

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


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t1_schema()
        t2_store()
        t3_list_and_games()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКампания: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
