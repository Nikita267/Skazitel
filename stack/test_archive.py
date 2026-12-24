# -*- coding: utf-8 -*-
"""Архив партии одним файлом (ZIP: manifest.json, game.json и картинки): экспорт для
переноса между машинами и обмена, импорт с новым id, картинками на диске и без
мультиплеера (секреты игроков не путешествуют). Опирается на схему сейва: старый архив
доводится до текущей схемы, архив из более новой программы отклоняется.
Запуск: python stack/test_archive.py (движок не нужен)."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

from app import archive, config, storage  # noqa: E402
import app.main as m  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


# изоляция до первого обращения к сейвам: партии и картинки — во временном каталоге
TMP = Path(tempfile.mkdtemp(prefix="sf_archive_"))
config.config.saves_dir = TMP
ZIP = {"Content-Type": "application/zip"}

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8      # правдоподобный заголовок и тело
FILES = ("scene_120000_ab12cd.png", "portrait_120001_ef34ab.png")
SECRET = "секрет-гостя-никому-не-показывать"


def _game(title: str = "Тихая гавань", images=FILES, **extra) -> dict:
    g = storage.new_game(title, "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Вея", "race": "человек", "class": "следопыт", "appearance": "", "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 15, "max_hp": 15, "inventory": ["меч"], "abilities": [], "gold": 5,
                      "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"},
                     {"role": "user", "content": "осмотреться", "ts": "2"},
                     {"role": "assistant", "content": "Пустой зал, пахнет дымом.", "ts": "3"}]
    g["images"] = [{"file": f, "prompt": f"prompt {i}", "mode": "scene" if i == 0 else "portrait", "ts": str(i)}
                   for i, f in enumerate(images)]
    g["ref_portrait"] = images[-1] if images else None
    g.update(extra)
    storage.save(g)
    d = TMP / g["id"] / "images"
    d.mkdir(parents=True, exist_ok=True)
    for f in images:
        (d / f).write_bytes(PNG + f.encode())
    return g


def _export(tc: TestClient, gid: str):
    return tc.get(f"/api/games/{gid}/export/archive")


def _import(tc: TestClient, data: bytes):
    return tc.post("/api/import/archive", content=data, headers=ZIP)


def _zip(files: dict[str, bytes], game: dict | None = None, manifest: dict | None = None) -> bytes:
    """Собрать архив вручную — в том числе кривой: без манифеста, с чужими путями."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if game is not None:
            z.writestr("game.json", json.dumps(game, ensure_ascii=False))
        if manifest is not None:
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _manifest(game: dict | None = None, **extra) -> dict:
    return {"format": archive.ARCHIVE_FORMAT, "format_version": archive.ARCHIVE_VERSION,
            "schema_version": storage.SCHEMA_VERSION, "title": "Ручной архив", **extra}


def t_export(tc: TestClient) -> None:
    g = _game(mp={"invite_token": "a" * 12, "round": 1, "pending": [],
                  "players": [{"player_id": "p1", "secret": SECRET, "name": "Гость", "is_host": False}]})
    g["images"].append({"file": "scene_000000_000000.png", "prompt": "файла нет на диске", "mode": "scene", "ts": "9"})
    storage.save(g)
    (TMP / g["id"] / "backups").mkdir(exist_ok=True)
    (TMP / g["id"] / "backups" / "save_20260101_000000_abcd.json").write_text("{}", encoding="utf-8")
    r = _export(tc, g["id"])
    check("экспорт: ZIP-вложение с именем партии (кириллица — по RFC 5987)",
          r.status_code == 200 and r.headers["content-type"].startswith("application/zip")
          and r.headers["content-disposition"].startswith("attachment;")
          and "filename*=UTF-8''" in r.headers["content-disposition"]
          and "%D0%A2%D0%B8%D1%85%D0%B0%D1%8F" in r.headers["content-disposition"],   # «Тихая»
          f"{r.status_code} {dict(r.headers)}")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    check("экспорт: в архиве манифест, сейв и ровно те картинки, что есть на диске",
          names == {"manifest.json", "game.json", *(f"images/{f}" for f in FILES)}, str(sorted(names)))
    man = json.loads(z.read("manifest.json"))
    check("экспорт: манифест описывает формат, версии и число картинок (пропущенные — отдельно)",
          man["format"] == archive.ARCHIVE_FORMAT and man["format_version"] == archive.ARCHIVE_VERSION
          and man["schema_version"] == storage.SCHEMA_VERSION and man["title"] == "Тихая гавань"
          and man["images"] == 2 and man["missing"] == 1 and "exported_at" in man, str(man))
    solo = json.loads(z.read("game.json"))
    check("экспорт: в архиве партия без мультиплеера — секреты игроков не покидают машину",
          "mp" not in solo and SECRET.encode("utf-8") not in z.read("game.json")
          and solo["title"] == g["title"] and solo["messages"] == g["messages"] and solo["ref_portrait"] == FILES[-1],
          str(sorted(solo))[:300])
    check("экспорт: картинки байт в байт",
          all(z.read(f"images/{f}") == PNG + f.encode() for f in FILES))
    check("экспорт: источники не тронуты — партия с мультиплеером и бэкапами как была",
          storage.load(g["id"])["mp"] == g["mp"] and (TMP / g["id"] / "backups").is_dir())
    check("экспорт неизвестной партии — 404", _export(tc, "000000000000").status_code == 404)
    return r.content


