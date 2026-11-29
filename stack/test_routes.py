# -*- coding: utf-8 -*-
"""Снимок маршрутов приложения: расщепление main.py по доменным модулям
не должно терять и добавлять маршруты, а StaticFiles-монтаж обязан замыкать
таблицу (правило CLAUDE.md №1). Внутренний порядок при расщеплении
сгруппируется по модулям — поэтому сравниваем мультимножество, а не список;
дубли (method, path) запрещены: первый затенил бы второй."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.routing import APIRoute  # noqa: E402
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


def route_entry(r) -> str:
    return ",".join(sorted(r.methods)) + " " + r.path


unwrapped_failures = 0
routes: list[str] = []
mount_seen_at = -1
for i, r in enumerate(main_mod.app.routes):
    if isinstance(r, APIRoute):
        routes.append(route_entry(r))
    elif type(r).__name__ == "_IncludedRouter":
        # свежий FastAPI прячет include_router в ленивую обёртку — разворачиваем;
        # это приватный API: при его смене тест скажет об этом, а не промолчит
        try:
            subs = list(r.effective_candidates())
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL _IncludedRouter.effective_candidates недоступен: {exc}")
            unwrapped_failures += 1
            subs = []
        for sub in subs:
            routes.append(route_entry(sub))
    elif isinstance(r, Mount):
        routes.append("MOUNT " + (r.path or "/"))
        mount_seen_at = i

snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

check("количество маршрутов как в снимке", len(routes), len(snapshot))
check("маршруты 1:1 (мультимножество)", sorted(routes), sorted(snapshot))
check("дублей (method, path) нет", len(set(routes)), len(routes))
check("приватная обёртка FastAPI развёрнута без ошибок", unwrapped_failures, 0)
check("StaticFiles-монтаж замыкает таблицу маршрутов",
      mount_seen_at, len(main_mod.app.routes) - 1)

print(f"\nИтог: ok={passed} FAIL={failed}")
sys.exit(1 if failed else 0)
