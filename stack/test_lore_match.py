# -*- coding: utf-8 -*-
"""Подбор знаний мира и кодекса в контекст мастера — честный: по границам слова
и с лёгкой нормализацией окончаний, без внешних библиотек.
«кот» не находится в «который», «Лариса» находится в «Ларисой».
Запуск: python stack/test_lore_match.py (движок не нужен)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.gm import WordIndex, match_lore, word_hits  # noqa: E402
import app.turn as turn_mod  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


def t_word_hits() -> None:
    """Ключ и слово текста — формы одного слова."""
    same = [
        ("кот", "кот"), ("кот", "кота"), ("кот", "котом"), ("кот", "котами"), ("кот", "коты"),
        ("лариса", "ларисой"), ("лариса", "ларисе"), ("лариса", "ларису"), ("лариса", "ларисы"),
        ("Лариса", "ЛАРИСОЙ"),
        ("гильдия", "гильдии"), ("гильдия", "гильдией"), ("гильдия", "гильдиях"),
        ("инженер", "инженером"), ("старшая", "старшей"), ("старшая", "старшую"), ("красный", "красного"),
        ("ежик", "ёжиком"), ("ёжик", "ежиком"),
        ("маг", "магия"), ("дом", "домой"), ("лес", "лесу"), ("меч", "мече"), ("магия", "магией"),
    ]
    other = [
        ("кот", "который"), ("кот", "которая"), ("кот", "которым"),
        ("марк", "марго"), ("анна", "аннет"), ("ирина", "ирис"), ("мир", "мираж"),
        ("маг", "магазин"), ("лес", "лестница"), ("гильдия", "гильотина"),
        ("в", "вами"), ("к", "кому"), ("и", "или"), ("у", "утра"), ("на", "нами"), ("о", "об"),
    ]
    for key, word in same:
        check(f"форма одного слова: {key} ~ {word}", word_hits(key, word) is True)
    for key, word in other:
        check(f"разные слова: {key} !~ {word}", word_hits(key, word) is False)
    check("однобуквенные совпадают только точно", (word_hits("в", "в"), word_hits("в", "ва")) == (True, False))


def t_index() -> None:
    """Поиск фразы в тексте: границы слова, разметка, порядок, соседство."""
    has = lambda text, phrase: WordIndex(text).has(phrase)  # noqa: E731
    check("границы слова: «кот» в «о коте»", has("рассказ о коте", "кот"))
    check("границы слова: «кот» не в «который»", not has("Он пришёл, который знал дорогу.", "кот"))
    check("ключ не внутри слова: «тор» не в «мотор»", not has("завёлся мотор", "тор"))
    check("регистр, пунктуация и разметка: «лариса» в «**Ларисой**?»",
          has("— **Ларисой**? — спросил он.", "лариса"))
    check("фраза в падеже: «старшая инженер» в «старшего инженера»",
          has("совет старшего инженера", "старшая инженер"))
    check("фраза через запятую: «лариса, старшая инженер» в «Ларису, старшего инженера»",
          has("Я знаю Ларису, старшего инженера гильдии.", "лариса, старшая инженер"))
    check("фраза требует порядка: «барон верн» не в «Верн — барон»",
          not has("Верн — барон и покровитель.", "барон верн"))
    check("фраза требует соседства: «барон верн» не в «барон … Верн»",
          not has("Барон подъехал. Верн кивнул.", "барон верн"))
    check("фраза в падеже: «барон верн» в «барона Верна»", has("грамота барона Верна", "барон верн"))
    check("дефис: «человек-паук» в «человека-паука»", has("в образе человека-паука", "человек-паук"))
    check("пустое не находится", (has("любой текст", ""), has("", "кот")) == (False, False))


def t_match_lore() -> None:
    """Запись знаний мира попадает в отбор, когда в тексте есть форма её ключа."""
    cat = {"title": "Кот", "keywords": ["кот"], "content": "толстый", "enabled": True}
    larisa = {"title": "Лариса", "keywords": ["лариса, старшая инженер", "лариса", "инженер"],
              "content": "инженер", "enabled": True}
    forest = {"title": "Лес", "keywords": ["лес"], "content": "дремучий", "enabled": True}
    titles = lambda text, lore: [e["title"] for e in match_lore(lore, text)]  # noqa: E731
    check("«кот» не находится в «который»", titles("Герой, который устал, сел у костра.", [cat]) == [])
    check("«кот» находится в «котом»", titles("Герой играл с котом, потом перестал.", [cat]) == ["Кот"])
    check("«Лариса» находится в «Ларисой»", titles("Поговорите с Ларисой у ворот.", [larisa]) == ["Лариса"])
    check("«лес» не находится в «полесье» (поиск подстроки находил)",
          titles("дорога шла через полесье", [forest]) == [])
    check("«лес» находится в «лесу»", titles("герой идёт по лесу", [forest]) == ["Лес"])
    check("запись без ключей не подбирается",
          match_lore([{"title": "x", "content": "y", "enabled": True}], "любой текст") == [])
    dozen = [{"title": f"т{i}", "keywords": [f"кл{i}"], "content": "x", "enabled": True} for i in range(12)]
    check("лимит считается по подобранным, не по пришпиленным",
          len(match_lore([*dozen, {"title": "пин", "keywords": [], "content": "y", "enabled": True,
                                   "pinned": True}], " ".join(f"кл{i}" for i in range(12)))) == 9)
    check("первой в отборе — пришпиленная запись",
          match_lore([*dozen, {"title": "пин", "keywords": [], "content": "y", "enabled": True,
                               "pinned": True}], " ".join(f"кл{i}" for i in range(12)))[0]["title"] == "пин")


def t_codex() -> None:
    """Запись кодекса — когда её заголовок (формы слов, по порядку) есть в событиях."""
    codex = [
        {"kind": "location", "title": "Таверна Трёх Фонарей", "text": "шумная"},
        {"kind": "item", "title": "Ключ", "text": "от склада"},
        {"kind": "location", "title": "Лес", "text": ""},
        {"kind": "item", "title": "Меч и магия", "text": ""},
    ]
    names = lambda text: [e["title"] for e in turn_mod._match_codex(codex, text)]  # noqa: E731
    check("кодекс: заголовок в падеже находится", names("они вошли в таверну трёх фонарей")
          == ["Таверна Трёх Фонарей"])
    check("кодекс: одно слово заголовка — не находка", names("они вошли в таверну") == [])
    check("кодекс: «Лес» не в «перестал» (поиск подстроки находил)", names("герой перестал ждать") == [])
    check("кодекс: «Лес» в «лесу»", names("тропа терялась в лесу") == ["Лес"])
    check("кодекс: фраза с союзом в падеже", names("рассказывали о мече и магии") == ["Меч и магия"])
    check("кодекс: «Ключ» в «ключом»", names("отпер ключом от склада") == ["Ключ"])
    many = [{"title": f"предмет{i}", "text": ""} for i in range(8)]
    check("кодекс: не больше шести записей",
          len(turn_mod._match_codex(many, " ".join(e["title"] for e in many))) == 6)
    check("кодекс: запись без заголовка не попадает в промпт",
          turn_mod._match_codex([{"title": "", "text": "x"}], "любой текст") == [])


def t_window() -> None:
    """Окно поиска берёт последние сообщения: действие игрока — в конце и не отрезается."""
    filler = "Герой долго шёл по дороге и считал шаги. " * 20      # ~820 знаков без ключей
    game = {"character": None, "setting": {"name": "Мир", "description": ""},
            "mode": "classic", "length": "normal",
            "messages": [{"role": "assistant" if i % 2 else "user", "content": filler, "ts": "1"}
                         for i in range(6)],
            "lore": [{"title": "Лариса", "keywords": ["лариса"], "content": "инженер", "enabled": True}],
            "codex": [{"title": "Лариса", "text": "инженер гильдии"}]}
    system = turn_mod._history(game, "иду к Ларисе")[0]["content"]
    check("длинная история: действие игрока участвует в поиске — знание мира найдено",
          "ЗНАНИЯ МИРА" in system and "Лариса: инженер" in system)
    check("длинная история: кодекс найден по действию игрока",
          "КОДЕКС МИРА" in system and "Лариса: инженер гильдии" in system)
    quiet = turn_mod._history(game, "иду дальше")[0]["content"]
    check("без упоминания ни блока знаний, ни кодекса в промпте нет",
          "ЗНАНИЯ МИРА" not in quiet and "КОДЕКС МИРА" not in quiet)


def t_speed() -> None:
    """Полный лорбук на длинном тексте: отбор не должен тормозить ход."""
    text = "герой долго шёл по дороге и считал шаги, потом перестал и осмотрелся. " * 44   # ~4000 знаков
    lore = [{"title": f"запись {i}", "content": "x", "enabled": True,
             "keywords": [f"персон{i}аж", f"переста{i}вать", f"осматр{i}иватель", f"дорож{i}ник", f"геро{i}ический"]}
            for i in range(200)]
    t0 = time.perf_counter()
    out = match_lore(lore, text)
    dt = time.perf_counter() - t0
    check(f"200 записей × 5 ключей на 4000 знаков — {dt * 1000:.0f} мс (< 500 мс)", not out and dt < 0.5)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    t_word_hits()
    t_index()
    t_match_lore()
    t_codex()
    t_window()
    t_speed()
    print(f"\nПодбор знаний: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
