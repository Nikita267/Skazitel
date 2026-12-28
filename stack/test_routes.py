# -*- coding: utf-8 -*-
"""Снимок маршрутов приложения: расщепление main.py по доменным модулям
не должно терять и добавлять маршруты, а StaticFiles-монтаж обязан замыкать
таблицу (правило CLAUDE.md №1). Внутренний порядок при расщеплении
сгруппируется по модулям — поэтому сравниваем мультимножество, а не список;
дубли (method, path) запрещены: первый затенил бы второй."""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import APIRouter, routing  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.routing import Mount  # noqa: E402

import app.main as main_mod  # noqa: E402

SNAPSHOT = ROOT / "stack" / "routes_snapshot.json"

passed = failed = 0


def check(name, got, expected):
    global passed, failed
    ok = got == expected
    passed += 1 if ok else 0
    failed += 0 if ok else 1
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f" | {got!r} != {expected!r}"))


def route_entries(table) -> list[str]:
    # Контекст учитывает префиксы всех include_router. В старых версиях
    # FastAPI без iter_route_contexts таблица уже плоская.
    contexts = getattr(routing, "iter_route_contexts", iter)
    entries = []
    for ctx in contexts(table):
        route = getattr(ctx, "original_route", ctx)
        if isinstance(route, routing.APIRoute):
            entries.append(",".join(sorted(ctx.methods)) + " " + ctx.path)
        elif isinstance(route, Mount):
            entries.append("MOUNT " + (ctx.path or "/"))
    return entries


def probe():
    pass


# Отдельная таблица проверяет сам обход. Дубль должен дойти до сравнения.
root, parent, child = APIRouter(), APIRouter(), APIRouter()
for method in ("GET", "GET", "POST"):
    child.add_api_route("/items", probe, methods=[method])
parent.include_router(child, prefix="/v1")
root.include_router(parent, prefix="/api")
check("вложенные роутеры сохраняют префиксы, методы и дубли",
      route_entries(root.routes), ["GET /api/v1/items", "GET /api/v1/items", "POST /api/v1/items"])

table = main_mod.app.routes
routes = route_entries(table)
snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

check("количество маршрутов как в снимке", len(routes), len(snapshot))
check("маршруты 1:1 (мультимножество)", sorted(routes), sorted(snapshot))
check("дублей (method, path) нет", len(set(routes)), len(routes))
last = table[-1]
check("StaticFiles-монтаж замыкает таблицу маршрутов",
      isinstance(last, Mount) and last.path in ("", "/") and isinstance(last.app, StaticFiles), True)

# --- ссылка-приглашение: активы обязаны быть абсолютными -------------------
# Регрессия: страница /join/<token> резолвит ОТНОСИТЕЛЬНЫЕ ссылки в
# /join/style.css — SPA-маршрут возвращал туда HTML, и гость видел
# голую страницу без стилей и скриптов (баг-репорт 2026-11-30).
from fastapi.testclient import TestClient  # noqa: E402

html_text = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
check("в index.html нет не-абсолютных href/src (допустимы /, http(s):, data:)",
      re.findall(r'(?:href|src)="(?!/|https?:|data:)[^"]+"', html_text), [])

tc = TestClient(main_mod.app)  # без контекста — lifespan/примиритель движка не поднимаются
r = tc.get("/join/322408fde90b")
check("join: валидный токен отдаёт SPA", (r.status_code, "text/html" in r.headers.get("content-type", "")),
      (200, True))
check("join: активы подключены абсолютными путями",
      ('href="/style.css?v=' in r.text, 'src="/icons.js?v=' in r.text, 'src="/app.js?v=' in r.text),
      (True, True, True))
check("join: не-токен (запрос актива) — 404, а не HTML", tc.get("/join/style.css").status_code, 404)
_css = tc.get("/style.css?v=1")
check("join: реальный актив доступен по корневому пути",
      (_css.status_code, "text/css" in _css.headers.get("content-type", "")),
      (200, True))

# --- фавикон: объявлен в head абсолютным путём и отдаётся приложением
# (гостю по ссылке /join — тоже: у него та же страница)
_fav = tc.get("/favicon.svg")
_fav_is_svg = False
try:
    _fav_is_svg = ET.fromstring(_fav.content).tag.endswith("svg")
except ET.ParseError:
    pass
check("фавикон: объявлен в head, отдаётся как SVG и разбирается как XML",
      ('<link rel="icon"' in html_text, 'href="/favicon.svg"' in html_text, _fav.status_code,
       "image/svg+xml" in _fav.headers.get("content-type", ""), _fav_is_svg),
      (True, True, 200, True, True))

print(f"\nИтог: ok={passed} FAIL={failed}")
sys.exit(1 if failed else 0)
