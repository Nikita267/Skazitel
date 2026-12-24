# -*- coding: utf-8 -*-
"""Карточки персонажей SillyTavern (сцена 4, пункт 1): PNG со встроенными данными, JSON и
CHARX разбираются (спецификация Character Card V3: чанк ccv3, для совместимости chara),
подстановки {{char}}/{{user}} раскрываются, карточка становится записью знаний мира (НПС)
или спутником с портретом из самого PNG, вшитый лорбук расходится записями знаний.
Запуск: python stack/test_stcard.py (движок не нужен)."""
from __future__ import annotations

import base64
import io
import json
import os
import random
import re
import shutil
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

from app import config, stcard, storage  # noqa: E402
import app.main as m  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


# изоляция до первого обращения к сейвам: партии и портреты — во временном каталоге
TMP = Path(tempfile.mkdtemp(prefix="sf_stcard_"))
config.config.saves_dir = TMP


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def _png(**chunks: str) -> bytes:
    """Правдоподобный PNG: сигнатура, IHDR, tEXt-чанки с данными, IEND."""
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
    for key, value in chunks.items():
        out += _chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("latin-1"))
    return out + _chunk(b"IEND", b"")


def _b64(obj) -> str:
    return base64.b64encode(json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _b64bytes(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


CARD = {"spec": "chara_card_v3", "spec_version": "3.0", "data": {
    "name": "Лариса", "description": "Старшая инженер колонии. {{user}} знает её по насосной станции.",
    "personality": "Сухая, верна долгу.", "scenario": "Поломка на станции.",
    "first_mes": "— {{user}}, ты опять без каски.", "creator": "кто-то", "tags": ["npc"],
    "character_book": {"name": "Лариса", "entries": [
        {"keys": ["насос", "помпа"], "content": "Насосы держит на ладони.", "enabled": True, "constant": False, "comment": "Насосы"},
        {"keys": ["каска"], "content": "Каску {{char}} выдаёт лично. {{// служебный комментарий}}", "enabled": True, "constant": True, "name": "Каска"},
        {"keys": ["секрет"], "content": "Секретная запись.", "enabled": False},
        {"keys": ["пусто"], "content": "   ", "enabled": True},
    ]}}}
V2 = {"spec": "chara_card_v2", "spec_version": "2.0", "data": {"name": "Бор", "description": "Гном-кузнец.", "first_mes": "Привет."}}
PNG = _png(ccv3=_b64(CARD), chara=_b64(V2))


def _game(hero: str = "Вея") -> dict:
    g = storage.new_game("Колония", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = None if hero is None else {
        "name": hero, "race": "человек", "class": "следопыт", "appearance": "", "personality": "",
        "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
        "hp": 15, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5, "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "assistant", "content": "Пролог: шлюз колонии.", "ts": "1"}]
    storage.save(g)
    return g


def _post(tc: TestClient, gid: str, data: str, who: str = "npc", replace: bool = False):
    return tc.post(f"/api/games/{gid}/import/character", json={"data": data, "who": who, "replace": replace})


def _by_title(game: dict) -> dict:
    return {e["title"]: e for e in game["lore"]}


def t_parse() -> None:
    c = stcard.parse_card(_b64bytes(PNG))
    check("PNG с обоими чанками: берётся ccv3 (V3), а не chara",
          c["version"] == "v3" and c["backfilled"] is False and c["name"] == "Лариса" and c["png"] == PNG, str(c)[:200])
    check("вшитый лорбук прочитан: пустые записи отсеяны, ключи и флаги при них",
          len(c["entries"]) == 3 and c["entries"][0]["keys"] == ["насос", "помпа"] and c["entries"][1]["title"] == "Каска"
          and c["entries"][1]["constant"] is True and c["entries"][2]["enabled"] is False, str(c["entries"])[:300])
    c = stcard.parse_card(_b64bytes(_png(chara=_b64(V2))))
    check("только chara: карточка V2 с пометкой «заполнено из совместимости»",
          c["version"] == "v2" and c["backfilled"] is True and c["name"] == "Бор", str(c)[:200])
    c = stcard.parse_card("data:image/png;base64," + _b64bytes(PNG))
    check("data-URL (так читает файл браузер) разбирается", c["name"] == "Лариса")
    c = stcard.parse_card("\ufeff  " + json.dumps(CARD, ensure_ascii=False))
    check("JSON с обёрткой spec/data и BOM", c["version"] == "v3" and c["name"] == "Лариса" and c["png"] is None, str(c)[:200])
    c = stcard.parse_card(json.dumps({"name": "Кай", "description": "Маг.", "first_mes": "Привет."}, ensure_ascii=False))
    check("плоский JSON (карточка V1 без обёртки)", c["version"] == "v1" and c["name"] == "Кай", str(c)[:200])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("card.json", json.dumps(V2, ensure_ascii=False))
        z.writestr("assets/icon/images/x.png", b"\x89PNG")
    c = stcard.parse_card(_b64bytes(buf.getvalue()))
    check("CHARX (zip с card.json): ассеты не читаются, карточка — да",
          c["version"] == "v2" and c["name"] == "Бор" and c["png"] is None, str(c)[:200])
    c = stcard.parse_card(_b64bytes(_zip({"card.json": json.dumps(CARD, ensure_ascii=False).encode("utf-8")})))
    check("CHARX с карточкой V3", c["version"] == "v3" and len(c["entries"]) == 3, str(c)[:200])
    c = stcard.parse_card(json.dumps({"name": "Кай", "description": "Маг.", "personality": "Тихий."}, ensure_ascii=False))
    check("плоский JSON без реплик и лорбука — тоже карточка", c["version"] == "v1" and c["entries"] == [], str(c)[:200])


def t_parse_rejects() -> None:
    cases = [
        ("PNG без карточки", _b64bytes(_png(Comment="just a picture")), "нет встроенной карточки"),
        ("битый base64 в чанке", _b64bytes(_png(ccv3="!!! not base64 at all !!!")), "повреждена"),
        ("не JSON и не base64", "это не карточка", "не карточка"),
        ("плоский JSON-массив", "[1, 2]", "не персонаж"),
        ("JSON без имени", json.dumps({"spec": "chara_card_v3", "data": {"description": "Аноним."}}), "имени"),
        ("пустая карточка", json.dumps({"name": "Пустышка", "description": "", "personality": "", "first_mes": ""}), "пуст"),
        ("мировые данные SillyTavern", json.dumps({"entries": {"0": {"key": ["кот"], "content": "Кот."}}}), "лорбук"),
        ("отдельный лорбук V3", json.dumps({"spec": "lorebook_v3", "data": {"name": "Мир", "entries": CARD["data"]["character_book"]["entries"]}}), "лорбук"),
        ("CHARX без card.json", _b64bytes(_zip({"x.png": b"\x89PNG"})), "card.json"),
    ]
    for name, data, word in cases:
        try:
            stcard.parse_card(data)
            detail = "принято"
        except Exception as exc:  # noqa: BLE001 — ждём HTTPException с причиной
            detail = str(getattr(exc, "detail", exc))
        check(f"отклоняется: {name} — в причине есть «{word}»", word in detail, detail[:160])
    real = stcard.MAX_CARD
    stcard.MAX_CARD = 32
    try:
        stcard.parse_card(_b64bytes(PNG))
        detail = "принято"
    except Exception as exc:  # noqa: BLE001
        detail = f"{getattr(exc, 'status_code', '')} {getattr(exc, 'detail', exc)}"
    finally:
        stcard.MAX_CARD = real
    check("слишком большая карточка — 413", detail.startswith("413"), detail[:160])


def t_cbs() -> None:
    r = stcard.resolve_cbs
    check("{{char}} и {{user}} раскрываются именами", r("{{char}} знает {{user}}.", "Лариса", "Вея") == "Лариса знает Вея.")
    check("комментарии и скрытые ключи убираются, незнакомное остаётся",
          r("А {{// черновик}} Б {{hidden_key: х}} В {{custom}} Г", "Л", "В") == "А  Б  В {{custom}} Г",
          r("А {{// черновик}} Б {{hidden_key: х}} В {{custom}} Г", "Л", "В"))
    state = random.getstate()
    try:
        random.seed(7)
        picks = {r("{{random:красный, синий}}", "Л", "В") for _ in range(40)}
        rolls = {r("{{roll:3}}", "Л", "В") for _ in range(60)}
        pick = r("{{pick: да, нет}}", "Л", "В")
    finally:
        random.setstate(state)
    check("{{random:…}} даёт один из вариантов", picks <= {"красный", "синий"} and len(picks) == 2, str(picks))
    check("{{roll:N}} даёт число от 1 до N", rolls <= {"1", "2", "3"} and len(rolls) == 3, str(rolls))
    check("{{pick:…}} — то же, что random", pick in ("да", "нет"), pick)
    check("пустой список и нулевая грань — пустая строка", r("{{random:}}", "Л", "В") == "" and r("{{roll:0}}", "Л", "В") == "")


def t_import_npc(tc: TestClient) -> None:
    g = _game()
    r = _post(tc, g["id"], _b64bytes(PNG))
    ok = r.status_code == 200
    res = r.json() if ok else {}
    check("карточка → НПС: принята, название и версия названы",
          ok and res["who"] == "npc" and res["name"] == "Лариса" and res["version"] == "v3" and res["backfilled"] is False,
          f"{r.status_code} {r.text[:200]}")
    game = storage.load(g["id"])
    lore = _by_title(game)
    check("запись персонажа: описание, характер и ситуация; {{user}} — имя героя",
          lore.get("Лариса", {}).get("content", "").startswith("Старшая инженер колонии. Вея знает её по насосной станции.")
          and "Характер: Сухая, верна долгу." in lore["Лариса"]["content"] and "{{" not in lore["Лариса"]["content"]
          and lore["Лариса"]["enabled"] is True and lore["Лариса"]["pinned"] is False, str(lore.get("Лариса"))[:300])
    check("ключи записи — имя и ключи лорбука",
          "лариса" in lore["Лариса"]["keywords"] and "насос" in lore["Лариса"]["keywords"], str(lore.get("Лариса", {}).get("keywords")))
    check("портрет — сам PNG карточки, сохранён под честным именем и приписан записи",
          ok and re.fullmatch(r"card_[0-9a-f]{8}\.png", res.get("portrait", "")) is not None
          and lore["Лариса"]["portrait"] == res["portrait"]
          and (TMP / g["id"] / "images" / res["portrait"]).read_bytes() == PNG, str(res)[:200])
    check("галерею карточка не засоряет: это портрет записи, а не рисунок партии", game["images"] == [])
    check("лорбук → записи знаний: постоянная запись всегда в контексте, {{char}} и комментарий раскрыты",
          lore["Каска"]["pinned"] is True and lore["Каска"]["content"] == "Каску Лариса выдаёт лично."
          and lore["Насосы"]["pinned"] is False and "каска" in lore["Каска"]["keywords"], str(lore.get("Каска"))[:300])
    check("выключенная запись переносится выключенной, безымянная получает заголовок «Персонаж: ключ»",
          lore["Лариса: секрет"]["enabled"] is False and "секрет" in lore["Лариса: секрет"]["keywords"],
          str({k: v.get("enabled") for k, v in lore.items()}))
    check("счётчик записей: персонаж плюс три записи лорбука", res.get("lore_added") == 4 and len(game["lore"]) == 4, str(res)[:200])
    check("спутник карточкой НПС не становится", "companion" not in game)
    r2 = _post(tc, g["id"], _b64bytes(PNG))
    check("та же карточка ещё раз — вопрос о замене, а не вторая «Лариса»",
          r2.status_code == 409 and "Лариса" in r2.json()["detail"] and len(storage.load(g["id"])["lore"]) == 4, f"{r2.status_code} {r2.text[:160]}")
    r3 = _post(tc, g["id"], _b64bytes(PNG), replace=True)
    game = storage.load(g["id"])
    check("с заменой: запись персонажа одна, записи лорбука не дублируются, портрет обновлён",
          r3.status_code == 200 and r3.json()["lore_added"] == 1 and len(game["lore"]) == 4
          and _by_title(game)["Лариса"]["portrait"] == r3.json()["portrait"], f"{r3.status_code} {r3.text[:160]}")
    g2 = _game(hero=None)
    r = _post(tc, g2["id"], json.dumps(CARD, ensure_ascii=False))
    check("без героя {{user}} раскрывается словом «герой»; JSON-карточка — без портрета",
          r.status_code == 200 and r.json()["portrait"] == "" and "герой знает её" in _by_title(storage.load(g2["id"]))["Лариса"]["content"],
          f"{r.status_code} {r.text[:200]}")


def t_import_companion(tc: TestClient) -> None:
    g = _game()
    r = _post(tc, g["id"], _b64bytes(_png(chara=_b64(V2))), who="companion")
    ok = r.status_code == 200
    res = r.json() if ok else {}
    game = storage.load(g["id"])
    check("карточка → спутник: имя, внешность, характер; якорь пуст — составится при первой картинке",
          ok and game["companion"]["name"] == "Бор" and game["companion"]["appearance"] == "Гном-кузнец."
          and game["companion"]["anchor"] == "" and game["companion"]["portrait"] == res.get("portrait"),
          f"{r.status_code} {r.text[:200]} {str(game.get('companion'))[:200]}")
    check("V2 из чанка chara: в ответе пометка, что данные заполнены из совместимости", res.get("version") == "v2" and res.get("backfilled") is True, str(res)[:200])
    check("спутник получает и запись знаний — мастер знает карточку целиком",
          _by_title(game).get("Бор", {}).get("portrait") == res.get("portrait") and res.get("lore_added") == 1, str(res)[:200])
    r = tc.put(f"/api/games/{g['id']}/companion", json={"companion": {"name": "Бор", "appearance": "Гном", "personality": "Ворчун"}})
    check("правка спутника с тем же именем сохраняет портрет из карточки",
          r.status_code == 200 and r.json()["companion"]["portrait"] == res.get("portrait"), r.text[:200])
    r = tc.put(f"/api/games/{g['id']}/companion", json={"companion": {"name": "Грим", "appearance": "", "personality": ""}})
    check("другой спутник — чужой портрет не переезжает", r.status_code == 200 and "portrait" not in r.json()["companion"], r.text[:200])
    r = _post(tc, g["id"], _b64bytes(PNG), who="companion")
    check("в партии уже есть спутник — вопрос о замене", r.status_code == 409 and "Грим" in r.json()["detail"], f"{r.status_code} {r.text[:160]}")
    r = _post(tc, g["id"], _b64bytes(PNG), who="companion", replace=True)
    game = storage.load(g["id"])
    check("с заменой: новый спутник «Лариса» с портретом, прежняя запись «Бор» осталась в знаниях",
          r.status_code == 200 and game["companion"]["name"] == "Лариса" and "Бор" in _by_title(game) and "Лариса" in _by_title(game),
          f"{r.status_code} {r.text[:200]}")


def t_errors(tc: TestClient) -> None:
    check("неизвестная партия — 404", _post(tc, "000000000000", _b64bytes(PNG)).status_code == 404)
    g = _game()
    check("неизвестный адресат карточки — 400", _post(tc, g["id"], _b64bytes(PNG), who="hero").status_code == 400)
    r = _post(tc, g["id"], _b64bytes(_png(Comment="no data")))
    check("ошибка разбора — 400 с причиной, партия не тронута",
          r.status_code == 400 and "нет встроенной карточки" in r.json()["detail"] and storage.load(g["id"])["lore"] == [],
          f"{r.status_code} {r.text[:160]}")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    tc = TestClient(m.app)   # без контекста: lifespan и примиритель движка не поднимаются
    try:
        t_parse()
        t_parse_rejects()
        t_cbs()
        t_import_npc(tc)
        t_import_companion(tc)
        t_errors(tc)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКарточки SillyTavern: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
