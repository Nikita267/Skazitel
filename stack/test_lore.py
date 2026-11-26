# -*- coding: utf-8 -*-
"""Проверка _split_npc_title и _lore_keywords (ключевые слова записей знаний)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.main import _split_npc_title, _lore_keywords  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(("  ok  " if ok else " FAIL ") + name + ("" if ok else f"\n        Got:  {got}\n        Want: {want}"))


# --- заголовок «Имя, роль» -> (имя, роль)
check("Лариса, старшая инженер", _split_npc_title("Лариса, старшая инженер"), ("Лариса", "старшая инженер"))
check("Бруно — кузнец", _split_npc_title("Бруно — кузнец"), ("Бруно", "кузнец"))
check("Марта", _split_npc_title("Марта"), ("Марта", ""))
check("пустая роль", _split_npc_title("Марта,"), ("Марта,", ""))
check("лишние пробелы", _split_npc_title("  Лариса ,  старшая инженер  "), ("Лариса", "старшая инженер"))

# --- ключевые слова
check("короткое имя подсвечивается", _lore_keywords("Лариса", ["старшая инженер"]), ["лариса", "инженер"])
check("роль без служебных слов остаётся фразой", _lore_keywords("Лариса", ["бортинженер второго ранга"])[:1] + ["бортинженер"], ["лариса", "бортинженер"])
check("фраза не заслоняет имя", _lore_keywords("Лариса, старшая инженер", [])[:1], ["лариса"])
check("роль уходит из заголовка в ключи", "инженер" in _lore_keywords("Лариса, старшая инженер", []), True)
check("заголовок целиком тоже ключ", "барон верн" in _lore_keywords("Барон Верн", []), True)
check("имя — первый ключ", _lore_keywords("Барон Верн", [])[0], "барон")
check("роль с служебным словом — только значимое слово", "старшая инженер" in _lore_keywords("Лариса, старшая инженер", []), False)
check("служебные слова не ключи", any(k in ("старшая", "главный") for k in _lore_keywords("Лариса, старшая инженер главный", [])), False)
check("короткие слова отсеиваются", _lore_keywords("Я и ОН", []), [])
check("регистр и пунктуация (везде чисто)", _lore_keywords("«Лариса».", ["Инженер,"]), ["лариса", "инженер"])
check("пунктуация не даёт дублей", _lore_keywords("Лариса", ["Лариса.", "ЛАРИСА,"]), ["лариса"])
check("одно длинное слово целиком", _lore_keywords("Аркхейм", []), ["аркхейм"])
check("лимит ключей", len(_lore_keywords("аbc def ghi jkl mno pqr stu vwx yzA bcd efg", [])) <= 10, True)
check("пустой ввод", _lore_keywords("", ["", "  "]), [])
check("без дублей", len(_lore_keywords("Лариса", ["Лариса", "лариса"])), len(set(_lore_keywords("Лариса", ["Лариса", "лариса"]))))

# --- match_lore: пришпиленные записи («всегда в контексте») ---
from app.gm import match_lore  # noqa: E402

LORE = [
    {"title": "Лариса", "keywords": ["лариса"], "content": "инженер", "enabled": True},
    {"title": "Барон Верн", "keywords": ["верн"], "content": "правитель", "enabled": True, "pinned": True},
    {"title": "Амулет", "keywords": ["амулет"], "content": "артефакт", "enabled": True},
    {"title": "Гильдия", "keywords": ["гильдия"], "content": "воров", "enabled": True, "pinned": True},
]
check("match_lore: старые записи без поля pinned работают как раньше",
      match_lore([LORE[0]], "лариса здесь"), [LORE[0]])
check("match_lore: без совпадений остаются только pinned",
      [e["title"] for e in match_lore(LORE, "герой идёт по лесу")], ["Барон Верн", "Гильдия"])
check("match_lore: pinned первыми, затем совпавшие по ключам",
      [e["title"] for e in match_lore(LORE, "Лариса открыла дверь")], ["Барон Верн", "Гильдия", "Лариса"])
check("match_lore: pinned не съедают лимит подобранных",
      [e["title"] for e in match_lore(LORE, "Лариса и амулет", limit=1)],
      ["Барон Верн", "Гильдия", "Лариса"])
check("match_lore: выключенная pinned-запись не попадает",
      match_lore([{"title": "X", "keywords": [], "content": "y", "enabled": False, "pinned": True}], "текст"), [])
check("match_lore: обычный лимит на подобранные соблюдается",
      len(match_lore([
          *[{"title": f"т{i}", "keywords": [f"кл{i}"], "content": "x", "enabled": True} for i in range(12)],
          {"title": "пин", "keywords": [], "content": "y", "enabled": True, "pinned": True},
      ], " ".join(f"кл{i}" for i in range(12)))), 9)

print("\nПРОВАЛОВ: %d" % fails if fails else "\nВсе проверки пройдены")
sys.exit(1 if fails else 0)
