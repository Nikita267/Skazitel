# -*- coding: utf-8 -*-
"""Версия схемы сейва и миграции в одном месте (app/storage.py).

Сейв без поля schema_version — схема 0: всё, что записано до сцены 4. Такая партия при
чтении доводится до текущей схемы (обязательные поля партии, ключи записей знаний), и
доменному коду больше не нужно дописывать их по месту.
Запуск: python stack/test_save_schema.py"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import tempfile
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


# изоляция до первого обращения к сейвами: набор пишет партии только во временный каталог
TMP = Path(tempfile.mkdtemp(prefix="sf_schema_"))
config.config.saves_dir = TMP

GID = "0123456789ab"
OLD = {  # партия, записанная до волны 1: ни глав, ни лора, ни master_mode, ни версии схемы
    "id": GID, "title": "Старая партия",
    "setting": {"name": "Мир", "description": ""},
    "mode": "classic", "length": "normal",
    "character": {"name": "Гер", "race": "", "class": "", "appearance": "", "personality": "",
                  "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                  "hp": 20, "max_hp": 20, "inventory": ["меч"], "abilities": [], "gold": 5,
                  "level": 1, "stat_points": 0},
    "messages": [{"role": "user", "content": "осмотреться", "ts": 1700000000},
                 {"role": "assistant", "content": "Ты видишь пустой зал.", "ts": 1700000001}],
    "created_at": "2026-11-01T10:00:00", "updated_at": "2026-11-01T10:00:00",
}
KEYS = ["лариса, старшая инженер"]   # так хранился ключ до разбора заголовка по словам


def _write(game: dict) -> Path:
    p = TMP / f"{game['id']}.json"
    p.write_text(json.dumps(game, ensure_ascii=False), encoding="utf-8")
    return p


def _old_with_lore() -> dict:
    return {**copy.deepcopy(OLD), "lore": [
        {"title": "Лариса, старшая инженер", "keywords": list(KEYS), "content": "", "enabled": True}]}


def t1_new_game() -> None:
    g = storage.new_game("Новая", "dark_fantasy", "", "classic", "normal")
    check("новая партия несёт текущую версию схемы",
          g.get("schema_version") == storage.SCHEMA_VERSION == 2, str(g.get("schema_version")))
    check("у новой партии есть каждое поле, которое миграция дописывает старым",
          set(storage._defaults()) <= set(g), str(sorted(set(storage._defaults()) - set(g))))
    check("поля, которых не было в new_game, а код брал напрямую (lore, master_mode) — теперь есть",
          g["lore"] == [] and g["master_mode"] == "ai")


def t2_old_save_upgraded() -> None:
    p = _write(copy.deepcopy(OLD))
    g = storage.load(GID)
    ok = isinstance(g, dict)
    check("сейв без версии схемы читается и получает текущую версию", ok and g.get("schema_version") == storage.SCHEMA_VERSION,
          str(g)[:120])
    check("обязательные поля дописаны", ok and all(k in g for k in storage._defaults()),
          str([k for k in storage._defaults() if k not in g]) if ok else "")
    check("значения по умолчанию: главы, знания мира, режим ведущего",
          ok and g["chapters"] == [] and g["lore"] == [] and g["chapter_size"] == 8 and g["master_mode"] == "ai",
          str({k: g.get(k) for k in ("chapters", "lore", "chapter_size", "master_mode")}) if ok else "")
    check("лист героя не тронут: его необязательные поля (находки, якорь) читаются с запасом",
          ok and g["character"] == OLD["character"], str(g.get("character")) if ok else "")
    check("содержимое партии не изменилось",
          ok and g["title"] == OLD["title"] and g["messages"] == OLD["messages"] and g["setting"] == OLD["setting"])
    shot = copy.deepcopy(g)
    check("миграция идемпотентна: повтор ничего не меняет", storage.migrate(g) == shot and storage.load(GID) == shot)
    check("чтение не переписывает файл — схема сохранится при следующей записи",
          json.loads(p.read_text(encoding="utf-8")) == OLD, "файл изменён при чтении")
    storage.save(g)
    check("запись переносит версию схемы на диск",
          json.loads(p.read_text(encoding="utf-8"))["schema_version"] == storage.SCHEMA_VERSION)


def t3_lore_keywords() -> None:
    for p in TMP.glob("*.json"):
        p.unlink()
    p = _write(_old_with_lore())
    before = p.read_bytes()
    g = storage.load(GID)
    kw = g["lore"][0]["keywords"]
    check("ключи старой записи знаний дополнены по словам заголовка, прежний ключ сохранён",
          "лариса" in kw and "инженер" in kw and KEYS[0] in kw, str(kw))
    check("дополнение ключей не растёт при повторном чтении",
          storage.load(GID)["lore"][0]["keywords"] == kw, str(storage.load(GID)["lore"][0]["keywords"]))
    from fastapi.testclient import TestClient
    import app.main as m
    r = TestClient(m.app).get(f"/api/games/{GID}")     # без контекста: примиритель движка не поднимается
    check("API отдаёт партию с версией схемы и дополненными ключами",
          r.status_code == 200 and r.json()["schema_version"] == storage.SCHEMA_VERSION
          and "лариса" in r.json()["lore"][0]["keywords"], f"статус {r.status_code}")
    check("GET партии больше не переписывает сейв ради дописывания полей", p.read_bytes() == before,
          "файл изменён при GET")


def t4_other_readers() -> None:
    for p in TMP.glob("*.json"):
        p.unlink()
    _write(copy.deepcopy(OLD))
    rows = storage.list_games()
    check("список партий читает старый сейв со значениями по умолчанию",
          len(rows) == 1 and rows[0]["id"] == GID and rows[0]["mode"] == "classic" and rows[0]["favorite"] is False
          and rows[0]["status"] == "active" and rows[0]["messages"] == 2, str(rows))
    st = storage.gather_stats()
    check("сводка по сейвам считает старую партию", st["games"] == 1 and st["turns"] == 1, str(st))
    check("партия без мультиплеера по токену не находится", storage.load_by_invite("нет-токена") is None)
    (TMP / f"{GID}.json").unlink()
    _write({**_old_with_lore(), "mp": {"invite_token": "токен-1", "round": 1}})
    g = storage.load_by_invite("токен-1")
    check("партия по токену приглашения проходит ту же миграцию, мультиплеер не тронут",
          isinstance(g, dict) and g["schema_version"] == storage.SCHEMA_VERSION and g["mp"] == {"invite_token": "токен-1", "round": 1}
          and "лариса" in g["lore"][0]["keywords"], str(g)[:160])


def t5_future_and_broken() -> None:
    newer = {**copy.deepcopy(OLD), "schema_version": storage.SCHEMA_VERSION + 1, "from_newer_app": True}
    _write(newer)
    g = storage.load(GID)
    check("партия из более новой программы не трогается: поля и версия как были",
          g == newer and "lore" not in g, str(g)[:160])
    check("migrate возвращает тот же словарь для партии новой схемы", storage.migrate(g) is g and g == newer)
    check("migrate не падает на не-словаре", storage.migrate(["не партия"]) == ["не партия"])
    (TMP / f"{GID}.json").write_text("[1, 2]", encoding="utf-8")
    check("файл без структуры партии — как битый сейв (None, эндпоинты ответят 404)", storage.load(GID) is None)
    bad = storage.migrate({**copy.deepcopy(OLD), "lore": None, "chapters": "испорчено"})
    check("испорченные поля-списки заменяются пустыми, а не роняют чтение",
          bad["lore"] == [] and bad["chapters"] == [], str((bad["lore"], bad["chapters"])))


def t6_registry() -> None:
    check("в реестре шаг ровно по одному на версию схемы", len(storage.MIGRATIONS) == storage.SCHEMA_VERSION,
          f"{len(storage.MIGRATIONS)} шагов, схема {storage.SCHEMA_VERSION}")
    check("шаги названы по версии, в которую ведут",
          [f.__name__ for f in storage.MIGRATIONS] == [f"_to_v{k + 1}" for k in range(storage.SCHEMA_VERSION)],
          str([f.__name__ for f in storage.MIGRATIONS]))
    check("сейв с явной схемой 0 и сейв без поля проходят одни шаги",
          storage.migrate(copy.deepcopy(OLD)) == storage.migrate({**copy.deepcopy(OLD), "schema_version": 0}))
    fresh = storage.new_game("Новая", "dark_fantasy")
    shot = copy.deepcopy(fresh)
    check("партия текущей схемы не проходит шаги заново", storage.migrate(fresh) == shot)


def t7_domain_code() -> None:
    from app import turn
    for p in TMP.glob("*.json"):
        p.unlink()
    _write(copy.deepcopy(OLD))
    g = storage.load(GID)
    chapters = turn._ensure_chapters(g)
    check("доменный код работает на старом сейве напрямую: глава создаётся",
          len(chapters) == 1 and chapters[0]["title"] == "Глава 1" and g["chapters"] is chapters, str(chapters))
    new = turn._apply_npc_lore(g, {"npc_updates": [{"name": "Лариса, старшая инженер", "note": "Следит за насосами."}]})
    check("знания мира: НПС из нарратива дописывается", new == ["Лариса"] and g["lore"][-1]["title"] == "Лариса", str(new))
    # спутник — не новый НПС: он уже описан у мастера со своим якорем, а запись знаний заводила
    # ему второй, чужой якорь (Nemotron-3.5-Bolt писал спутницу в npc_updates каждый ход)
    g["companion"] = {"name": "Берта", "appearance": "старая лучница", "personality": "ворчливая"}
    lore_before = len(g["lore"])
    new = turn._apply_npc_lore(g, {"npc_updates": [{"name": "Берта", "note": "Настороженный спутник героя"},
                                                   {"name": "Берта, спутница", "note": "ворчит"},
                                                   {"name": "Грид", "note": "Хозяин склада."}]})
    check("знания мира: спутник не заводит запись НПС (и второй якорь) — ни именем, ни «Имя, роль»",
          new == ["Грид"] and len(g["lore"]) == lore_before + 1 and g["lore"][-1]["title"] == "Грид",
          f"{new} {g['lore'][-3:]}")
    # герой соседа в мультиплеере — тоже не новый НПС (его лист у мастера и так есть)
    g["mp"] = {"players": [{"name": "Гость", "hero": {"name": "Кай"}}]}
    new = turn._apply_npc_lore(g, {"npc_updates": [{"name": "Кай", "note": "Гость-маг."}, {"name": "Лариса", "note": "Инженер."}]})
    check("знания мира: герой соседа по мультиплееру не заводит запись НПС, повторно встреченный НПС — не дублируется",
          new == [] and len(g["lore"]) == lore_before + 1, f"{new} {g['lore'][-3:]}")
    new = turn._apply_npc_lore(g, {"npc_updates": [{"name": " кАй" + sep + "маг "}
                                                   for sep in (", ", " — ", " - ", " · ")]})
    check("герой гостя с ролью не дублируется при любом разделителе и регистре",
          new == [] and len(g["lore"]) == lore_before + 1, str(new))
    new = turn._apply_codex(g, {"locations": ["Насосная станция"], "items": []})
    check("кодекс: локация из нарратива дописывается",
          len(new) == 1 and g["codex"][-1]["kind"] == "location", str(new))
    # доменный код: поля партии (не героя и не мультиплеера — у них «нет поля» значит «по умолчанию»)
    bad = re.compile(r"\b(?:game|g|fresh)\.setdefault\(")
    hits = []
    for name in ("games.py", "turn.py", "mp.py"):
        for n, line in enumerate((ROOT / "app" / name).read_text(encoding="utf-8").splitlines(), 1):
            if bad.search(line):
                hits.append(f"{name}:{n}: {line.strip()[:70]}")
    check("доменный код больше не дописывает поля сейва по месту — только миграция",
          not hits, "; ".join(hits)[:400])


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t1_new_game()
        t2_old_save_upgraded()
        t3_lore_keywords()
        t4_other_readers()
        t5_future_and_broken()
        t6_registry()
        t7_domain_code()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nСхема сейва: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