def t_import(tc: TestClient, data: bytes) -> None:
    src = _game()
    before = (TMP / f"{src['id']}.json").read_bytes()
    r = _import(tc, _export(tc, src["id"]).content)
    ok = r.status_code == 200
    new = r.json() if ok else {}
    check("импорт: партия создана и описана в ответе", ok and isinstance(new.get("id"), str) and new["id"] != src["id"]
          and new["imported"] == {"images": 2, "missing": 0}, f"{r.status_code} {r.text[:200]}")
    loaded = storage.load(new["id"]) if ok else None
    check("импорт: тот же рассказ, герой и галерея под новым id",
          loaded is not None and loaded["title"] == src["title"] and loaded["messages"] == src["messages"]
          and loaded["character"] == src["character"] and loaded["images"] == src["images"]
          and loaded["ref_portrait"] == src["ref_portrait"] and loaded["schema_version"] == storage.SCHEMA_VERSION,
          str(loaded)[:200] if loaded else "")
    check("импорт: картинки легли на диск байт в байт",
          loaded is not None and all((TMP / new["id"] / "images" / f).read_bytes() == PNG + f.encode() for f in FILES))
    check("импорт: исходная партия не перезаписана", (TMP / f"{src['id']}.json").read_bytes() == before
          and storage.load(src["id"]) is not None)
    strip = lambda d: {k: v for k, v in d.items() if k not in ("id", "updated_at")}
    check("импорт: круговорот — экспорт-импорт даёт ту же партию, кроме id и времени",
          loaded is not None and strip(loaded) == strip(storage.load(src["id"])))
    r2 = _import(tc, data)
    check("импорт того же архива второй раз — ещё одна партия, не перезапись первой",
          r2.status_code == 200 and r2.json()["id"] not in (new["id"], src["id"]) and len(storage.list_games()) == 4)


PORTRAITS = ("card_abcdef12.png", "card_00000001.png", "npc_00000002.png")   # НПС из карточки, спутник, портрет НПС


