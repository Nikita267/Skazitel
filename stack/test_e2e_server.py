# -*- coding: utf-8 -*-
"""Фейковый движок для e2e (stack/e2e/server.py) на уровне API: сценарный рассказ
обрывается на заданном слове, «Продолжить» дописывает, другой вариант даёт свайп,
откат режет историю. Проверяет сам конвейер e2e без браузера и без Playwright —
если он сломан, scenario.js в CI падал бы непонятным образом.
Запуск: python stack/test_e2e_server.py"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


# модуль сервера применяется целиком: подмены модели, изоляция (временный saves_dir),
# служебные маршруты. uvicorn поднимается только из __main__ — здесь он не нужен
_spec = importlib.util.spec_from_file_location("e2e_server", ROOT / "stack" / "e2e" / "server.py")
srv = importlib.util.module_from_spec(_spec)
sys.modules["e2e_server"] = srv     # pydantic ищет классы моделей запросов в sys.modules
_spec.loader.exec_module(srv)

from fastapi.testclient import TestClient  # noqa: E402

tc = TestClient(srv.m.app)          # без контекста: lifespan и примиритель движка не поднимаются

CUT = "Ты входишь в таверну и видишь пустой зал, освещённый фонарями."
TAIL = "За стойкой появляется хозяйка и молча ставит перед тобой кружку."
ALT = "Дверь распахнута настежь, внутри гул и запах дыма."
PREFIX = " ".join(CUT.split(" ")[:6])


def sse(resp) -> list[tuple[str, dict]]:
    out, ev = [], "message"
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:])))
    return out


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        run()
    finally:
        srv.WORK.exists() and __import__("shutil").rmtree(srv.WORK, ignore_errors=True)
    print(f"\nФейковый движок e2e: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


def run() -> None:
    from app import config as cfgmod
    check("изоляция: партии пишутся во временный каталог, config.json не пишется",
          cfgmod.config.saves_dir == srv.WORK and srv.WORK.is_dir() and cfgmod.save_config("x") is None,
          str(cfgmod.config.saves_dir))
    # 24.12.2026: стенд перезаписал НАСТОЯЩИЙ config.json. Домены держат собственную ссылку на
    # запись (from .config import save_config) — подмена только в app.config их не касалась, и
    # «Применить» моделей / настройки уходили в пользовательский файл со значениями стенда
    # (saves_dir -> временный каталог). Проверяем каждую ссылку и путь; в красном состоянии
    # ничего не вызываем — иначе проверка сама записала бы настоящий файл.
    import app.engine as engine_mod
    import app.games as games_mod
    import app.settings as settings_mod
    same = (engine_mod.save_config is cfgmod.save_config and settings_mod.save_config is cfgmod.save_config
            and games_mod.save_config is cfgmod.save_config)
    check("изоляция: запись конфига подменена в каждом домене, держащем свою ссылку (engine, settings, games)",
          same, str((engine_mod.save_config is cfgmod.save_config, settings_mod.save_config is cfgmod.save_config,
                      games_mod.save_config is cfgmod.save_config)))
    check("изоляция: путь конфига уведён во временный каталог — непатченный писатель не достанет до настоящего",
          Path(cfgmod.CONFIG_PATH).parent == srv.WORK, str(cfgmod.CONFIG_PATH))
    from app import models_detect
    check("изоляция: выбор моделей лаунчера и каталог kcpps уведены во временный каталог — «Применить» не трогает stack/",
          Path(models_detect.PICK_PATH).is_relative_to(srv.WORK) and Path(models_detect.MODELS_DIR).is_relative_to(srv.WORK),
          str((models_detect.PICK_PATH, models_detect.MODELS_DIR)))
    # пользовательские файлы: до и после настоящих запросов к стенду — байт в байт
    real = ROOT / "config.json"
    real_pick = ROOT / "stack" / "models_pick.json"
    before = real.read_bytes() if real.exists() else None
    pick_before = real_pick.read_bytes() if real_pick.exists() else None
    r = None
    if same and Path(models_detect.PICK_PATH).is_relative_to(srv.WORK):
        engine_mod.save_config(cfgmod.config)
        settings_mod.save_config(cfgmod.config)
        # моделей в уведённом каталоге нет — «Применить» обязано отказаться, ничего не записав
        r = tc.put("/api/engine/models", json={"text": "any.gguf"})
    after = real.read_bytes() if real.exists() else None
    pick_after = real_pick.read_bytes() if real_pick.exists() else None
    check("изоляция: настройки и «Применить» моделей со стенда не трогают config.json и выбор моделей лаунчера",
          before == after and pick_before == pick_after and (r is None or r.status_code in (400, 409, 503)),
          f"статус {getattr(r, 'status_code', None)}")
    check("изоляция: список партий пуст — чужие сейвы не видны", tc.get("/api/games").json() == [],
          str(tc.get("/api/games").json())[:200])

    r = tc.post("/api/games", json={"title": "E2E", "setting_key": "dark_fantasy", "custom_desc": "",
                                    "mode": "classic", "length": "normal", "template_id": "", "master": "ai"})
    gid = r.json()["id"]
    hero = {"name": "Вея", "race": "человек", "class": "следопыт", "appearance": "", "personality": "",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")}, "inventory": [], "abilities": []}
    tc.post(f"/api/games/{gid}/character", json={"character": hero})
    status = tc.get("/api/engine/models/status").json()
    check("движок сразу отвечает «недоступен» — без ожидания тайм-аута", status["up"] is False, str(status))

    # рассказ обрывается на шестом слове; продолжение дописывает остальное
    r = tc.post("/_e2e/script", json={"steps": [{"text": CUT + " " + TAIL, "fail_after": 6}, {"text": TAIL}]})
    check("сценарий принят", r.json() == {"queued": 2}, str(r.json()))
    ev = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "открыть дверь таверны"}))
    errs = [d for e, d in ev if e == "error"]
    check("ход оборван: событие error помечает сохранённый обрывок",
          len(errs) == 1 and errs[0].get("interrupted") is True, str(errs)[:200])
    g = tc.get(f"/api/games/{gid}").json()
    last = g["messages"][-1]
    check("сервер: действие игрока и помеченный обрывок сохранены",
          [m["role"] for m in g["messages"]] == ["user", "assistant"] and last.get("interrupted") is True
          and last["content"].startswith(PREFIX), str([m["content"][:50] for m in g["messages"]]))

    ev = sse(tc.post(f"/api/games/{gid}/continue"))
    g = tc.get(f"/api/games/{gid}").json()
    last = g["messages"][-1]
    check("«Продолжить»: ответ дописан до конца, пометка снята",
          not any(e == "error" for e, _ in ev) and "interrupted" not in last
          and last["content"].startswith(PREFIX) and "хозяйка" in last["content"], last["content"])

    tc.post("/_e2e/script", json={"steps": [{"text": ALT}]})
    ev = sse(tc.post(f"/api/games/{gid}/regenerate"))
    g = tc.get(f"/api/games/{gid}").json()
    last = g["messages"][-1]
    cur = last.get("swipe_id", 1)
    check("другой вариант: два варианта, текущий — новый",
          not any(e == "error" for e, _ in ev) and len(last.get("swipes") or []) == 2
          and "Дверь распахнута" in last["swipes"][cur], str(last.get("swipes"))[:200])

    r = tc.post(f"/api/games/{gid}/rewind/0")
    g = tc.get(f"/api/games/{gid}").json()
    check("откат к первому действию: ответ мастера удалён",
          r.status_code == 200 and [m["role"] for m in g["messages"]] == ["user"], str([m["role"] for m in g["messages"]]))

    calls = tc.get("/_e2e/calls").json()
    check("стрим мастера звали ровно трижды (после сброса сценария — один раз)",
          len(calls) == 1 and calls[0]["text"] == ALT, str(calls))
    # сценарий кончился: мастер отвечает заготовкой, конвейер не падает
    ev = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "осмотреться"}))
    check("пустой сценарий: мастер отвечает заготовкой", not any(e == "error" for e, _ in ev), str(ev)[:200])


    # Настоящий API, две сцены мастерской и развилка с разным исходом.
    from test_workshop import STORY
    created = tc.post("/api/workshop/launch", json=STORY)
    check("запуск приключения", created.status_code == 200, created.text[:160])
    base = "/api/games/" + created.json()["id"]
    tc.post("/_e2e/script", json={"steps": [{"text": "Дверь открыта."}, {"text": "Свет зажёгся."}]})
    ev = sse(tc.post(base + "/turn", json={"action": "Открываю дверь"}))
    first = tc.get(base).json()
    check("последствия первой сцены записаны один раз",
          ev[-1][0] == "done" and first["character"]["gold"] == 11 and
          first["character"]["inventory"] == ["Лампа"] and first["scenario_progress"]["events"] == ["Дверь"])
    point = tc.post(base + "/fates", json={"title": "У двери"}).json()
    tc.post(base + "/turn", json={"action": "Зажигаю огонь"})
    second = tc.get(base).json()
    check("событие второго хода открыло квест и изменило погоду",
          second["world"]["weather"] == "туман" and len(second["quests"]) == 2
          and second["scenario_progress"]["events"] == ["Дверь", "Караул"])
    fork = tc.post(base + "/fates/" + point["id"] + "/branch", json={"title": "Тропа"}).json()
    other = tc.get("/api/games/" + fork["id"]).json()
    check("особый мир ветки сохранил ход, инвентарь и время",
          other["id"] != second["id"] and other["world"] == first["world"]
          and other["character"] == first["character"] and other["scenario_progress"] == first["scenario_progress"])
    tc.post(base + "/rewind/0")
    previous = tc.get(base).json()
    check("откат до вступления вернул ключ и снял последствия",
          previous["character"]["inventory"] == ["Ключ"] and not previous.get("scenario_progress")
          and previous["character"]["gold"] == 3 and previous["quests"][0]["status"] == "active")
    tc.post(base + "/turn", json={"action": "Обхожу башню"})
    check("другой выбор после отката не забрал предмет",
          tc.get(base).json()["character"]["inventory"] == ["Ключ"]
          and tc.get("/api/games/" + fork["id"]).json()["character"]["inventory"] == ["Лампа"])


if __name__ == "__main__":
    sys.exit(main())
