# -*- coding: utf-8 -*-
"""Живой smoke-прогон: полный стек (движок + сервер) без моков.

Требует поднятого KoboldCpp и сервера (cmd /c start_game.bat). Создаёт
партию из шаблона, генерирует героя ИИ, полный ход (SSE), «Продолжить»,
картинку локальным художником; проверяет сейв и удаляет партию за собой.
Запуск: python stack/smoke_live.py [адрес сервера]  (по умолчанию
http://127.0.0.1:8431). Длительность зависит от модели: модель с
рассуждениями (<think>) думает минутами — один герой на Qwen3.8-27B занял
293 с, — поэтому потолок одного запроса 15 минут, а не две минуты."""
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8431"
ONE_REQUEST = 900.0          # секунд на один запрос к серверу: генерация идёт минутами
ok_count = fail_count = 0


def check(name, got, expected=True):
    global ok_count, fail_count
    good = got == expected
    ok_count += 1 if good else 0
    fail_count += 0 if good else 1
    print(("  ok   " if good else "  FAIL ") + name + ("" if good else f" | {got!r} != {expected!r}"))
    return good


def sse_events(client, method, url, **kw):
    out = []
    with client.stream(method, url, **kw) as resp:
        if resp.status_code != 200:
            return resp.status_code, out
        cur = {}
        for line in resp.iter_lines():
            if line.startswith("event: "):
                cur = {"event": line[7:], "data": ""}
            elif line.startswith("data: ") and cur:
                cur["data"] = line[6:]
                out.append(dict(cur))
                cur = {}
    return 200, out


c = httpx.Client(base_url=BASE, timeout=httpx.Timeout(ONE_REQUEST, connect=10.0))

st = c.get("/api/engine/models/status").json()
check("движок поднят с моделью", (st["up"], bool(st["model"])), (True, True))
info = c.get("/api/settings").json()
check("сервер отдаёт версию", info.get("app_version", "").count(".") >= 2, True)
print("       версия:", info.get("app_version"))

tpls = c.get("/api/templates").json()
check("шаблоны миров отдаются", len(tpls) >= 3, True)
r = c.post("/api/games", json={"title": "SMOKE: живой прогон", "template_id": tpls[0].get("id", ""),
                               "mode": "classic", "length": "normal"})
gid = r.json().get("id", "")
check("партия создана из шаблона", (r.status_code, bool(gid)), (200, True))
print("       сеттинг:", r.json().get("setting", {}).get("name"))

try:
    t0 = time.time()
    r = c.post(f"/api/games/{gid}/character",
               json={"answers": "Отставной штурман воздушных кораблей, ищет пропавшую дочь. "
                                "Осторожен, начитан, плохо переносит высоту — ирония судьбы."})
    ch = r.json()
    check("герой сгенерирован моделью", (r.status_code, bool(ch.get("name"))), (200, True))
    print(f"       герой: {ch.get('name')}, {ch.get('race')} {ch.get('class')} ({time.time()-t0:.1f} с)")

    t0 = time.time()
    code, events = sse_events(c, "POST", f"/api/games/{gid}/turn",
                              json={"action": "осмотреться на площади и спросить о дочери"},
                              timeout=ONE_REQUEST)
    phases = [json.loads(e["data"]).get("phase") for e in events if e["event"] == "phase"]
    tokens = sum(len(json.loads(e["data"]).get("text", "")) for e in events if e["event"] == "token")
    check("ход: HTTP 200", code, 200)
    check("ход: фазы memory→judge→narrate→settle",
          [p for p in phases if p in ("memory", "judge", "narrate", "settle")],
          ["memory", "judge", "narrate", "settle"])
    check("ход: нарратив стримился", tokens > 200, True)
    check("ход: state с героем, done в конце",
          (any(e["event"] == "state" for e in events), events[-1]["event"]), (True, "done"))
    print(f"       ход: {len(events)} событий, {tokens} символов, {time.time()-t0:.1f} с")

    t0 = time.time()
    code, ev2 = sse_events(c, "POST", f"/api/games/{gid}/continue", timeout=ONE_REQUEST)
    check("продолжить: токены и done",
          (code, any(e["event"] == "token" for e in ev2), ev2[-1]["event"]),
          (200, True, "done"))
    print(f"       продолжение: {len(ev2)} событий, {time.time()-t0:.1f} с")

    g = c.get(f"/api/games/{gid}").json()
    msgs = [m for m in g["messages"] if m["role"] == "assistant"]
    check("сейв: ответ мастера с продолжением (continue дописывает, не создаёт новое)",
          len(msgs), 1)
    check("сейв: state_before у ответа", bool(msgs[-1].get("state_before")))

    t0 = time.time()
    r = c.post(f"/api/games/{gid}/image", json={"mode": "scene"}, timeout=ONE_REQUEST)
    meta = r.json()
    check("картинка нарисована локально", (r.status_code, meta.get("origin")), (200, "local"))
    print(f"       картинка: {meta.get('file')} ({time.time()-t0:.1f} с)")
    check("картинка в списке сейва", len(c.get(f"/api/games/{gid}/images").json()) >= 1)
finally:
    check("партия удалена за собой", c.delete(f"/api/games/{gid}").status_code, 200)

print(f"\nИТОГ SMOKE: ok={ok_count} FAIL={fail_count}")
sys.exit(1 if fail_count else 0)