def t_portraits(tc: TestClient) -> None:
    """Портреты живут не в галерее, а в записях знаний и у спутника (карточки SillyTavern,
    фоновые портреты НПС): архив обязан уносить их вместе с партией."""
    lore = [{"title": "Лариса", "content": "Травница", "keywords": ["лариса"], "enabled": True, "portrait": PORTRAITS[0]},
            {"title": "Бор", "content": "Кузнец", "keywords": ["бор"], "enabled": True, "portrait": PORTRAITS[2]},
            {"title": "Призрак", "content": "Файл пропал с диска", "keywords": ["призрак"], "enabled": True,
             "portrait": "card_deadbeef.png"}]
    g = _game(lore=lore, companion={"name": "Бор", "appearance": "кузнец", "personality": "молчалив", "anchor": "",
                                   "portrait": PORTRAITS[1]})
    d = TMP / g["id"] / "images"
    for f in PORTRAITS:
        (d / f).write_bytes(PNG + f.encode())
    r = _export(tc, g["id"])
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    check("экспорт: портреты записей знаний и спутника (в том числе из карточек) уходят в архив",
          {f"images/{f}" for f in PORTRAITS} <= names and all(z.read(f"images/{f}") == PNG + f.encode() for f in PORTRAITS),
          str(sorted(names)))
    man = json.loads(z.read("manifest.json"))
    check("экспорт: манифест считает 5 картинок и одну пропавшую (запись со сгинувшим портретом)",
          (man["images"], man["missing"]) == (5, 1), str(man))
    data = r.content
    r = _import(tc, data)
    new = r.json() if r.status_code == 200 else {}
    loaded = storage.load(new["id"]) if new else None
    check("импорт: портреты на месте — файлы на диске, ссылки в записях и у спутника целы",
          loaded is not None and new["imported"] == {"images": 5, "missing": 1}
          and all((TMP / new["id"] / "images" / f).read_bytes() == PNG + f.encode() for f in PORTRAITS)
          and [e.get("portrait") for e in loaded["lore"]] == [PORTRAITS[0], PORTRAITS[2], None]
          and loaded["companion"]["portrait"] == PORTRAITS[1],
          str([e.get("portrait") for e in (loaded or {}).get("lore", [])]) + f" | {new.get('imported')}")
    # архив без портретов (собран вручную или программой, которая их не знала): битых ссылок не оставляем
    raw = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("game.json"))
    files = {f"images/{f}": PNG + f.encode() for f in FILES}
    r = _import(tc, _zip(files, game=raw, manifest=_manifest()))
    new = r.json() if r.status_code == 200 else {}
    loaded = storage.load(new["id"]) if new else {}
    check("импорт архива без портретов: ссылки снимаются, пропажи названы",
          bool(loaded) and all(not e.get("portrait") for e in loaded["lore"]) and not loaded["companion"].get("portrait")
          and new["imported"] == {"images": 2, "missing": 4}, str(new.get("imported")))   # три записи знаний и спутник
    # честные имена: чужое имя портрета в записи не читает файл с диска
    bad = _game(lore=[{"title": "X", "content": "", "keywords": [], "enabled": True, "portrait": "../../config.json"}])
    check("запись знаний с нечестным именем портрета не тянет файл с диска",
          archive._image_files(bad) == list(FILES), str(archive._image_files(bad)))


def t_import_edges(tc: TestClient) -> None:
    g = _game()
    clean = lambda d: {k: v for k, v in d.items() if k not in ("id", "updated_at")}
    # в архиве партия с мультиплеером и с чужими путями — импорт снимает одно и не читает другое
    hostile = _game("Коварство")
    raw = json.loads(zipfile.ZipFile(io.BytesIO(_export(tc, hostile["id"]).content)).read("game.json"))
    raw["mp"] = {"invite_token": "b" * 12, "round": 2, "pending": [],
                 "players": [{"player_id": "p9", "secret": SECRET, "name": "Злоумышленник", "is_host": True}]}
    data = _zip({"images/../../evil.png": PNG, "images/..\\evil.png": PNG, "images/sub/x.png": PNG,
                 "evil.png": PNG, "game.json.bak": b"{}", **{f"images/{f}": PNG + f.encode() for f in FILES},
                 "images/html_000000_000000.png": b"<html><script>alert(1)</script></html>",
                 "images/huge_000000_000000.png": PNG * 4000},
                game=raw, manifest=_manifest())
    r = _import(tc, data)
    ok = r.status_code == 200
    new = r.json() if ok else {}
    check("импорт: архив с мультиплеером и лишними путями принимается", ok, f"{r.status_code} {r.text[:200]}")
    gid = new.get("id", "")
    check("импорт: мультиплеер снят, секреты в сейве нет",
          ok and "mp" not in storage.load(gid) and SECRET not in (TMP / f"{gid}.json").read_text(encoding="utf-8"))
    check("импорт: чужие пути не читаются — вне каталога картинок ничего не появилось",
          ok and not (TMP / "evil.png").exists() and not (TMP.parent / "evil.png").exists()
          and not (TMP / "sub").exists() and not (TMP / gid / "images" / "sub").exists(),
          str(sorted(p.name for p in TMP.iterdir())))
    written = sorted(p.name for p in (TMP / gid / "images").iterdir()) if ok else []
    check("импорт: на диске только картинки галереи — с честным именем, настоящим содержимым и метой",
          written == sorted(FILES), str(written))
    check("импорт: меты картинок без файла сняты, пропажи посчитаны",
          ok and [p["file"] for p in new["images"]] == list(FILES) and new["imported"]["missing"] == 0, str(new.get("imported")))
    # пропажи: файл, на который ссылается галерея и опорный портрет, в архив не попал
    raw2 = {**raw, "mp": None, "ref_portrait": "portrait_999999_ffffff.png",
            "images": raw["images"] + [{"file": "portrait_999999_ffffff.png", "prompt": "утрачен", "mode": "portrait", "ts": "5"}]}
    data = _zip({f"images/{f}": PNG + f.encode() for f in FILES}, game=raw2, manifest=_manifest())
    r = _import(tc, data)
    new = r.json() if r.status_code == 200 else {}
    check("импорт: картинки нет в архиве — мета снята, опорный портрет сброшен, пропажа названа",
          r.status_code == 200 and new["imported"] == {"images": 2, "missing": 1} and len(new["images"]) == 2
          and "ref_portrait" not in new and "mp" not in new, f"{r.status_code} {r.text[:300]}")
    # старый архив: партия без версии схемы и волновых полей
    old = {"id": g["id"], "title": "Древняя", "setting": {"name": "Мир", "description": ""}, "mode": "classic",
           "length": "normal", "character": None, "messages": [{"role": "user", "content": "привет", "ts": 1}],
           "created_at": "2026-10-01T10:00:00", "updated_at": "2026-10-01T10:00:00"}
    r = _import(tc, _zip({}, game=old, manifest=_manifest(title="Древняя", schema_version=0)))
    loaded = storage.load(r.json()["id"]) if r.status_code == 200 else {}
    check("импорт: старый архив доводится до текущей схемы (миграции пункта 0)",
          r.status_code == 200 and loaded.get("schema_version") == storage.SCHEMA_VERSION and loaded.get("lore") == []
          and loaded.get("chapters") == [] and loaded.get("title") == "Древняя" and loaded.get("created_at") == "2026-10-01T10:00:00",
          f"{r.status_code} {r.text[:200]}")
    future = _zip({}, game={**raw, "schema_version": storage.SCHEMA_VERSION + 1}, manifest=_manifest())
    r = _import(tc, future)
    check("импорт: партия из более новой программы отклоняется с объяснением",
          r.status_code == 400 and "более новой" in r.json()["detail"], f"{r.status_code} {r.text[:200]}")


