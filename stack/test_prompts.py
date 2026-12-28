# -*- coding: utf-8 -*-
"""Реестр промптов: золотые строки сборщиков gm.py, варианты, импорт/экспорт.

Характеризационная часть фиксирует вывод сборщиков ДО рефакторинга на
шаблоны (stack/test_prompts_golden.json): без пользовательских правок вывод
обязан совпадать посимвольно. Остальное — API редактора промптов."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import app.config as cfg  # noqa: E402
import app.main as main_mod  # noqa: E402
from app import anchors as anchors_mod, gm, prompts  # noqa: E402

client = TestClient(main_mod.app)

fails = 0


def check(name, cond, extra=""):
    global fails
    ok = bool(cond)
    fails += 0 if ok else 1
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f"  {extra}"))


GOLD = json.loads((ROOT / "stack" / "test_prompts_golden.json").read_text(encoding="utf-8"))
STATS = {"str": 12, "dex": 16, "con": 11, "int": 13, "wis": 14, "cha": 10}
GAME = {
    "setting": {"name": "Тёмное фэнтези", "description": "Мрачный мир."},
    "mode": "classic", "length": "normal", "xp": 42,
    "character": {"name": "Ария", "race": "эльф", "class": "следопыт",
                  "appearance": "высокая", "personality": "осторожная",
                  "stats": STATS, "hp": 18, "max_hp": 20, "gold": 25, "level": 2,
                  "inventory": ["лук", "меч"], "abilities": ["Точный выстрел"]},
    "quests": [{"title": "Найти реликвию", "status": "active"}],
    "companion": {"name": "Бор", "appearance": "гном", "personality": "ворчун"},
    "mp": {"players": [{"name": "Гость", "is_host": False,
                        "hero": {"name": "Кай", "race": "человек", "class": "маг",
                                 "appearance": "седой", "personality": "тихий",
                                 "stats": {k: 10 for k in STATS}}}]},
}

tmp = Path(tempfile.mkdtemp(prefix="sk_prompts_"))
saved_path = prompts.PROMPTS_PATH
prompts.PROMPTS_PATH = tmp / "prompts.json"

try:
    # ---------- 1. золотые строки: рефакторинг на шаблоны ничего не меняет ----------
    print("золотые строки сборщиков")
    check("system classic посимвольно", gm.build_system_prompt(GAME) == GOLD["system_classic"])
    check("system novel посимвольно",
          gm.build_system_prompt({**GAME, "mode": "novel"}) == GOLD["system_novel"])
    check("system hardcore посимвольно",
          gm.build_system_prompt({**GAME, "mode": "hardcore"}) == GOLD["system_hardcore"])
    check("system без героя посимвольно",
          gm.build_system_prompt({"setting": {}, "mode": "classic"}) == GOLD["system_bare"])
    check("hero_gen посимвольно",
          gm.character_generation_messages("хочу лучницу", GAME["setting"]) == GOLD["hero_gen"])
    check("judge посимвольно",
          gm.check_decision_messages([{"role": "user", "content": "привет"}],
                                     "прыгнуть через пропасть") == GOLD["judge"])
    check("state посимвольно", gm.state_extraction_messages("Мастер описал сцену.") == GOLD["state"])
    check("промпт состояния требует JSON одной строкой — отступы и переносы стоили половину токенов ответа",
          "Весь JSON — одной строкой" in prompts.ROLES["state"]["parts"]["system"],
          prompts.ROLES["state"]["parts"]["system"][-120:])
    check("translator посимвольно", gm.translate_prompt_messages("лес ночью") == GOLD["translator"])
    check("anchor посимвольно",
          anchors_mod.anchor_messages({"kind": "hero", "name": "Ария", "race": "эльф", "class": "следопыт",
                                        "appearance": "высокая", "personality": "осторожная",
                                        "setting": "Тёмное фэнтези"}) == GOLD["anchor"])
    check("chronicle посимвольно",
          gm.chronicle_messages("старая хроника", "новые события") == GOLD["chronicle"])
    check("legacy посимвольно (итог партии для летописи мира)",
          gm.legacy_messages("Вея, эльф лучник, 3 уровень. Партия окончена: герой завершил путь.",
                             "старая хроника", "последние события") == GOLD["legacy"])
    check("choices посимвольно",
          gm.choices_messages("отрывок истории",
                              "Сеттинг: мрак. Режим новеллы, упор на драму и выборы.") == GOLD["choices"])
    check("companion посимвольно",
          gm.companion_messages("герой вошёл в таверну", GAME["companion"]) == GOLD["companion"])
    check("loot посимвольно", gm.loot_messages("Тёмное фэнтези", "после боя") == GOLD["loot"])
    check("loot без подсказки", gm.loot_messages("Тёмное фэнтези", "") == GOLD["loot_nohint"])

    # ---------- 1b. судья: сцена — справкой в одном сообщении, а не чужим промптом ----------
    print("судья: сцена справкой")
    DM = "Ты — Мастер Подземелий в текстовой ролевой игре для одного игрока.\nСЕТТИНГ: порт."
    hist = [{"role": "system", "content": DM},
            {"role": "user", "content": "Иду к складу."},
            {"role": "user", "content": "[БРОСОК: Ловкость, сложность 13. На кубике 2 +0 = 2 — ПРОВАЛ]"},
            {"role": "user", "content": "[Спутник Берта]: Берта кивает."},
            {"role": "assistant", "content": "Дверь заперта."},
            {"role": "user", "content": "Гость: ставлю ловушку"}]
    msgs = gm.check_decision_messages(hist, "стучу в дверь")
    check("судья получает два сообщения: свои правила и одно пользовательское",
          [x["role"] for x in msgs] == ["system", "user"], str([x["role"] for x in msgs]))
    check("системное сообщение судьи — только его правила, без промпта мастера",
          msgs[0]["content"] == GOLD["judge"][0]["content"] and "Мастер Подземелий" not in msgs[0]["content"],
          msgs[0]["content"][:80])
    user = msgs[1]["content"]
    check("промпт мастера идёт справкой об игре внутри пользовательского сообщения",
          "Справка об игре" in user and DM in user, user[:160])
    check("сцена подписана: действие игрока и реплика мастера",
          "\nИгрок: Иду к складу." in user and "\nМастер: Дверь заперта." in user, user)
    check("факты сцены в скобках идут как есть, без второй подписи",
          "\n[БРОСОК: Ловкость, сложность 13. На кубике 2 +0 = 2 — ПРОВАЛ]\n[Спутник Берта]: Берта кивает." in user
          and "Игрок: [БРОСОК" not in user, user)
    check("действие соседа в мультиплеере остаётся с автором", "\nИгрок: Гость: ставлю ловушку" in user, user)
    check("действие игрока — последней строкой", user.endswith("Действие игрока: стучу в дверь"), user[-80:])
    older = [{"role": "system", "content": DM}] + [{"role": "user", "content": f"реплика {i}"} for i in range(10)]
    long_user = gm.check_decision_messages(older, "действие")[1]["content"]
    check("окно то же — последние 8 сообщений истории",
          "реплика 1" not in long_user and "реплика 2" in long_user and "реплика 9" in long_user and DM not in long_user,
          long_user[:200])
    check("без истории сообщение судьи прежнее",
          gm.check_decision_messages([], "действие") == [{"role": "system", "content": GOLD["judge"][0]["content"]},
                                                         {"role": "user", "content": "Действие игрока: действие"}],
          str(gm.check_decision_messages([], "действие"))[:200])

    # ---------- 2. реестр и рендер ----------
    print("реестр и рендер")
    check("стандартный вариант зарезервирован", prompts.STANDARD == "стандартный")
    check("ролей больше десяти", len(prompts.ROLES) >= 11, str(len(prompts.ROLES)))
    check("роль judge описана",
          prompts.ROLES["judge"]["parts"]["system"] == GOLD["judge"][0]["content"])
    check("render подставляет переменную",
          prompts.render("Действие: ${action}!", action="прыжок") == "Действие: прыжок!")
    check("render неизвестную переменную оставляет текстом",
          prompts.render("Нет ${такой}") == "Нет ${такой}")
    check("render не трогает фигурные скобки JSON",
          prompts.render('{"a": "${x}"}', x="1") == '{"a": "1"}')
    check("валидация ловит неизвестную переменную",
          prompts.validate_template("judge", "user", "Действие ${action} и ${oops}")
          == ["oops"], str(prompts.validate_template("judge", "user", "Действие ${oops}")))
    check("валидация пропускает известные",
          prompts.validate_template("judge", "user", "Действие игрока: ${action}") == [])

    # ---------- 3. API редактора ----------
    print("API редактора промптов")
    r = client.get("/api/prompts")
    j = r.json()
    check("список ролей отдаётся", r.status_code == 200 and "roles" in j, str(r.status_code))
    ids = [x["id"] for x in j.get("roles", [])]
    check("narrator и judge в реестре", "narrator" in ids and "judge" in ids, str(ids)[:120])
    check("текущий текст судьи = стандарт",
          j.get("current", {}).get("judge", {}).get("system") == GOLD["judge"][0]["content"])

    # создание варианта с неизвестной переменной -> 400
    r = client.put("/api/prompts/judge/variant",
                   json={"name": "Мой судья", "parts": {"system": "Ты ${action} и ${oops}"}})
    check("неизвестная переменная -> 400", r.status_code == 400, f"{r.status_code} {r.json()}")

    # имя «стандартный» занято
    r = client.put("/api/prompts/judge/variant",
                   json={"name": prompts.STANDARD, "parts": {"system": "x"}})
    check("имя «стандартный» занято -> 400", r.status_code == 400, str(r.status_code))

    # неизвестная роль
    r = client.put("/api/prompts/nope/variant", json={"name": "X", "parts": {"system": "y"}})
    check("неизвестная роль -> 404", r.status_code == 404, str(r.status_code))

    # создаём валидный вариант и активируем
    custom = "Ты строгий арбитр ролевой игры. Отвечай коротко."
    r = client.put("/api/prompts/judge/variant",
                   json={"name": "Мой судья",
                         "parts": {"system": custom, "user": "Что делает игрок: ${action}?"}})
    check("вариант создан и активирован", r.status_code == 200 and r.json().get("active") is True,
          f"{r.status_code} {r.json()}")
    msgs = gm.check_decision_messages([], "прыгнуть")
    check("gm использует вариант", msgs[0]["content"] == custom, msgs[0]["content"][:80])
    check("gm подставляет действие в вариант",
          msgs[-1]["content"] == "Что делает игрок: прыгнуть?", msgs[-1]["content"][:80])

    # виден в списке, переключение обратно
    j = client.get("/api/prompts").json()
    check("вариант в списке", "Мой судья" in j.get("variants", {}).get("judge", []), str(j.get("variants")))
    r = client.put("/api/prompts/judge/active", json={"name": prompts.STANDARD})
    check("вернули стандартный", r.status_code == 200, str(r.status_code))
    check("gm вернулся к стандарту",
          gm.check_decision_messages([{"role": "user", "content": "привет"}], "прыгнуть через пропасть")
          == GOLD["judge"])

    # narrator: вариант с переменными
    r = client.put("/api/prompts/narrator/variant", json={"name": "Краткий", "parts": {
        "system": "Ты мастер. Сеттинг: ${setting_name}. Лист:\n${hero_sheet}\nКвесты: ${quests}\nПравила:\n${rules}"}})
    check("narrator вариант создан", r.status_code == 200, f"{r.status_code} {r.json()}")
    sys_prompt = gm.build_system_prompt(GAME)
    check("narrator вариант реально собирается",
          sys_prompt.startswith("Ты мастер. Сеттинг: Тёмное фэнтези.") and "Найти реликвию" in sys_prompt,
          sys_prompt[:100])

    # экспорт: пользовательские варианты и активные
    r = client.get("/api/prompts/export")
    exp = r.json()
    check("экспорт отдаёт варианты",
          r.status_code == 200 and "Краткий" in exp.get("variants", {}).get("narrator", {}),
          str(exp)[:120])
    check("экспорт: файл называется как надо",
          "attachment" in r.headers.get("content-disposition", ""), r.headers.get("content-disposition"))

    # импорт: слияние с перезаписью совпадающих имён
    imp = {"variants": {"loot": {"Щедрый": {"system": "Ты щедрый генератор находок. Давай максимум предметов.",
                                             "user": "Мир: ${setting}. Ситуация: ${hint}."}}},
           "active": {"loot": "Щедрый"}}
    r = client.post("/api/prompts/import", json={"data": imp})
    ji = r.json()
    check("импорт прошёл", r.status_code == 200 and ji.get("added", 0) >= 1, f"{r.status_code} {ji}")
    msgs = gm.loot_messages("Мир", "бой")
    check("импортированный вариант работает",
          msgs[0]["content"] == "Ты щедрый генератор находок. Давай максимум предметов."
          and msgs[1]["content"] == "Мир: Мир. Ситуация: бой.",
          str(msgs)[:140])

    # повторный импорт того же — обновление, не дублирование
    r = client.post("/api/prompts/import", json={"data": imp})
    ji = r.json()
    check("повторный импорт обновляет", ji.get("updated", 0) >= 1 and ji.get("added", 0) == 0, str(ji))
    j = client.get("/api/prompts").json()
    check("дублей нет", j["variants"]["loot"].count("Щедрый") == 1, str(j["variants"].get("loot")))

    # импорт кривого файла
    r = client.post("/api/prompts/import", json={"data": {"variants": {"no_role": {"X": {"system": "y"}}}}})
    check("импорт неизвестной роли -> 400", r.status_code == 400, str(r.status_code))
    r = client.post("/api/prompts/import", json={"data": {"variants": {"judge": {"X": {"system": "${нет}"}}}}})
    check("импорт с неизвестной переменной -> 400", r.status_code == 400, str(r.status_code))

    # удаление варианта; активный удаляется со сбросом на стандартный
    client.put("/api/prompts/judge/active", json={"name": "Мой судья"})
    r = client.delete("/api/prompts/judge/variant/" + "Мой судья")
    check("вариант удалён", r.status_code == 200, f"{r.status_code} {r.json()}")
    j = client.get("/api/prompts").json()
    check("после удаления активного — стандарт", j.get("active", {}).get("judge") == prompts.STANDARD,
          str(j.get("active")))
    r = client.delete("/api/prompts/judge/variant/" + prompts.STANDARD)
    check("стандартный удалить нельзя", r.status_code == 400, str(r.status_code))

    # хранение: файл на диске в формате вариантов
    data = json.loads(prompts.PROMPTS_PATH.read_text(encoding="utf-8"))
    check("prompts.json: варианты и активные на диске",
          "Щедрый" in data.get("variants", {}).get("loot", {}), str(data)[:120])
finally:
    prompts.PROMPTS_PATH = saved_path
    shutil.rmtree(tmp, ignore_errors=True)

print("\nПРОВАЛОВ: %d" % fails if fails else "\nВсе проверки пройдены")
sys.exit(1 if fails else 0)