def t_import_rejects(tc: TestClient) -> None:
    g = _game()
    good = _export(tc, g["id"]).content
    base = json.loads(zipfile.ZipFile(io.BytesIO(good)).read("game.json"))
    cases = [
        ("не архив", "это точно не zip".encode("utf-8"), 400),
        ("пустое тело", b"", 400),
        ("архив без манифеста", _zip({}, game=base), 400),
        ("манифест другой программы", _zip({}, game=base, manifest={"format": "someone-else", "format_version": 1}), 400),
        ("манифест более новой версии", _zip({}, game=base, manifest=_manifest(format_version=archive.ARCHIVE_VERSION + 1)), 400),
        ("манифест с испорченной версией", _zip({}, game=base, manifest=_manifest(format_version="много")), 400),
        ("в game.json не партия", _zip({}, game=[1, 2, 3], manifest=_manifest()), 400),
        ("партия без заголовка", _zip({}, game={**base, "title": None}, manifest=_manifest()), 400),
        ("партия без сообщений", _zip({}, game={**base, "messages": "текст"}, manifest=_manifest()), 400),
    ]
    n_before = len(storage.list_games())
    for name, data, code in cases:
        r = _import(tc, data)
        check(f"отклоняется: {name} — {code}, ничего не создано", r.status_code == code and len(storage.list_games()) == n_before,
              f"{r.status_code} {r.text[:160]}")
    # записи в исправном архиве четыре: манифест, сейв и две картинки
    for const, limit in (("MAX_UPLOAD", 16), ("MAX_UNPACKED", 16), ("MAX_ENTRIES", 3), ("MAX_IMAGE", 16)):
        real = getattr(archive, const)
        setattr(archive, const, limit)
        try:
            r = _import(tc, good)
        finally:
            setattr(archive, const, real)
        check(f"отклоняется: превышен предел {const} — 413, ничего не создано",
              r.status_code == 413 and len(storage.list_games()) == n_before, f"{r.status_code} {r.text[:160]}")
    check("пределы достаточно просторные для настоящей партии", archive.MAX_UPLOAD >= 256 * 1024 * 1024
          and archive.MAX_UNPACKED >= 1024 * 1024 * 1024 and archive.MAX_IMAGE >= 32 * 1024 * 1024 and archive.MAX_ENTRIES >= 2000)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    tc = TestClient(m.app)   # без контекста: lifespan и примиритель движка не поднимаются
    try:
        data = t_export(tc)
        t_import(tc, data)
        t_portraits(tc)
        t_import_edges(tc)
        t_import_rejects(tc)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nАрхив партии: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
